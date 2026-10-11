"""Capture quality report: the capture-guidance thresholds (docs/CAPTURE_BUNDLE.md §5) re-checked server side,
plus reconstruction coverage, so a technician knows what to fix before rescanning — and the plain-language verdict
the Pipeline Lab shows at the end of a run ("works", "partial" or "failed")."""
from __future__ import annotations

import math
import re
from typing import Any

import numpy as np

from .bundle import CaptureBundle

METHOD_LABELS = {
    "lidar": "device tracking + depth sensor",
    "stereo": "device tracking + stereo matching",
    "mapanything": "MapAnything (GPU)",
    "colmap": "COLMAP structure-from-motion",
    "sfm_cpu": "structure-from-motion on the CPU (OpenCV)",
    "mono": "a single-view depth estimate",
}
SCALE_LABELS = {
    "lidar": "the depth sensor", "device_poses": "the phone's motion tracking", "aruco": "the printed ArUco marker",
    "reference_distance": "the tape-measured reference distance", "model": "the depth model's metric estimate",
    "prior": "the typical camera height", "unknown": "an unknown scale", "manual": "a manual measurement",
}
KIND_TIPS = {
    "photo_set": [
        "Add 20–60 overlapping photos walking around the room: each photo should share about two-thirds of its view "
        "with the next one.",
        "Keep the camera upright at chest height, do not zoom, and include the floor and the tops of the walls.",
    ],
    "video_upload": [
        "Walk slowly around the room twice (about 0.5 m/s), keeping the camera level and turning gently.",
        "Record 30–90 s in good light with the floor and the tops of the walls in view.",
    ],
    "phone_capture": [
        "Follow the capture app's guidance: two slow loops with the floor and the ceiling in view.",
        "A phone with a LiDAR sensor gives the most reliable result.",
    ],
}
FEW_PHOTOS = 20


def motion_stats(bundle: CaptureBundle) -> dict[str, Any]:
    """Walking speed, turn rate and loop closure from device poses ({} for plain videos and photo sets)."""
    fr = [f for f in bundle.frames if f.tracking == "normal"]
    if len(fr) < 3:
        return {}
    t = np.array([f.t for f in fr])
    pos = np.array([f.T_wc[:3, 3] for f in fr])
    dt = np.diff(t)
    ok = dt > 1e-3
    lin = np.linalg.norm(np.diff(pos, axis=0), axis=1)[ok] / dt[ok]
    ang = []
    for a, b, d in zip(fr[:-1], fr[1:], dt):
        if d <= 1e-3:
            continue
        c = (np.trace(a.T_wc[:3, :3].T @ b.T_wc[:3, :3]) - 1) / 2
        ang.append(math.degrees(math.acos(max(-1.0, min(1.0, c)))) / d)
    ang = np.array(ang)
    fast = (lin > 0.8) | (ang[: len(lin)] > 60) if len(ang) >= len(lin) else lin > 0.8
    path = float(np.linalg.norm(np.diff(pos, axis=0), axis=1).sum())
    later = t - t[0] > 60
    loop = float(np.min(np.linalg.norm(pos[later] - pos[0], axis=1))) if later.any() else None
    return {
        "median_speed_mps": float(np.median(lin)) if len(lin) else None,
        "p95_speed_mps": float(np.percentile(lin, 95)) if len(lin) else None,
        "p95_turn_dps": float(np.percentile(ang, 95)) if len(ang) else None,
        "fast_fraction": float(fast.mean()) if len(fast) else 0.0,
        "path_length_m": path,
        "loop_closure_m": loop,
        "tracking_normal_fraction": len(fr) / max(len(bundle.frames), 1),
    }


def floor_coverage(points_xy_floor: np.ndarray, room_polygon: np.ndarray, cell: float = 0.25) -> float:
    import shapely

    poly = shapely.Polygon(room_polygon)
    if poly.area <= 0 or len(points_xy_floor) == 0:
        return 0.0
    keys = {(int(x // cell), int(y // cell)) for x, y in points_xy_floor}
    minx, miny, maxx, maxy = poly.bounds
    xs = np.arange(minx + cell / 2, maxx, cell)
    ys = np.arange(miny + cell / 2, maxy, cell)
    gx, gy = np.meshgrid(xs, ys)
    inside = shapely.contains_xy(poly, gx.ravel(), gy.ravel())
    cx, cy = gx.ravel()[inside], gy.ravel()[inside]
    if len(cx) == 0:
        return 0.0
    seen = sum(1 for x, y in zip(cx, cy) if (int(x // cell), int(y // cell)) in keys)
    return seen / len(cx)


def build_report(*, bundle: CaptureBundle, kf_stats: dict[str, Any], keyframes: int, people_frames: int,
                 masking: bool, face_blur: bool, method: str, fallback_errors: list[str], scale_source: str,
                 scale_factor: float, coverage: float | None, outline_from: str, ceiling_measured: bool,
                 objects: int, unmatched: int, dark_fraction: float) -> dict[str, Any]:
    motion = motion_stats(bundle)
    warnings: list[dict[str, str]] = []
    photos = bundle.is_photo_set

    def warn(code: str, msg: str, hint: str) -> None:
        warnings.append({"code": code, "message": msg, "hint": hint})

    if motion.get("fast_fraction", 0) > 0.1:
        warn("too_fast", f"Moved too fast in {motion['fast_fraction']:.0%} of the walkthrough",
             "Walk at about 0.5 m/s and turn slowly.")
    if motion.get("tracking_normal_fraction", 1) < 0.85:
        warn("tracking", "Device tracking was limited for part of the scan", "Point at textured areas and add light.")
    if motion.get("loop_closure_m") is not None and motion["loop_closure_m"] > 1.5:
        warn("no_loop", "The walkthrough never returned to its start", "Finish where you started (second loop).")
    if photos and keyframes < FEW_PHOTOS:
        warn("few_photos", f"Only {keyframes} photo{'s' if keyframes != 1 else ''} could be used", KIND_TIPS["photo_set"][0])
    if coverage is not None and coverage < 0.8:
        warn("coverage", f"Only {coverage:.0%} of the floor was seen",
             "Cover the corners with more overlapping photos." if photos else "Walk a second loop and cover the corners.")
    if dark_fraction > 0.2:
        warn("dark", f"{dark_fraction:.0%} of {'photos' if photos else 'frames'} were very dark",
             "Turn on more lights before scanning.")
    if kf_stats.get("blurry_rejected", 0) > 0.3 * max(keyframes, 1):
        warn("blur", f"Many {'photos' if photos else 'frames'} were blurred",
             "Hold the camera still for each photo." if photos else "Move slower; avoid quick pans.")
    if people_frames and not masking:
        warn("people", "People may be visible and no person detector is installed",
             "Install RF-DETR on the worker; the photoreal layer was not generated for privacy.")
    if outline_from != "walls":
        warn("outline", "The room outline was inferred from partial evidence",
             "Check the walls in review; scan the full perimeter including the top of the walls.")
    if not ceiling_measured:
        warn("ceiling", "The ceiling was not seen; the height is estimated",
             "Include the ceiling in a few photos." if photos else "Tilt the phone up while walking.")
    if scale_source in ("prior", "unknown", "model"):
        warn("scale", "The scale is estimated automatically (±5% or worse)",
             "Enter one tape-measured distance in review (±2%), or use a printed ArUco marker.")
    if method == "stereo":
        warn("no_depth", "No depth sensor or GPU reconstruction was available; dimensions are approximate",
             "Use a LiDAR phone or enable the GPU worker (MapAnything), and enter a reference distance.")
    elif method in ("sfm_cpu", "mono"):
        warn("no_depth", "The 3D comes from the images alone (no depth sensor); dimensions are approximate",
             "Enter one tape-measured distance in review, or capture with a LiDAR phone.")
    if method == "mono":
        warn("single_view", "Single-view estimate: the 3D was predicted from one viewpoint by a depth model",
             KIND_TIPS["photo_set"][0])
    if unmatched:
        warn("unmatched", f"{unmatched} item(s) could not be matched to the library",
             "Review the scanned blocks and pick a library item or keep them as blocks.")
    score = 100
    score -= 15 * sum(1 for w in warnings if w["code"] in ("too_fast", "tracking", "coverage", "no_depth",
                                                           "single_view"))
    score -= 8 * sum(1 for w in warnings if w["code"] in ("no_loop", "dark", "blur", "outline", "ceiling", "scale",
                                                          "few_photos"))
    report: dict[str, Any] = {
        "score": max(0, score),
        "device": bundle.manifest.get("device"),
        "keyframes": keyframes, "keyframe_stats": kf_stats, "motion": motion,
        "depth": {"available": bundle.has_depth, "source": bundle.depth_source},
        "people": {"frames_with_people": people_frames, "masked": masking, "faces_blurred": face_blur or masking},
        "reconstruction": {"method": method, "fallbacks_tried": fallback_errors},
        "scale": {"source": scale_source, "factor": scale_factor},
        "coverage": coverage, "outline_from": outline_from, "objects": objects, "unmatched": unmatched,
        "warnings": warnings,
    }
    if photos:
        report["photo_count"] = len(bundle.photos)  # the per-photo probe results stay in quality["photos"]
    else:
        report["video"] = {"width": bundle.video_size[0], "height": bundle.video_size[1], "fps": bundle.fps,
                           "frames": bundle.frame_count, "duration_s": bundle.frame_count / max(bundle.fps, 1e-6)}
    return report


# ------------------------------------------------------------------------------------------- Pipeline Lab verdict
def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out = []
    for s in items:
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def success_verdict(report: dict[str, Any], *, kind: str, method: str, outline_from: str, inputs: int) -> dict[str, Any]:
    """A twin was produced: "works" when the quality score is ≥ 75 and the outline came from walls, else "partial"."""
    score = int(report.get("score") or 0)
    works = score >= 75 and outline_from == "walls"
    what = "photos" if kind == "photo_set" else "keyframes"
    scale = report.get("scale") or {}
    src = scale.get("source")
    reasons = [f"3D twin built from {inputs} {what} with {METHOD_LABELS.get(method, method)}",
               f"Real-world scale from {SCALE_LABELS.get(src, src or 'an unknown source')}",
               "Room outline traced from the walls" if outline_from == "walls"
               else f"Room outline inferred from partial evidence ({outline_from.replace('_', ' ')})"]
    n_obj = int(report.get("objects") or 0)
    if n_obj:
        reasons.append(f"{n_obj} piece{'s' if n_obj != 1 else ''} of furniture detected")
    warnings = report.get("warnings") or []
    reasons += [w["message"] for w in warnings if w["code"] not in ("outline", "unmatched")]
    steps = ["Open the twin in review, confirm the furniture and publish it." if works
             else "Open the twin in review and check the walls and furniture before publishing."]
    steps += [w["hint"] for w in warnings]
    if not works:
        steps += KIND_TIPS.get(kind, [])[:1]
    headline = ("It works: your room is now a 3D twin" if works
                else "Partly there: the twin is ready but needs a few checks")
    return {"level": "works" if works else "partial", "headline": headline, "reasons": _dedupe(reasons)[:8],
            "next_steps": _dedupe(steps)[:6], "score": score}


def failure_verdict(message: str, hint: str | None = None, kind: str | None = None,
                    stage_title: str | None = None) -> dict[str, Any]:
    """The pipeline stopped with an actionable error: the message is the headline, the hint and tips for the capture
    kind are the next steps. "x failed (a: …; b: …)" lists every attempt as a reason."""
    headline, reasons = message.strip() or "Processing failed", []
    m = re.match(r"^(.*?) \((.+)\)$", headline, re.S)
    if m and (":" in m.group(2) or ";" in m.group(2)):
        headline, reasons = m.group(1), [r.strip() for r in m.group(2).split(";") if r.strip()]
    headline = headline[:1].upper() + headline[1:]
    if stage_title:
        reasons.insert(0, f"Stopped at “{stage_title}”")
    steps = ([hint] if hint else []) + KIND_TIPS.get(kind or "", [])
    return {"level": "failed", "headline": headline, "reasons": _dedupe(reasons)[:8], "next_steps": _dedupe(steps)[:6],
            "score": 0}


def cancelled_verdict() -> dict[str, Any]:
    return {"level": "failed", "headline": "Processing was cancelled", "reasons": ["Cancelled before it finished"],
            "next_steps": ["Retry the scan to process it again."], "score": 0}


def crash_verdict(exc: BaseException, stage_title: str | None = None) -> dict[str, Any]:
    reasons = [f"Stopped at “{stage_title}”"] if stage_title else []
    reasons.append(f"{type(exc).__name__}: {str(exc)[:240]}")
    return {"level": "failed", "headline": "Processing stopped because of an internal error", "reasons": reasons,
            "next_steps": ["Retry the scan.", "If it fails again, share the scan id with your administrator."],
            "score": 0}
