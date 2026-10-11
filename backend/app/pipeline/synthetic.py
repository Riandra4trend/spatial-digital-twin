"""Synthetic capture bundles with ground truth (tests, demos and accuracy benchmarks).

A vectorised ray caster renders a textured room with box furniture, a door and a window from a walkthrough
trajectory, and writes exactly what the capture app would upload: video.mp4, frames.jsonl (ARKit convention,
column-major camera-to-world, OpenGL camera axes, y-up world), depth.zip (16-bit millimetres) and manifest.json.
"""
from __future__ import annotations

import json
import math
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .geometry3d import GL_TO_CV, Y_UP_TO_Z_UP


@dataclass
class SynthBox:
    name: str
    category: str
    lo: tuple[float, float, float]
    hi: tuple[float, float, float]
    color: tuple[int, int, int]  # BGR

    @property
    def size(self) -> tuple[float, float, float]:
        return tuple(float(h - l) for l, h in zip(self.lo, self.hi))  # type: ignore[return-value]

    @property
    def center(self) -> tuple[float, float]:
        return ((self.lo[0] + self.hi[0]) / 2, (self.lo[1] + self.hi[1]) / 2)


@dataclass
class SynthScene:
    W: float = 7.2
    D: float = 5.4
    H: float = 2.9
    boxes: list[SynthBox] = field(default_factory=list)
    door: tuple[float, float, float] = (1.0, 1.9, 2.1)            # wall y=0: x0, x1, top
    window: tuple[float, float, float, float] = (1.5, 3.5, 0.9, 2.1)  # wall x=W: y0, y1, sill, top


def default_scene() -> SynthScene:
    W, D = 7.2, 5.4
    return SynthScene(W=W, D=D, H=2.9, boxes=[
        SynthBox("table A", "table", (2.0, 2.0, 0.0), (3.2, 2.7, 0.75), (60, 110, 160)),
        SynthBox("table B", "table", (4.4, 2.0, 0.0), (5.6, 2.7, 0.75), (60, 110, 160)),
        SynthBox("chair A", "chair", (2.4, 3.3, 0.0), (2.85, 3.75, 0.85), (40, 60, 120)),
        SynthBox("counter", "counter", (2.2, D - 0.6, 0.0), (4.6, D, 1.05), (90, 90, 90)),
        SynthBox("shelf", "shelf", (0.0, 3.0, 0.0), (0.4, 4.0, 1.9), (150, 150, 200)),
    ])


def _hash(ix: np.ndarray, iy: np.ndarray, iz: np.ndarray, seed: float) -> np.ndarray:
    v = np.sin(ix * 12.9898 + iy * 78.233 + iz * 37.719 + seed) * 43758.5453
    return v - np.floor(v)


def _texture(p: np.ndarray, base: np.ndarray, seed: float) -> np.ndarray:
    """Procedural multi-scale texture so stereo and feature matching have something to lock on to."""
    a = _hash(np.floor(p[:, 0] / 0.06), np.floor(p[:, 1] / 0.06), np.floor(p[:, 2] / 0.06), seed)
    b = _hash(np.floor(p[:, 0] / 0.017), np.floor(p[:, 1] / 0.017), np.floor(p[:, 2] / 0.017), seed + 3.1)
    f = 0.55 + 0.3 * a + 0.25 * b
    return np.clip(base[None, :] * f[:, None], 0, 255)


def render(scene: SynthScene, K: np.ndarray, T_wc: np.ndarray, w: int, h: int) -> tuple[np.ndarray, np.ndarray]:
    """BGR image and z-depth for an OpenCV camera in plan coordinates (z up)."""
    vs, us = np.mgrid[0:h, 0:w]
    dc = np.stack([(us + 0.5 - K[0, 2]) / K[0, 0], (vs + 0.5 - K[1, 2]) / K[1, 1], np.ones_like(us, float)], -1)
    d = dc.reshape(-1, 3) @ T_wc[:3, :3].T  # t along d equals the camera z-depth
    o = T_wc[:3, 3]
    n = d.shape[0]
    with np.errstate(divide="ignore", invalid="ignore"):
        inv = 1.0 / d
    lo = np.array([0.0, 0.0, 0.0])
    hi = np.array([scene.W, scene.D, scene.H])
    t_exit = np.min(np.where(d > 0, (hi - o) * inv, (lo - o) * inv), axis=1)
    hit = o + d * t_exit[:, None]
    # openings let rays through to an outer hall
    x0, x1, top = scene.door
    through = (np.abs(hit[:, 1]) < 1e-6) & (hit[:, 0] > x0) & (hit[:, 0] < x1) & (hit[:, 2] < top)
    y0, y1, sill, wtop = scene.window
    through |= (np.abs(hit[:, 0] - scene.W) < 1e-6) & (hit[:, 1] > y0) & (hit[:, 1] < y1) & (hit[:, 2] > sill) & (hit[:, 2] < wtop)
    t = t_exit.copy()
    if through.any():
        olo, ohi = np.array([-4.0, -4.0, 0.0]), np.array([scene.W + 4, scene.D + 4, scene.H + 0.5])
        t[through] = np.min(np.where(d[through] > 0, (ohi - o) * inv[through], (olo - o) * inv[through]), axis=1)
    color_id = np.full(n, -1)
    for bi, b in enumerate(scene.boxes):
        bl, bh = np.array(b.lo), np.array(b.hi)
        with np.errstate(invalid="ignore"):
            t1, t2 = (bl - o) * inv, (bh - o) * inv
        tn = np.nanmax(np.minimum(t1, t2), axis=1)
        tf = np.nanmin(np.maximum(t1, t2), axis=1)
        ok = (tn <= tf) & (tn > 0.05) & (tn < t)
        t[ok] = tn[ok]
        color_id[ok] = bi
    p = o + d * t[:, None]
    img = np.zeros((n, 3))
    room = color_id < 0
    eps = 1e-4
    floor = room & (p[:, 2] < eps)
    ceil = room & (p[:, 2] > scene.H - eps) & (p[:, 2] < scene.H + 0.4)
    walls = room & ~floor & ~ceil
    img[floor] = _texture(p[floor], np.array([120.0, 140.0, 165.0]), 1.0)
    img[ceil] = _texture(p[ceil], np.array([235.0, 235.0, 235.0]), 2.0)
    img[walls] = _texture(p[walls], np.array([200.0, 215.0, 225.0]), 3.0)
    for bi, b in enumerate(scene.boxes):
        sel = color_id == bi
        if sel.any():
            img[sel] = _texture(p[sel], np.array(b.color, float), 10.0 + bi)
    # simple shading by surface orientation so planes contrast
    shade = np.ones(n)
    shade[np.abs(p[:, 2] - 0) < eps] = 0.95
    img *= shade[:, None]
    return img.reshape(h, w, 3).astype(np.uint8), t.reshape(h, w).astype(np.float32)


def look_at(eye: np.ndarray, target: np.ndarray) -> np.ndarray:
    """OpenCV camera-to-world looking from eye to target with the image 'down' towards -z (plan)."""
    fwd = target - eye
    fwd /= np.linalg.norm(fwd)
    right = np.cross(fwd, np.array([0.0, 0.0, 1.0]))
    right /= np.linalg.norm(right)
    down = np.cross(fwd, right)
    T = np.eye(4)
    T[:3, 0], T[:3, 1], T[:3, 2], T[:3, 3] = right, down, fwd, eye
    return T


def trajectory(scene: SynthScene, n: int, loops: float = 2.0, yaw_amplitude_deg: float = 110.0,
               eye_height: float = 1.4, pitch_amplitude_deg: float = 30.0, tight_loop: bool = True) -> list[np.ndarray]:
    """Two loops (wide then tight) like a technician following the capture guidance: the view sweeps from the
    walls to the room centre and the pitch goes from the floor up to the ceiling.

    The defaults reproduce the original fixture exactly. Structure-from-motion tests use a slower walk: one loop,
    a smaller yaw sway and ``tight_loop=False`` (the wide→tight switch is a jump between two frames)."""
    cx, cy = scene.W / 2, scene.D / 2
    poses = []
    for k in range(n):
        u = k / n
        a = 2 * math.pi * loops * u
        r = 0.72 if u < 0.5 or not tight_loop else 0.42
        ax, ay = max(scene.W / 2 - 0.9, 0.5) * r / 0.72, max(scene.D / 2 - 0.9, 0.4) * r / 0.72
        eye = np.array([cx + ax * math.cos(a), cy + ay * math.sin(a), eye_height + 0.05 * math.sin(7 * a)])
        heading = a + math.pi / 2
        yaw = heading + math.radians(yaw_amplitude_deg) * math.sin(2.5 * a)
        pitch = math.radians(-14 + pitch_amplitude_deg * math.sin(3.3 * a))
        fwd = np.array([math.cos(yaw) * math.cos(pitch), math.sin(yaw) * math.cos(pitch), math.sin(pitch)])
        poses.append(look_at(eye, eye + fwd))
    return poses


def write_bundle(out: Path, scene: SynthScene | None = None, n_frames: int = 160, w: int = 480, h: int = 360,
                 fps: float = 10.0, depth_every: int = 2, depth_noise_m: float = 0.005,
                 with_depth: bool = True, seed: int = 0, loops: float = 2.0, yaw_amplitude_deg: float = 110.0,
                 hfov_deg: float = 66.0, eye_height: float = 1.4, tight_loop: bool = True) -> dict:
    """Render a capture bundle into ``out``; returns the ground truth. The trajectory/lens parameters default to
    the original fixture (byte-identical output); ``hfov_deg`` lets tests use a lens other than the 66° that
    the pipeline assumes when intrinsics are unknown."""
    import cv2

    scene = scene or default_scene()
    out.mkdir(parents=True, exist_ok=True)
    f = (w / 2) / math.tan(math.radians(hfov_deg) / 2)
    K = np.array([[f, 0, w / 2], [0, f, h / 2], [0, 0, 1.0]])
    rng = np.random.default_rng(seed)
    vw = cv2.VideoWriter(str(out / "video.mp4"), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
    if not vw.isOpened():
        raise RuntimeError("OpenCV cannot write MP4 on this machine")
    plan_to_ar = np.linalg.inv(Y_UP_TO_Z_UP)
    dz = zipfile.ZipFile(out / "depth.zip", "w", zipfile.ZIP_STORED) if with_depth else None
    lines = []
    dw, dh = w // 2, h // 2
    Kd = K.copy()
    Kd[:2] /= 2
    for i, T_plan in enumerate(trajectory(scene, n_frames, loops, yaw_amplitude_deg, eye_height, tight_loop=tight_loop)):
        img, _ = render(scene, K, T_plan, w, h)
        vw.write(img)
        T_gl_ar = plan_to_ar @ T_plan @ GL_TO_CV
        rec = {"i": i, "t": i / fps, "ts": 1000.0 + i / fps, "pose": T_gl_ar.flatten(order="F").tolist(),
               "intrinsics": [K[0, 0], K[1, 1], K[0, 2], K[1, 2]], "image_size": [w, h], "tracking": "normal"}
        if dz is not None and i % depth_every == 0:
            _, depth = render(scene, Kd, T_plan, dw, dh)
            depth = depth + rng.normal(0, depth_noise_m, depth.shape).astype(np.float32)
            mm = np.clip(depth * 1000, 0, 65535).astype(np.uint16)
            mm[depth > 5.5] = 0  # LiDAR range limit
            ok, buf = cv2.imencode(".png", mm)
            dz.writestr(f"depth/{i:06d}.png", buf.tobytes())
            conf = np.full(mm.shape, 2, np.uint8)
            conf[mm == 0] = 0
            ok, cbuf = cv2.imencode(".png", conf)
            dz.writestr(f"depth/{i:06d}_conf.png", cbuf.tobytes())
            rec["depth"] = f"depth/{i:06d}.png"
            rec["depth_conf"] = f"depth/{i:06d}_conf.png"
        lines.append(json.dumps(rec))
    vw.release()
    if dz is not None:
        dz.close()
    (out / "frames.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    manifest = {
        "format": "sdt-capture", "version": 1, "platform": "synthetic", "app_version": "test",
        "device": {"model": "synthetic", "os": "n/a", "has_lidar": with_depth, "has_depth_api": with_depth},
        "duration_s": n_frames / fps, "video": {"file": "video.mp4", "width": w, "height": h, "fps": fps, "codec": "mp4v"},
        "pose_convention": "opengl", "pose_layout": "column_major_4x4", "world_up": "+y",
        "depth": {"available": with_depth, "width": dw, "height": dh, "units": "mm", "source": "lidar",
                  "every_nth_frame": depth_every},
        "scale_reference": None, "consent": {"owner_consent": True},
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    if not with_depth:
        (out / "depth.zip").unlink(missing_ok=True)
    return {"room": (scene.W, scene.D, scene.H), "boxes": [(b.name, b.category, b.center, b.size) for b in scene.boxes],
            "door": scene.door, "window": scene.window}


def photo_poses(scene: SynthScene, n: int, seed: int = 0, eye_height: float = 1.45) -> list[np.ndarray]:
    """Viewpoints of someone photographing a room: walking around it near the walls and looking across the room
    (towards the centre, ±35° to the sides, slightly down), in walking order."""
    rng = np.random.default_rng(seed)
    cx, cy = scene.W / 2, scene.D / 2
    ax, ay = max(scene.W / 2 - 0.9, 0.5), max(scene.D / 2 - 0.9, 0.4)
    poses = []
    for k in range(n):
        a = 2 * math.pi * k / n + rng.uniform(-0.05, 0.05)
        eye = np.array([cx + ax * math.cos(a), cy + ay * math.sin(a), eye_height + rng.uniform(-0.08, 0.08)])
        yaw = math.atan2(cy - eye[1], cx - eye[0]) + math.radians(35) * math.sin(3 * a) + rng.uniform(-0.1, 0.1)
        pitch = math.radians(-10 + rng.uniform(-6, 6))
        fwd = np.array([math.cos(yaw) * math.cos(pitch), math.sin(yaw) * math.cos(pitch), math.sin(pitch)])
        poses.append(look_at(eye, eye + fwd))
    return poses


def render_photo_set(out: Path, n: int = 24, w: int = 640, h: int = 480, seed: int = 0,
                     scene: SynthScene | None = None, f35: int = 26, portrait_every: int = 0,
                     shuffle: bool = True) -> dict:
    """Render ``n`` JPEG photos ``photo_0001.jpg``… of the synthetic room as a phone would save them: EXIF with
    Make/Model, FocalLength and FocalLengthIn35mmFilm (the pixel focal is chosen so f35 is an integer, i.e. it
    matches what an EXIF reader computes: f_px = f35 · diagonal / 43.27). Every ``portrait_every``-th photo is
    portrait (w and h swapped, same lens). Files are shuffled unless ``shuffle=False``, as an upload is unordered.

    Returns the ground truth: ``names``, ``poses`` (plan frame, z up, OpenCV camera-to-world 4x4 lists),
    ``K`` per photo, ``f35``, ``walk_order`` (photo index of each walking-order position) and ``room``."""
    from PIL import ExifTags, Image

    scene = scene or default_scene()
    out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    poses = photo_poses(scene, n, seed)
    order = rng.permutation(n) if shuffle else np.arange(n)
    names, Ks, Ts = [], [], []
    for k in range(n):
        T = poses[int(order[k])]
        portrait = portrait_every > 0 and k % portrait_every == portrait_every - 1
        pw, ph = (h, w) if portrait else (w, h)
        f = f35 * math.hypot(pw, ph) / 43.27
        K = np.array([[f, 0, pw / 2], [0, f, ph / 2], [0, 0, 1.0]])
        img, _ = render(scene, K, T, pw, ph)
        exif = Image.Exif()
        exif[0x010F] = "SDT"                                   # Make
        exif[0x0110] = "synthetic room"                        # Model
        sub = exif.get_ifd(ExifTags.IFD.Exif)
        sub[0xA405] = int(f35)                                 # FocalLengthIn35mmFilm
        sub[0x920A] = round(f35 * 6.0 / 26.0, 2)               # FocalLength (mm, a typical phone sensor)
        name = f"photo_{k + 1:04d}.jpg"
        Image.fromarray(np.ascontiguousarray(img[:, :, ::-1])).save(out / name, "JPEG", quality=92, exif=exif)
        names.append(name)
        Ks.append(K.tolist())
        Ts.append(T.tolist())
    walk = np.argsort(order).tolist()  # walk_order[j] = photo index taken at walking position j
    return {"names": names, "poses": Ts, "K": Ks, "f35": int(f35), "walk_order": [int(i) for i in walk],
            "room": (scene.W, scene.D, scene.H)}
