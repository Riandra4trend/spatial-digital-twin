"""Capture-to-twin pipeline orchestration (PRD "Video-to-twin pipeline", DT-FR-10…15).

Stages: ingest → keyframes → people masking → reconstruction → fusion → alignment & scale → structure → objects →
assets → review (+ a GPU job for the photoreal splats). Inputs are AR captures, plain videos (uploaded or recorded in
the browser) and photo sets. Every stage is recorded for the Pipeline Lab (``lab.py``): status, timing, metrics and
real intermediate artifacts, ending in a plain-language verdict.
"""
from __future__ import annotations

import copy
import json
import logging
import math
import shutil
from datetime import datetime, timezone
from typing import Any, Callable

import numpy as np

from ..config import get_settings
from ..db import SessionLocal
from ..jobs.queue import JobCancelled, JobContext, enqueue
from ..library.catalog import match_detection
from ..models import Scan, Space, Twin, TwinObject, uid
from ..schemas.layout import Layout, Level, normalize_angle
from ..services.dimensions import dimension_report
from ..storage import get_storage
from . import lab as labrec
from .align import CAMERA_HEIGHT_PRIOR, align, aruco_scale, camera_height_scale, reference_scale
from .bundle import PipelineError, load_bundle
from .fusion import fuse_points, tsdf_mesh
from .geometry3d import estimate_normals, project, voxel_downsample, write_ply
from .masking import get_blurrer, get_segmenter
from .objects3d import DetectedObject, extract_objects
from .quality import (
    build_report, cancelled_verdict, crash_verdict, failure_verdict, floor_coverage, success_verdict,
)
from .reconstruction.select import reconstruct
from .structure import StructureResult, extract_structure

log = logging.getLogger("sdt.pipeline")

GEOMETRY_CONFIDENCE = {"lidar": 1.0, "mapanything": 0.95, "colmap": 0.8, "stereo": 0.65, "sfm_cpu": 0.6,
                       "mono": 0.35}
ANALYSIS_VOXEL = 0.03
MAX_ANALYSIS_POINTS = 1_500_000
MIN_KEYFRAMES = 12          # videos; a photo set needs one usable photo
MIN_POINTS_DENSE = 5000
MIN_POINTS_SPARSE = 1500    # sparse structure-from-motion clouds (photo sets) are smaller by nature


class Stage:
    """Maps a stage's local progress (0–1) into the job's global progress, records it on the scan and opens the
    stage in the Pipeline Lab."""

    def __init__(self, ctx: JobContext, scan_id: str, lab: labrec.LabRecorder | None = None) -> None:
        self.ctx, self.scan_id, self.lab = ctx, scan_id, lab

    def __call__(self, name: str, lo: float, hi: float) -> Callable[[float, str | None], None]:
        with SessionLocal() as db:
            scan = db.get(Scan, self.scan_id)
            if scan is not None:
                scan.stage, scan.progress = name, lo
                db.commit()
        if self.lab is not None:
            self.lab.stage_start(name)
        self.ctx.progress(lo, name, None, force=True)

        def report(p: float, msg: str | None = None) -> None:
            self.ctx.progress(lo + (hi - lo) * max(0.0, min(1.0, p)), name, msg)

        return report


def _shift_structure(st: StructureResult, dx: float, dy: float) -> None:
    def mv(p):
        return (round(p[0] + dx, 4), round(p[1] + dy, 4))

    st.room.polygon = [mv(p) for p in st.room.polygon]
    st.polygon = st.polygon + np.array([dx, dy])
    for w in st.walls:
        w.a, w.b = mv(w.a), mv(w.b)
    for c in st.columns:
        c.center = mv(c.center)
    for s in st.stairs:
        s.polygon = [mv(p) for p in s.polygon]


def _view_K(v) -> np.ndarray:
    """A view's intrinsics at its keyframe's image size (``View.K`` refers to the depth map when there is one)."""
    K = np.asarray(v.K, float).copy()
    if v.depth is not None:
        rw, rh = v.depth.shape[1], v.depth.shape[0]
    elif v.color is not None:
        rw, rh = v.color.shape[1], v.color.shape[0]
    else:
        return K  # sparse views (SfM, COLMAP) carry K at keyframe resolution
    K[0] *= v.kf.size[0] / rw
    K[1] *= v.kf.size[1] / rh
    return K


def _crop_for(obj: DetectedObject, views, T_plan: np.ndarray, anonymise) -> bytes | None:
    """Best view of an object: largest projected box with the object in front of the camera. Uses the
    reconstruction's own camera poses, so it works for device-tracked and structure-from-motion scans alike."""
    import cv2

    cx, cy = obj.center
    w, d, h = obj.size
    corners = np.array([[cx + sx * w / 2, cy + sy * d / 2, obj.elevation + sz * h]
                        for sx in (-1, 1) for sy in (-1, 1) for sz in (0, 1)])
    T_inv = np.linalg.inv(T_plan)
    pts_rec = corners @ T_inv[:3, :3].T + T_inv[:3, 3]
    best, best_area = None, 0.0
    for v in views:
        kf = v.kf
        uv, z = project(pts_rec, _view_K(v), v.T_wc)
        if np.any(z <= 0.2) or not np.all(np.isfinite(uv)):
            continue
        x0, y0 = uv.min(0)
        x1, y1 = uv.max(0)
        W, H = kf.size
        if x0 < 0 or y0 < 0 or x1 > W or y1 > H:
            continue
        area = (x1 - x0) * (y1 - y0)
        if area > best_area:
            best, best_area = (kf, int(x0), int(y0), int(x1), int(y1)), area
    if best is None:
        return None
    kf, x0, y0, x1, y1 = best
    img = anonymise(kf)
    m = 12
    crop = img[max(y0 - m, 0):y1 + m, max(x0 - m, 0):x1 + m]
    if crop.size == 0:
        return None
    ok, buf = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return buf.tobytes() if ok else None


def _hint(hints: dict[str, Any], key: str) -> float | None:
    try:
        v = float(hints.get(key)) if hints.get(key) is not None else None
    except (TypeError, ValueError):
        return None
    return v if v is not None and math.isfinite(v) and v > 0 else None


def process_scan_job(ctx: JobContext) -> dict[str, Any]:
    scan_id = ctx.payload["scan_id"]
    s = get_settings()
    store = get_storage()
    with SessionLocal() as db:
        scan = db.get(Scan, scan_id)
        if scan is None:
            raise ValueError(f"scan {scan_id} not found")
        if scan.status == "cancelled":
            return {"status": "cancelled"}
        space = db.get(Space, scan.space_id)
        scan.status, scan.error = "processing", None
        db.commit()
        kind = scan.kind
        files_decl = list(scan.files)
        manifest = dict(scan.manifest or {})
        upload_quality = dict(scan.quality or {})
        scale_ref = dict(scan.scale_reference) if scan.scale_reference else None
        space_type, private_home, org_id = space.type, space.is_private_home, space.org_id
        existing_twin_id, level_id = scan.twin_id, scan.level_id
    seg, blur = get_segmenter(), get_blurrer()
    store_frames = seg.available or blur.available  # anonymised pictures can be kept (DT-FR-05)
    lab = labrec.LabRecorder(scan_id, store, enabled_images=store_frames, run_id=ctx.job_id)
    lab.begin()
    stage = Stage(ctx, scan_id, lab)
    work = s.data_dir / "work" / scan_id
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    bundle = None
    created_prefix: str | None = None
    try:
        report = stage("ingest", 0.0, 0.04)
        files = {f["name"]: store.local_path(f["key"]) for f in files_decl if f.get("key")}
        bundle = load_bundle(files, manifest, kind=kind)
        photos = bundle.is_photo_set
        report(0.5)
        lab.end("ingest", labrec.record_input(lab, bundle, kind, upload_quality))

        from .frames import detect_aruco, select_keyframes, select_photo_keyframes

        report = stage("keyframes", 0.04, 0.16)
        if photos:
            kfs, kf_stats = select_photo_keyframes(bundle, work / "kf", s.max_keyframes, report)
        else:
            samples: list = []
            kfs, kf_stats = select_keyframes(bundle, work / "kf", s.max_keyframes, report, samples=samples)
            labrec.record_video_samples(lab, samples, bundle.fps)
        kf_info = labrec.record_keyframes(lab, kfs, kf_stats, photos)
        if len(kfs) < (1 if photos else MIN_KEYFRAMES):
            lab.end("keyframes", kf_info, status="failed", verdict="fail")
            if photos:
                raise PipelineError("none of the photos could be used", "Upload sharp, well-lit JPEG photos.")
            raise PipelineError(f"only {len(kfs)} sharp, well-spaced frames were found",
                                "Record at least a minute, walking slowly, with good light.")
        if scale_ref and scale_ref.get("type") == "aruco":
            markers = detect_aruco(kfs, scale_ref.get("dictionary", "DICT_4X4_50"), scale_ref.get("marker_id"))
            lab.note("keyframes", f"ArUco scale marker seen {markers} time{'s' if markers != 1 else ''}.")
        lab.end("keyframes", kf_info)

        report = stage("masking", 0.16, 0.24)
        if s.require_people_masking and not seg.available:
            raise PipelineError("people masking is required but no person detector is installed",
                                "Install the person detector model (Admin › Engine room) or RF-DETR on the worker, "
                                "or disable the requirement.")
        masks: dict[int, np.ndarray] = {}
        dets = {}
        people_frames = 0
        for i, kf in enumerate(kfs):
            fd = seg(kf.image())
            dets[kf.idx] = fd
            if fd.people:
                people_frames += 1
                masks[kf.idx] = fd.person_mask
                kf.people = fd.people
            report((i + 1) / len(kfs))
            if i % 20 == 0:
                ctx.check_cancel()

        def anonymise(kf) -> np.ndarray:
            fd = dets.get(kf.idx)
            img, _ = blur.blur(kf.image(), masks.get(kf.idx), boxes=fd.boxes if fd is not None and fd.people else None)
            return img

        thumbs: list[str] = []
        if store_frames:
            import cv2

            for j in np.linspace(0, len(kfs) - 1, min(24, len(kfs))).round().astype(int):
                kf = kfs[int(j)]
                ok, buf = cv2.imencode(".jpg", anonymise(kf), [cv2.IMWRITE_JPEG_QUALITY, 80])
                if ok:
                    thumbs.append(store.put_bytes(f"scans/{scan_id}/frames/{kf.idx:06d}.jpg", buf.tobytes(), "image/jpeg"))
        lab.end("masking", labrec.record_masking(lab, kfs, dets, seg, blur, people_frames, photos))

        report = stage("reconstruction", 0.24, 0.55)
        rec = reconstruct(kfs, bundle, masks, work, report)
        ctx.check_cancel()
        lab.end("reconstruction", labrec.record_reconstruction(lab, rec, masks, anonymise, photos))

        report = stage("fusion", 0.55, 0.64)
        P, C, _ = fuse_points(rec)
        if len(P) < (MIN_POINTS_DENSE if rec.dense else MIN_POINTS_SPARSE):
            lab.end("fusion", labrec.record_fusion(lab, rec, P, C, 0), status="failed", verdict="fail")
            raise PipelineError("the reconstruction produced too few points",
                                "Add more overlapping photos of the same areas." if photos
                                else "Scan more slowly with more overlap.")
        Pa, Ca, _ = voxel_downsample(P, ANALYSIS_VOXEL, C)
        if len(Pa) > MAX_ANALYSIS_POINTS:
            sel = np.random.default_rng(0).choice(len(Pa), MAX_ANALYSIS_POINTS, replace=False)
            Pa, Ca = Pa[sel], Ca[sel]
        Na = estimate_normals(Pa)
        report(1.0)
        lab.end("fusion", labrec.record_fusion(lab, rec, P, C, len(Pa)))

        report = stage("scale", 0.64, 0.68)
        prior_h = _hint(bundle.capture_hints, "camera_height_m") or CAMERA_HEIGHT_PRIOR
        scale, scale_source = 1.0, rec.scale_source
        if not rec.metric:
            scale, scale_source = camera_height_scale(rec, Pa, Na) * (prior_h / CAMERA_HEIGHT_PRIOR), "prior"
        if scale_ref and scale_ref.get("type") == "aruco":
            res = aruco_scale(rec, float(scale_ref["size_m"]), scale_ref.get("marker_id"))
            if res is not None and res[1] >= 2 and res[2] < 0.1:
                scale, scale_source = res[0], "aruco"
        if scale_ref and scale_ref.get("type") == "distance":
            f = reference_scale(rec, scale_ref)
            if f is not None and 0.8 < f < 1.25:
                scale, scale_source = f, "reference_distance"
        al = align(rec, Pa, Na, scale)
        Pp, Np = al.apply(Pa), al.rotate(Na)
        cams_xy = al.apply(np.array([v.T_wc[:3, 3] for v in rec.views]))[:, :2]
        report(1.0)
        labrec.record_geometry(lab, rec, al.T, P, C)
        lab.end("scale", labrec.record_scale(lab, rec, al, Pp, Np, scale, scale_source,
                                             prior_h if scale_source == "prior" else None))

        report = stage("structure", 0.68, 0.78)
        try:
            st = extract_structure(Pp, Np, cams_xy, al.ceiling_height)
        except PipelineError:
            labrec.record_structure_failure(lab, Pp, cams_xy)
            raise
        minx, miny = st.polygon.min(0)
        dx, dy = -float(minx), -float(miny)
        _shift_structure(st, dx, dy)
        shift = np.eye(4)
        shift[0, 3], shift[1, 3] = dx, dy
        al.T = shift @ al.T
        Pp[:, 0] += dx
        Pp[:, 1] += dy
        cams_plan = cams_xy + np.array([dx, dy])
        report(1.0)
        labrec.record_geometry(lab, rec, al.T, P, C)
        lab.end("structure", labrec.record_structure(lab, Pp, st, cams_plan))

        report = stage("objects", 0.78, 0.86)
        objects = extract_objects(Pp, Ca, Np, st, rec.views, dets, al)
        floor_pts = Pp[(np.abs(Pp[:, 2]) < 0.04) & (np.abs(Np[:, 2]) > 0.85), :2]
        coverage = floor_coverage(floor_pts, st.polygon)
        report(1.0)
        lab.end("objects", labrec.record_objects(lab, Pp, st, objects, coverage, cams_plan))

        report = stage("assets", 0.86, 0.97)
        # the twin row is only inserted when everything succeeded; its id is reserved now for storage keys
        twin_id = existing_twin_id or uid()
        prefix = f"twins/{twin_id}" if not existing_twin_id else f"scans/{scan_id}/result"
        created_prefix = None if existing_twin_id else prefix
        full = al.apply(P)
        if len(full) > 3_000_000:
            pick = np.random.default_rng(1).choice(len(full), 3_000_000, replace=False)
            full_c = C[pick]
            full = full[pick]
        else:
            full_c = C
        write_ply(work / "points.ply", full, full_c[:, ::-1])
        assets: dict[str, Any] = {"points": store.put_file(f"{prefix}/points.ply", work / "points.ply")}
        mesh = tsdf_mesh(rec, P, C, T_plan=al.T)
        if mesh is not None:
            V, F, VC = mesh
            write_ply(work / "mesh.ply", V, VC[:, ::-1], faces=F)
            assets["mesh"] = store.put_file(f"{prefix}/mesh.ply", work / "mesh.ply")
        from .splat import gsplat_available, points_to_splats

        if not gsplat_available() or not seg.available:
            info = points_to_splats(full, full_c, work, st.ceiling_height, s.splat_web_gaussians)
            for name in ("splat_web", "splat_noceiling"):
                if (work / f"{name}.splat").exists():
                    assets[name] = store.put_file(f"{prefix}/{name}.splat", work / f"{name}.splat")
            assets["splat_info"] = info
        assets["transform"] = np.eye(4).tolist()
        report(0.5)

        matched = unmatched = 0
        obj_rows = []
        for o in objects:
            item, score, swapped = match_detection(o.category, o.size, space_type)
            rot, size = o.rotation, o.size
            if item is not None and swapped:
                rot, size = normalize_angle(rot + math.pi / 2), (o.size[1], o.size[0], o.size[2])
            det: dict[str, Any] = {"category": o.category, "label": o.label, "source": o.source,
                                   "match_score": round(score, 3), "votes": o.votes, "color": o.color,
                                   "points": int(len(o.points))}
            crop = _crop_for(o, rec.views, al.T, anonymise) if store_frames else None
            crops = [store.put_bytes(f"{prefix}/crops/{o.key}.jpg", crop, "image/jpeg")] if crop else []
            if item is None:
                unmatched += 1
                pts = o.points
                if len(pts) > 20_000:
                    pts = pts[np.random.default_rng(2).choice(len(pts), 20_000, replace=False)]
                write_ply(work / f"{o.key}.ply", pts)
                block_key = store.put_file(f"{prefix}/blocks/{o.key}.ply", work / f"{o.key}.ply")
                from ..ai.labels import suggest_label

                sugg = suggest_label(crop, o.size, private_home=private_home, people_masked=seg.available)
                det["scan_block"] = {"points_uri": block_key, "suggested_label": sugg.get("label"), "color": o.color}
                det["label_suggestion"] = sugg
            else:
                matched += 1
            obj_rows.append(dict(object_key=o.key, category=o.category if item is None else item.category,
                                 library_id=item.id if item else None, label=o.label if item is None else None,
                                 pose={"x": o.center[0], "y": o.center[1], "z": o.elevation, "rotation": rot,
                                       "level": level_id},
                                 size=[float(v) for v in size], shape=o.shape, confidence=o.confidence,
                                 size_confidence=o.size_confidence, source="detected", status="pending",
                                 detection=det, crops=crops))
        auto_share = matched / max(len(objects), 1)

        splat_input = None
        if gsplat_available() and seg.available:
            import cv2

            views = []
            for kf in kfs[:: max(1, len(kfs) // 150)]:
                if kf.T_wc is None and rec.world == "ar":
                    continue
                v = next((vv for vv in rec.views if vv.kf.idx == kf.idx), None)
                if v is None:
                    continue
                ok, buf = cv2.imencode(".jpg", kf.image(), [cv2.IMWRITE_JPEG_QUALITY, 92])
                ikey = store.put_bytes(f"{prefix}/splat_input/{kf.idx:06d}.jpg", buf.tobytes(), "image/jpeg")
                mkey = None
                if kf.idx in masks:
                    ok, mb = cv2.imencode(".png", masks[kf.idx].astype(np.uint8) * 255)
                    mkey = store.put_bytes(f"{prefix}/splat_input/{kf.idx:06d}_mask.png", mb.tobytes(), "image/png")
                Kimg = kf.K.copy()
                Tp = al.T @ v.T_wc
                Tp[:3, :3] /= al.scale
                views.append({"image": ikey, "mask": mkey, "K": Kimg.tolist(), "T_wc": Tp.tolist()})
            store.put_bytes(f"{prefix}/splat_input/cameras.json", json.dumps({"views": views}).encode())
            splat_input = f"{prefix}/splat_input"
            assets["splat_input"] = splat_input
        report(1.0)
        lab.end("assets", labrec.record_assets(lab, store, assets))

        report = stage("review", 0.97, 1.0)
        geometry_conf = GEOMETRY_CONFIDENCE.get(rec.method, 0.7) * (1.0 if rec.dense else 0.75)
        geometry_conf *= float(np.clip((coverage or 0) / 0.8, 0.6, 1.0))
        layout = Layout(space_type=space_type, levels=[Level(id=level_id, height=st.ceiling_height)],
                        rooms=[st.room.model_copy(update={"level": level_id})],
                        walls=[w.model_copy(update={"level": level_id}) for w in st.walls], openings=st.openings,
                        columns=[c.model_copy(update={"level": level_id}) for c in st.columns],
                        stairs=[x.model_copy(update={"level": level_id}) for x in st.stairs],
                        metadata={"scan_id": scan_id})
        from ..schemas.layout import default_constraints

        layout = layout.model_copy(update={"constraints": default_constraints(space_type)})
        quality = build_report(bundle=bundle, kf_stats=kf_stats, keyframes=len(kfs), people_frames=people_frames,
                               masking=seg.available, face_blur=blur.available, method=rec.method,
                               fallback_errors=rec.diagnostics.get("fallback_errors", []), scale_source=scale_source,
                               scale_factor=scale, coverage=coverage, outline_from=st.diagnostics["outline_from"],
                               ceiling_measured=st.ceiling_measured, objects=len(objects), unmatched=unmatched,
                               dark_fraction=kf_stats.get("dark_frames", 0) / max(kf_stats.get("analysed", 1), 1))
        verdict = success_verdict(quality, kind=kind, method=rec.method, outline_from=st.diagnostics["outline_from"],
                                  inputs=len(kfs))
        lab.set_verdict(verdict)
        lab.end("review", labrec.record_review(lab, quality, verdict), flush=False)
        with SessionLocal() as db:
            scan = db.get(Scan, scan_id)
            if existing_twin_id:
                # an extra room / floor for an existing twin: keep the result for the stitching step
                scan.quality = {**(scan.quality or {}), **quality, "thumbnails": thumbs, "lab": lab.snapshot(),
                                "result": {"layout": layout.model_dump(mode="json"), "assets": assets,
                                           "objects": obj_rows}}
                scan.status, scan.progress, scan.stage = "review", 1.0, "stitch"
                scan.completed_at = datetime.now(timezone.utc)
                db.commit()
                enqueue(db, "twin.stitch", {"twin_id": twin_id, "scan_id": scan_id, "transform": None,
                                            "level_id": level_id, "refine": True}, org_id=org_id,
                        space_id=scan.space_id)
                return {"twin_id": twin_id, "stitch": True}
            from ..services.twins import next_twin_version

            twin = Twin(id=twin_id, space_id=scan.space_id, version=next_twin_version(db, scan.space_id),
                        source="scan", created_by=scan.created_by)
            db.add(twin)
            twin.layout = layout.model_dump(mode="json")
            twin.assets = assets
            twin.scale_source = scale_source
            twin.scale_factor = scale
            twin.status = "review"
            for row in obj_rows:
                db.add(TwinObject(twin_id=twin_id, **row))
            db.flush()
            conf = {r["object_key"]: r["size_confidence"] for r in obj_rows}
            from ..services.twins import assemble_layout

            objs = list(db.query(TwinObject).filter(TwinObject.twin_id == twin_id))
            full_layout = assemble_layout(twin, objs)
            twin.dimension_report = {
                **dimension_report(full_layout, scale_source=scale_source, geometry_confidence=geometry_conf,
                                   object_confidence=conf),
                "geometry_confidence": geometry_conf, "auto_converted_share": auto_share,
                "ceiling_height": st.ceiling_height, "quality": {"score": quality["score"]},
                "diagnostics": {**st.diagnostics, "reconstruction": rec.method, "alignment": al.diagnostics},
            }
            scan.twin_id = twin_id
            scan.quality = {**(scan.quality or {}), **quality, "thumbnails": thumbs, "lab": lab.snapshot()}
            scan.status, scan.progress, scan.stage = "review", 1.0, "review"
            scan.completed_at = datetime.now(timezone.utc)
            db.commit()
            if splat_input:
                enqueue(db, "twin.splat", {"twin_id": twin_id}, org_id=org_id, space_id=scan.space_id)
        report(1.0)
        return {"twin_id": twin_id, "objects": len(objects), "method": rec.method, "scale_source": scale_source,
                "verdict": verdict["level"]}
    except PipelineError as e:
        lab_index = _lab_stopped(
            lab, lambda name, err=e: failure_verdict(err.message, err.hint, kind, labrec.STAGE_TITLES.get(name)),
            summary=e.message, notes=[e.hint] if e.hint else None)
        _fail(scan_id, e.message + (f" — {e.hint}" if e.hint else ""), lab_index)
        _drop_partial(created_prefix)
        raise
    except JobCancelled:
        lab_index = _lab_stopped(lab, lambda name: cancelled_verdict(), summary="Cancelled", status="skipped")
        with SessionLocal() as db:
            scan = db.get(Scan, scan_id)
            if scan is not None:
                scan.status = "cancelled"
                if lab_index is not None:
                    scan.quality = {**(scan.quality or {}), "lab": lab_index}
                db.commit()
        _drop_partial(created_prefix)
        raise
    except Exception as e:
        _lab_stopped(lab, lambda name, err=e: crash_verdict(err, labrec.STAGE_TITLES.get(name)),
                     summary="Stopped by an internal error", flush=True)
        _drop_partial(created_prefix)
        raise
    finally:
        if bundle is not None:
            bundle.close()
        shutil.rmtree(work, ignore_errors=True)


def _lab_stopped(lab: labrec.LabRecorder, verdict_for: Callable[[str | None], dict[str, Any]], *,
                 summary: str | None = None, notes: list[str] | None = None, status: str = "failed",
                 flush: bool = False) -> dict[str, Any] | None:
    """Closes the Lab timeline of a run that stopped (never raises: the original error must surface)."""
    try:
        name = lab.stopped_stage()
        lab.finish_failed(verdict_for(name), summary=summary, notes=notes, status=status)
        if flush:
            lab.flush()
        return lab.snapshot()
    except Exception:  # noqa: BLE001
        log.exception("could not close the Pipeline Lab timeline")
        return None


def _drop_partial(prefix: str | None) -> None:
    if prefix:
        try:
            get_storage().delete_prefix(prefix)
        except Exception:  # pragma: no cover - best effort
            log.warning("could not remove partial assets under %s", prefix)


def _fail(scan_id: str, message: str, lab_index: dict[str, Any] | None = None) -> None:
    with SessionLocal() as db:
        scan = db.get(Scan, scan_id)
        if scan is not None:
            scan.status, scan.error = "failed", message[:2000]
            if lab_index is not None:
                scan.quality = {**(scan.quality or {}), "lab": lab_index}
            db.commit()


def on_scan_job_failed(payload: dict[str, Any], error: str) -> None:
    with SessionLocal() as db:
        scan = db.get(Scan, payload.get("scan_id"))
        if scan is None:
            return
        if "cancel" in error.lower():
            scan.status = "cancelled"
        elif scan.status not in ("failed", "cancelled"):
            scan.status = "failed"
            scan.error = scan.error or ("Processing failed: " + error.splitlines()[0][:500])
        twin = db.get(Twin, scan.twin_id) if scan.twin_id else None
        if twin is not None and twin.status == "processing":
            twin.status = "draft"
        lab = (scan.quality or {}).get("lab")
        if isinstance(lab, dict) and not lab.get("verdict"):
            # the run died without closing its Lab timeline (e.g. a stale worker): close it here
            lab = copy.deepcopy(lab)
            cancelled = scan.status == "cancelled"
            for st in lab.get("stages") or []:
                if st.get("status") == "running":
                    st["status"] = "skipped" if cancelled else "failed"
                elif st.get("status") == "pending":
                    st["status"] = "skipped"
            lab["verdict"] = cancelled_verdict() if cancelled else failure_verdict(scan.error or "Processing failed",
                                                                                   None, scan.kind)
            scan.quality = {**(scan.quality or {}), "lab": lab}
        db.commit()
