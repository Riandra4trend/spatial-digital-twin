"""3D geometry utilities in numpy/scipy (Open3D is optional and blocked on some managed machines)."""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np
from scipy.spatial import cKDTree

GL_TO_CV = np.diag([1.0, -1.0, -1.0, 1.0])
# AR worlds are y-up; plan coordinates are z-up: (x, y, z)_ar -> (x, -z, y)_plan
Y_UP_TO_Z_UP = np.array([[1, 0, 0, 0], [0, 0, -1, 0], [0, 1, 0, 0], [0, 0, 0, 1]], dtype=np.float64)


def transform(T: np.ndarray, P: np.ndarray) -> np.ndarray:
    return P @ T[:3, :3].T + T[:3, 3]


def make_T(R: np.ndarray | None = None, t: np.ndarray | None = None, s: float = 1.0) -> np.ndarray:
    T = np.eye(4)
    if R is not None:
        T[:3, :3] = s * R
    elif s != 1.0:
        T[:3, :3] = s * np.eye(3)
    if t is not None:
        T[:3, 3] = t
    return T


def rot_z(theta: float) -> np.ndarray:
    c, s = math.cos(theta), math.sin(theta)
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1.0]])


def rotation_between(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Smallest rotation taking unit vector a onto unit vector b."""
    a = a / np.linalg.norm(a)
    b = b / np.linalg.norm(b)
    v = np.cross(a, b)
    c = float(np.dot(a, b))
    if np.linalg.norm(v) < 1e-9:
        if c > 0:
            return np.eye(3)
        axis = np.cross(a, [1.0, 0, 0])
        if np.linalg.norm(axis) < 1e-6:
            axis = np.cross(a, [0, 1.0, 0])
        axis /= np.linalg.norm(axis)
        K = np.array([[0, -axis[2], axis[1]], [axis[2], 0, -axis[0]], [-axis[1], axis[0], 0]])
        return np.eye(3) + 2 * K @ K
    K = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + K + K @ K * (1.0 / (1.0 + c))


def umeyama(src: np.ndarray, dst: np.ndarray, with_scale: bool = True) -> tuple[float, np.ndarray, np.ndarray, float]:
    """Similarity (s, R, t) minimising ||dst - (s R src + t)||. Returns (s, R, t, rms)."""
    src, dst = np.asarray(src, float), np.asarray(dst, float)
    if len(src) < 3:
        raise ValueError("need at least 3 correspondences")
    mu_s, mu_d = src.mean(0), dst.mean(0)
    xs, xd = src - mu_s, dst - mu_d
    var_s = (xs ** 2).sum() / len(src)
    if var_s < 1e-12:
        raise ValueError("degenerate correspondences")
    cov = xd.T @ xs / len(src)
    U, S, Vt = np.linalg.svd(cov)
    D = np.eye(3)
    if np.linalg.det(U) * np.linalg.det(Vt) < 0:
        D[2, 2] = -1
    R = U @ D @ Vt
    s = float(np.trace(np.diag(S) @ D) / var_s) if with_scale else 1.0
    t = mu_d - s * R @ mu_s
    resid = dst - (s * src @ R.T + t)
    rms = float(np.sqrt(np.mean(np.sum(resid ** 2, axis=1))))
    return s, R, t, rms


def voxel_downsample(P: np.ndarray, voxel: float, C: np.ndarray | None = None,
                     W: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray | None, np.ndarray]:
    """Average points (and colours) per voxel. Returns (points, colours, counts)."""
    if len(P) == 0:
        return P, C, np.zeros(0, int)
    keys = np.floor(P / voxel).astype(np.int64)
    keys -= keys.min(0)
    dims = keys.max(0) + 1
    flat = (keys[:, 0] * dims[1] + keys[:, 1]) * dims[2] + keys[:, 2]
    uniq, inv, counts = np.unique(flat, return_inverse=True, return_counts=True)
    w = np.ones(len(P)) if W is None else W
    wsum = np.bincount(inv, weights=w)
    out = np.stack([np.bincount(inv, weights=P[:, k] * w) / wsum for k in range(3)], 1)
    oc = None
    if C is not None:
        oc = np.stack([np.bincount(inv, weights=C[:, k].astype(float) * w) / wsum for k in range(C.shape[1])], 1)
        oc = np.clip(oc, 0, 255).astype(np.uint8)
    return out, oc, counts


def radius_outlier_mask(P: np.ndarray, radius: float, min_neighbors: int) -> np.ndarray:
    if len(P) == 0:
        return np.zeros(0, bool)
    tree = cKDTree(P)
    counts = tree.query_ball_point(P, radius, return_length=True)
    return np.asarray(counts) >= min_neighbors + 1


def estimate_normals(P: np.ndarray, k: int = 16, chunk: int = 50_000) -> np.ndarray:
    """Unoriented PCA normals (smallest eigenvector of the k-NN covariance)."""
    n = len(P)
    if n < 3:
        return np.zeros((n, 3))
    k = min(k, n)
    tree = cKDTree(P)
    normals = np.empty((n, 3))
    for s in range(0, n, chunk):
        _, idx = tree.query(P[s:s + chunk], k=k)
        nb = P[idx]
        nb = nb - nb.mean(1, keepdims=True)
        cov = np.einsum("nki,nkj->nij", nb, nb) / k
        _, vecs = np.linalg.eigh(cov)
        normals[s:s + chunk] = vecs[:, :, 0]
    return normals


def ransac_plane(P: np.ndarray, thresh: float, iters: int = 400, normal_hint: np.ndarray | None = None,
                 max_angle_deg: float | None = None, rng: np.random.Generator | None = None,
                 sample: int = 200_000) -> tuple[np.ndarray, float, np.ndarray] | None:
    """Plane n·p + d = 0 with the most inliers; optionally constrained to be near ``normal_hint``."""
    if len(P) < 3:
        return None
    rng = rng or np.random.default_rng(0)
    Q = P if len(P) <= sample else P[rng.choice(len(P), sample, replace=False)]
    best_n, best_d, best_count = None, 0.0, -1
    cos_lim = math.cos(math.radians(max_angle_deg)) if max_angle_deg is not None else None
    for _ in range(iters):
        i = rng.choice(len(Q), 3, replace=False)
        a, b, c = Q[i]
        n = np.cross(b - a, c - a)
        norm = np.linalg.norm(n)
        if norm < 1e-9:
            continue
        n /= norm
        if normal_hint is not None:
            if np.dot(n, normal_hint) < 0:
                n = -n
            if cos_lim is not None and np.dot(n, normal_hint) < cos_lim:
                continue
        d = -float(np.dot(n, a))
        count = int((np.abs(Q @ n + d) < thresh).sum())
        if count > best_count:
            best_n, best_d, best_count = n, d, count
    if best_n is None:
        return None
    inl = np.abs(P @ best_n + best_d) < thresh
    # least-squares refit on inliers
    pts = P[inl]
    if len(pts) >= 3:
        c = pts.mean(0)
        _, _, vt = np.linalg.svd(pts - c, full_matrices=False)
        n = vt[2]
        if normal_hint is not None and np.dot(n, normal_hint) < 0:
            n = -n
        elif np.dot(n, best_n) < 0:
            n = -n
        best_n, best_d = n, -float(np.dot(n, c))
        inl = np.abs(P @ best_n + best_d) < thresh
    return best_n, best_d, inl


def write_ply(path: Path, P: np.ndarray, C: np.ndarray | None = None, N: np.ndarray | None = None,
              faces: np.ndarray | None = None) -> None:
    """Binary little-endian PLY (points with optional colours/normals, optional triangle faces)."""
    P = np.asarray(P, np.float32)
    n = len(P)
    props = [("x", "f4"), ("y", "f4"), ("z", "f4")]
    if N is not None:
        props += [("nx", "f4"), ("ny", "f4"), ("nz", "f4")]
    if C is not None:
        props += [("red", "u1"), ("green", "u1"), ("blue", "u1")]
    arr = np.empty(n, dtype=props)
    arr["x"], arr["y"], arr["z"] = P[:, 0], P[:, 1], P[:, 2]
    if N is not None:
        N = np.asarray(N, np.float32)
        arr["nx"], arr["ny"], arr["nz"] = N[:, 0], N[:, 1], N[:, 2]
    if C is not None:
        C = np.asarray(C, np.uint8)
        arr["red"], arr["green"], arr["blue"] = C[:, 0], C[:, 1], C[:, 2]
    names = {"f4": "float", "u1": "uchar"}
    header = ["ply", "format binary_little_endian 1.0", f"element vertex {n}"]
    header += [f"property {names[t]} {name}" for name, t in props]
    if faces is not None:
        header += [f"element face {len(faces)}", "property list uchar int vertex_indices"]
    header.append("end_header")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        f.write(("\n".join(header) + "\n").encode("ascii"))
        f.write(arr.tobytes())
        if faces is not None:
            fa = np.empty(len(faces), dtype=[("n", "u1"), ("v", "<i4", (3,))])
            fa["n"] = 3
            fa["v"] = np.asarray(faces, np.int32)
            f.write(fa.tobytes())


def read_ply_points(path: Path) -> tuple[np.ndarray, np.ndarray | None]:
    """Reads points (+ colours) written by :func:`write_ply`."""
    with open(path, "rb") as f:
        header = []
        while True:
            line = f.readline().decode("ascii").strip()
            header.append(line)
            if line == "end_header":
                break
        n = int(next(h.split()[-1] for h in header if h.startswith("element vertex")))
        props = []
        for h in header:
            if h.startswith("property") and "list" not in h:
                _, t, name = h.split()
                props.append((name, {"float": "<f4", "uchar": "u1"}[t]))
            if h.startswith("element face"):
                break
        arr = np.frombuffer(f.read(n * np.dtype(props).itemsize), dtype=props, count=n)
    P = np.stack([arr["x"], arr["y"], arr["z"]], 1).astype(np.float64)
    C = np.stack([arr["red"], arr["green"], arr["blue"]], 1) if "red" in arr.dtype.names else None
    return P, C


def backproject(depth: np.ndarray, K: np.ndarray, T_wc: np.ndarray, step: int = 1,
                mask: np.ndarray | None = None, dmin: float = 0.15, dmax: float = 15.0) -> tuple[np.ndarray, np.ndarray]:
    """World points from a z-depth map (OpenCV camera). Returns (points, flat pixel indices used)."""
    h, w = depth.shape
    vs, us = np.mgrid[0:h:step, 0:w:step]
    d = depth[vs, us]
    ok = np.isfinite(d) & (d > dmin) & (d < dmax)
    if mask is not None:
        ok &= mask[vs, us]
    us, vs, d = us[ok], vs[ok], d[ok]
    x = (us + 0.5 - K[0, 2]) / K[0, 0] * d
    y = (vs + 0.5 - K[1, 2]) / K[1, 1] * d
    Pc = np.stack([x, y, d], 1)
    return transform(T_wc, Pc), vs * w + us


def project(P: np.ndarray, K: np.ndarray, T_wc: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Pixel coordinates and z-depth of world points in a camera."""
    T_cw = np.linalg.inv(T_wc)
    Pc = transform(T_cw, P)
    z = Pc[:, 2]
    with np.errstate(divide="ignore", invalid="ignore"):
        u = K[0, 0] * Pc[:, 0] / z + K[0, 2]
        v = K[1, 1] * Pc[:, 1] / z + K[1, 2]
    return np.stack([u, v], 1), z


def icp_point_to_plane(src: np.ndarray, dst: np.ndarray, dst_normals: np.ndarray, T0: np.ndarray | None = None,
                       iters: int = 30, max_dist: float = 0.3) -> tuple[np.ndarray, float, float]:
    """Rigid point-to-plane ICP. Returns (T, rms, inlier fraction)."""
    T = np.eye(4) if T0 is None else T0.copy()
    tree = cKDTree(dst)
    rms, frac = float("inf"), 0.0
    for it in range(iters):
        S = transform(T, src)
        dist, idx = tree.query(S, distance_upper_bound=max_dist)
        ok = np.isfinite(dist)
        frac = float(ok.mean()) if len(ok) else 0.0
        if ok.sum() < 30:
            break
        p, q, n = S[ok], dst[idx[ok]], dst_normals[idx[ok]]
        A = np.c_[np.cross(p, n), n]
        b = -np.einsum("ij,ij->i", p - q, n)
        x, *_ = np.linalg.lstsq(A, b, rcond=None)
        rx, ry, rz, tx, ty, tz = x
        R = rotation_from_euler(rx, ry, rz)
        dT = make_T(R, np.array([tx, ty, tz]))
        T = dT @ T
        rms = float(np.sqrt(np.mean(b ** 2)))
        if np.linalg.norm(x) < 1e-6:
            break
        max_dist = max(0.05, max_dist * 0.85) if it > 5 else max_dist
    return T, rms, frac


def rotation_from_euler(rx: float, ry: float, rz: float) -> np.ndarray:
    cx, sx, cy, sy, cz, sz = math.cos(rx), math.sin(rx), math.cos(ry), math.sin(ry), math.cos(rz), math.sin(rz)
    Rx = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]])
    Ry = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]])
    Rz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]])
    return Rz @ Ry @ Rx

