"""CPU structure-from-motion for captures without device poses (plain videos, browser recordings, photo sets).

Everything runs on OpenCV + numpy/scipy (no GPU, no COLMAP binary):

1. SIFT features (≤ 4000 per image, contrast threshold 0.02 with a low-contrast second pass for soft images),
   people masked out, RootSIFT descriptors.
2. Matching: exact nearest neighbours (BLAS) with Lowe's ratio test and a mutual check. Ordered video keyframes
   are matched within a sliding window plus loop candidates found by bag-of-words similarity; unordered photo
   sets are matched exhaustively when small, otherwise against their most similar images.
3. Geometric verification with the essential matrix (USAC MAGSAC, ~1 px at keyframe resolution).
4. Conflict-free feature tracks (union-find; a track never holds two features of one image).
5. Incremental reconstruction: best initial pair (verified inliers × triangulation angle), PnP-RANSAC
   registration of the best-connected image, triangulation (angle ≥ 2°, positive depth, reprojection < 4 px),
   local bundle adjustment after every image and global bundle adjustment as the model grows, outlier
   filtering and re-triangulation.
6. Bundle adjustment: Levenberg–Marquardt on the Schur complement with Huber-weighted residuals; one shared
   focal length per camera group is self-calibrated when the intrinsics were only guessed (no EXIF/hints).
   (scipy's ``least_squares`` with a sparse Jacobian was evaluated first: its LSMR steps need minutes and do
   not reach the noise floor on a 60-camera problem, so the classic Schur solver is used.)
7. Gravity from the cameras' image-down axes and a pre-scale to about metres from the camera-height prior
   (or ``capture_hints.camera_height_m``) so the metric thresholds of the later stages make sense.
8. Densification with two-view SGBM stereo on the recovered poses (:mod:`.stereo`); if that is weak the sparse
   cloud is returned.
"""
from __future__ import annotations

import dataclasses
import logging
import math
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import numpy as np

from ..bundle import PipelineError
from ..frames import Keyframe, default_K
from .base import Reconstruction, View

log = logging.getLogger("sdt.sfm")

# features
MAX_FEATURES = 4000
FEATURE_MAX_SIDE = 1280
CONTRAST = 0.02
LOW_CONTRAST = 0.006          # second pass for soft / low-contrast images
MIN_FEATURES = 1500           # below this the second pass runs
# matching
RATIO = 0.75
GUIDED_RATIO = 0.85           # second pass inside the epipolar band of the verified geometry
GUIDED_BAND_PX = 2.0
GUIDED_BELOW = 250            # pairs with fewer verified inliers get the guided pass
SEQ_WINDOW = 8                # ordered keyframes: match ±8 neighbours
LOOP_CANDIDATES = 3           # ordered keyframes: extra loop-closure candidates per image (bag of words)
EXHAUSTIVE_MAX = 40           # unordered sets up to this size are matched exhaustively
RETRIEVAL_NEIGHBOURS = 20     # larger unordered sets: most similar images per image
MIN_INLIERS = 20
E_THRESHOLD_PX = 1.0
# mapping
INIT_CANDIDATES = 40
PNP_THRESHOLD_PX = 4.0
MIN_PNP_CORRESPONDENCES = 12
MIN_PNP_INLIERS = 10
PNP_MIN_INLIER_RATIO = 0.3
MIN_ROTATION_PAIR = 30        # weakly connected images: rotation from a verified pair with this many inliers
MIN_TRANSLATION_POINTS = 5    # ... and translation from at least this many 2D-3D inliers
MAX_PAIR_ROTATION_ERR_DEG = 5.0   # a new pose must agree with the rotations of its verified pairs
STRONG_PNP_INLIERS = 40           # weaker PnP results need a confirming verified pair
DEPTH_PRIOR_PAIR = 80             # last resort: a pair this strong may set the baseline from depth continuity
MAX_REGISTRATION_TRIES = 3
MIN_TRI_ANGLE_DEG = 2.0
FILTER_MIN_ANGLE_DEG = 1.5
MAX_REPROJ_PX = 4.0
HUBER_PX = 2.0
LOCAL_BA_IMAGES = 6
GLOBAL_BA_GROWTH = 1.4
# pre-scale
CAMERA_HEIGHT_PRIOR_M = 1.35
SCENE_DEPTH_PRIOR_M = 2.3     # typical median distance to room surfaces (fallback when no floor is found)
MAX_DENSE_VIEWS = 60

WORKERS = max(1, min(4, (os.cpu_count() or 2) // 2))


class _Reporter:
    """Maps sub-step progress into the caller's 0–1 range; throttled so it can run inside tight loops (the
    job context checks for cancellation on its own schedule and raises JobCancelled through here)."""

    def __init__(self, cb: Callable[[float, str | None], None] | None) -> None:
        self.cb, self.lo, self.hi, self.last, self.msg = cb, 0.0, 1.0, 0.0, None

    def span(self, lo: float, hi: float, msg: str | None = None) -> None:
        self.lo, self.hi, self.msg = lo, hi, msg
        self(0.0, msg, force=True)

    def __call__(self, p: float, msg: str | None = None, force: bool = False) -> None:
        if self.cb is None:
            return
        now = time.monotonic()
        if not force and now - self.last < 0.25:
            return
        self.last = now
        self.cb(self.lo + (self.hi - self.lo) * min(max(p, 0.0), 1.0), msg or self.msg)


@dataclass
class _Image:
    kf: Keyframe
    xy: np.ndarray        # (N,2) keypoints in keyframe pixels
    desc: np.ndarray      # (N,128) RootSIFT, unit length
    color: np.ndarray     # (N,3) BGR at the keypoints
    group: int = 0
    node0: int = 0        # global id of keypoint 0


@dataclass
class _Group:
    K0: np.ndarray        # intrinsics as given (keyframe pixels)
    refine: bool          # self-calibrate the focal length
    scale: float = 1.0    # focal multiplier

    def K(self) -> np.ndarray:
        K = self.K0.astype(np.float64).copy()
        K[0, 0] *= self.scale
        K[1, 1] *= self.scale
        return K


@dataclass
class _Pair:
    i: int
    j: int
    m: np.ndarray         # (k,2) inlier keypoint indices (in i, in j)
    E: np.ndarray

    @property
    def n(self) -> int:
        return len(self.m)


@dataclass
class _Tracks:
    node_img: np.ndarray   # (N,) image of each keypoint node
    node_track: np.ndarray  # (N,) track id or -1
    node_xy: np.ndarray    # (N,2)
    node_color: np.ndarray  # (N,3)
    ptr: np.ndarray        # (T+1,) offsets into ``nodes``
    nodes: np.ndarray      # node ids sorted by track

    @property
    def count(self) -> int:
        return len(self.ptr) - 1


# --------------------------------------------------------------------------------------------- features

def _k_is_guess(kf: Keyframe) -> bool:
    """True when the keyframe carries the generic 66° default rather than EXIF/AR/hinted intrinsics."""
    w, h = kf.size
    Kd = default_K(w, h)
    return bool(abs(kf.K[0, 0] - Kd[0, 0]) <= 1e-3 * Kd[0, 0] and abs(kf.K[1, 1] - Kd[1, 1]) <= 1e-3 * Kd[1, 1])


def _detect(kf: Keyframe, mask: np.ndarray | None) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    import cv2

    img = kf.image()
    h, w = img.shape[:2]
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    s = min(1.0, FEATURE_MAX_SIDE / max(w, h))
    if s < 1.0:
        gray = cv2.resize(gray, (max(1, round(w * s)), max(1, round(h * s))), interpolation=cv2.INTER_AREA)
    m = None
    if mask is not None and np.any(mask):
        m = np.where(cv2.resize(mask.astype(np.uint8), (gray.shape[1], gray.shape[0]),
                                interpolation=cv2.INTER_NEAREST) > 0, 0, 255).astype(np.uint8)
    kps, desc = cv2.SIFT_create(MAX_FEATURES, contrastThreshold=CONTRAST).detectAndCompute(gray, m)
    if len(kps) < MIN_FEATURES:
        kps2, desc2 = cv2.SIFT_create(MAX_FEATURES, contrastThreshold=LOW_CONTRAST).detectAndCompute(gray, m)
        if len(kps2) > len(kps):
            kps, desc = kps2, desc2
    if desc is None or len(kps) == 0:
        return np.zeros((0, 2)), np.zeros((0, 128), np.float32), np.zeros((0, 3), np.uint8)
    xy = np.array([k.pt for k in kps], np.float64)
    if s < 1.0:
        xy = (xy + 0.5) / s - 0.5
    desc = desc.astype(np.float32)
    desc /= np.abs(desc).sum(1, keepdims=True) + 1e-7   # RootSIFT (Arandjelovic & Zisserman 2012)
    desc = np.sqrt(desc)
    ix = np.clip(np.round(xy[:, 0]).astype(int), 0, w - 1)
    iy = np.clip(np.round(xy[:, 1]).astype(int), 0, h - 1)
    return xy, desc, img[iy, ix].copy()


def _extract_all(keyframes: list[Keyframe], masks: dict[int, np.ndarray], rep: _Reporter) -> list[_Image]:
    out: list[_Image | None] = [None] * len(keyframes)
    with ThreadPoolExecutor(WORKERS) as ex:
        futs = {ex.submit(_detect, kf, masks.get(kf.idx)): k for k, kf in enumerate(keyframes)}
        for done, fut in enumerate(as_completed(futs), 1):
            k = futs[fut]
            xy, desc, col = fut.result()
            out[k] = _Image(kf=keyframes[k], xy=xy, desc=desc, color=col)
            rep(done / len(keyframes), f"features {done}/{len(keyframes)}")
    return [im for im in out if im is not None]


# --------------------------------------------------------------------------------------------- matching

def _match(d1: np.ndarray, d2: np.ndarray, S: np.ndarray | None = None, ratio: float = RATIO) -> np.ndarray:
    """Mutual nearest neighbours passing Lowe's ratio test (exact, one BLAS product). ``S`` may hold a
    precomputed similarity matrix; it is modified in place."""
    if len(d1) < 2 or len(d2) < 2:
        return np.zeros((0, 2), np.int32)
    S = d1 @ d2.T if S is None else S
    r = np.arange(len(d1))
    best = S.argmax(1)
    s1 = S[r, best].copy()
    col = S.max(0)                       # mutual check: the match must also be the best for its partner
    S[r, best] = -2.0
    s2 = S.max(1)
    # unit vectors: squared distance = 2 - 2 cos
    ok = np.sqrt(np.maximum(2 - 2 * s1, 0)) < ratio * np.sqrt(np.maximum(2 - 2 * s2, 0))
    ok &= (s1 >= col[best]) & (s1 > -1.0)
    return np.stack([r[ok], best[ok]], 1).astype(np.int32)


def _normalize(xy: np.ndarray, K: np.ndarray) -> np.ndarray:
    return np.stack([(xy[:, 0] - K[0, 2]) / K[0, 0], (xy[:, 1] - K[1, 2]) / K[1, 1]], 1)


def _essential(im1: _Image, im2: _Image, K1: np.ndarray, K2: np.ndarray,
               m: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    import cv2

    if len(m) < MIN_INLIERS:
        return None
    x1 = _normalize(im1.xy[m[:, 0]], K1)
    x2 = _normalize(im2.xy[m[:, 1]], K2)
    f = 0.25 * (K1[0, 0] + K1[1, 1] + K2[0, 0] + K2[1, 1])
    try:
        E, inl = cv2.findEssentialMat(x1, x2, np.eye(3), method=cv2.USAC_MAGSAC, prob=0.9999,
                                      threshold=E_THRESHOLD_PX / f, maxIters=2000)
    except cv2.error:
        return None
    if E is None or inl is None or E.shape != (3, 3):
        return None
    keep = inl.ravel().astype(bool)
    if keep.sum() < MIN_INLIERS:
        return None
    return m[keep], E


def _match_verify(im1: _Image, im2: _Image, K1: np.ndarray, K2: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    """Ratio/mutual matching, essential-matrix verification, then guided matching: features are re-matched
    among the candidates within GUIDED_BAND_PX of their epipolar line (a looser ratio test is safe there),
    which recovers the matches a global ratio test loses to repetitive structure and blur."""
    if len(im1.desc) < 2 or len(im2.desc) < 2:
        return None
    S = im1.desc @ im2.desc.T
    res = _essential(im1, im2, K1, K2, _match(im1.desc, im2.desc, S.copy()))
    if res is None:
        return None
    m, E = res
    if len(m) >= GUIDED_BELOW:
        return m, E
    F = np.linalg.inv(K2).T @ E @ np.linalg.inv(K1)
    h1 = np.c_[im1.xy, np.ones(len(im1.xy))]
    h2 = np.c_[im2.xy, np.ones(len(im2.xy))].astype(np.float32)
    L = h1 @ F.T                                         # epipolar lines in image 2
    L = (L / np.maximum(np.hypot(L[:, 0], L[:, 1]), 1e-12)[:, None]).astype(np.float32)
    S[np.abs(L @ h2.T) >= GUIDED_BAND_PX] = -2.0
    g = _match(im1.desc, im2.desc, S, GUIDED_RATIO)
    if len(g) <= len(m):
        return m, E
    res2 = _essential(im1, im2, K1, K2, g)
    return res2 if res2 is not None and len(res2[0]) > len(m) else (m, E)


def _vocabulary(images: list[_Image], rng: np.random.Generator, words: int = 192, iters: int = 8) -> np.ndarray:
    sample = []
    for im in images:
        if len(im.desc):
            take = rng.choice(len(im.desc), min(len(im.desc), max(20, 24000 // max(len(images), 1))), replace=False)
            sample.append(im.desc[take])
    D = np.concatenate(sample)
    k = int(min(words, max(8, len(D) // 20)))
    C = D[rng.choice(len(D), k, replace=False)].copy()
    for _ in range(iters):  # spherical k-means on unit descriptors
        a = (D @ C.T).argmax(1)
        for c in range(k):
            sel = a == c
            if sel.any():
                v = D[sel].sum(0)
                C[c] = v / (np.linalg.norm(v) + 1e-12)
    return C


def _similarity(images: list[_Image]) -> np.ndarray:
    """Bag-of-words tf-idf cosine similarity between images (vocabulary learnt from this capture)."""
    n = len(images)
    C = _vocabulary(images, np.random.default_rng(0))
    H = np.zeros((n, len(C)))
    for i, im in enumerate(images):
        if len(im.desc):
            H[i] = np.bincount((im.desc @ C.T).argmax(1), minlength=len(C))
    df = (H > 0).sum(0)
    idf = np.log((n + 1) / (df + 1))
    V = (H / np.maximum(H.sum(1, keepdims=True), 1)) * idf
    V /= np.maximum(np.linalg.norm(V, axis=1, keepdims=True), 1e-12)
    S = V @ V.T
    np.fill_diagonal(S, -1)
    return S


def _candidate_pairs(images: list[_Image], ordered: bool) -> list[tuple[int, int]]:
    n = len(images)
    pairs: set[tuple[int, int]] = set()
    if ordered:
        for i in range(n):
            for j in range(i + 1, min(n, i + SEQ_WINDOW + 1)):
                pairs.add((i, j))
        if n > SEQ_WINDOW + 2:
            S = _similarity(images)
            for i in range(n):
                far = np.abs(np.arange(n) - i) > SEQ_WINDOW
                cand = np.nonzero(far)[0]
                if len(cand) == 0:
                    continue
                top = cand[np.argsort(-S[i, cand])[:LOOP_CANDIDATES]]
                for j in top:
                    pairs.add((min(i, int(j)), max(i, int(j))))
    elif n <= EXHAUSTIVE_MAX:
        pairs = {(i, j) for i in range(n) for j in range(i + 1, n)}
    else:
        S = _similarity(images)
        for i in range(n):
            for j in np.argsort(-S[i])[:RETRIEVAL_NEIGHBOURS]:
                if int(j) != i:
                    pairs.add((min(i, int(j)), max(i, int(j))))
    return sorted(pairs)


def _match_pairs(images: list[_Image], groups: list[_Group], cand: list[tuple[int, int]],
                 rep: _Reporter, ordered: bool = False) -> list[_Pair]:
    """Match + verify candidate pairs in parallel. For ordered keyframes the sequential window is explored
    outwards: (i, i+d) is only tried when (i, i+d-1) verified, so fast motion does not waste time on
    neighbours that cannot overlap."""
    def work(ij: tuple[int, int]) -> _Pair | None:
        i, j = ij
        a, b = images[i], images[j]
        res = _match_verify(a, b, groups[a.group].K(), groups[b.group].K())
        return None if res is None else _Pair(i, j, res[0], res[1])

    out: list[_Pair] = []
    if ordered:
        seq = {d: [ij for ij in cand if ij[1] - ij[0] == d] for d in range(1, SEQ_WINDOW + 1)}
        rounds = [seq[1] + seq.get(2, []) + [ij for ij in cand if ij[1] - ij[0] > SEQ_WINDOW]]
        rounds += [None] * max(0, SEQ_WINDOW - 2)
    else:
        rounds = [cand]
    ok_pairs: set[tuple[int, int]] = set()
    budget = max(len(cand), 1)
    done = 0
    with ThreadPoolExecutor(WORKERS) as ex:
        for r, todo in enumerate(rounds):
            if todo is None:  # window distance d = r + 2: only where the previous distance verified
                d = r + 2
                todo = [ij for ij in seq[d] if (ij[0], ij[1] - 1) in ok_pairs]
                budget -= len(seq[d]) - len(todo)
            futs = [ex.submit(work, ij) for ij in todo]
            for fut in as_completed(futs):
                done += 1
                p = fut.result()
                if p is not None:
                    out.append(p)
                    ok_pairs.add((p.i, p.j))
                rep(done / max(budget, 1), f"matching {done} pairs")
    out.sort(key=lambda p: (p.i, p.j))
    return out


# --------------------------------------------------------------------------------------------- tracks

def _build_tracks(images: list[_Image], pairs: list[_Pair]) -> _Tracks:
    sizes = [len(im.xy) for im in images]
    off = np.concatenate([[0], np.cumsum(sizes)]).astype(np.int64)
    for k, im in enumerate(images):
        im.node0 = int(off[k])
    n = int(off[-1])
    node_img = np.repeat(np.arange(len(images)), sizes).astype(np.int32)
    parent = list(range(n))
    members: dict[int, set[int]] = {}
    img_of = node_img.tolist()

    def find(x: int) -> int:
        root = x
        while parent[root] != root:
            root = parent[root]
        while parent[x] != root:
            parent[x], x = root, parent[x]
        return root

    # strongest pairs first, so a conflict (two features of one image in a track) drops the weaker link
    for p in sorted(pairs, key=lambda p: -p.n):
        oa, ob = int(off[p.i]), int(off[p.j])
        for a, b in p.m.tolist():
            ra, rb = find(oa + a), find(ob + b)
            if ra == rb:
                continue
            sa = members.get(ra) or {img_of[ra]}
            sb = members.get(rb) or {img_of[rb]}
            if not sa.isdisjoint(sb):
                continue
            if len(sa) < len(sb):
                ra, rb, sa, sb = rb, ra, sb, sa
            parent[rb] = ra
            sa |= sb
            members[ra] = sa
            members.pop(rb, None)
    root = np.array(parent, np.int64)
    while True:  # pointer jumping to the roots
        nxt = root[root]
        if np.array_equal(nxt, root):
            break
        root = nxt
    uniq, inv, cnt = np.unique(root, return_inverse=True, return_counts=True)
    keep = cnt >= 2
    tid = -np.ones(len(uniq), np.int64)
    tid[keep] = np.arange(int(keep.sum()))
    node_track = tid[inv]
    order = np.argsort(node_track, kind="stable")
    order = order[node_track[order] >= 0]
    T = int(keep.sum())
    ptr = np.concatenate([[0], np.cumsum(np.bincount(node_track[order], minlength=T))]).astype(np.int64)
    xy = np.concatenate([im.xy for im in images]) if n else np.zeros((0, 2))
    col = np.concatenate([im.color for im in images]) if n else np.zeros((0, 3), np.uint8)
    return _Tracks(node_img=node_img, node_track=node_track, node_xy=xy, node_color=col, ptr=ptr, nodes=order)


def _expand(ptr: np.ndarray, items: np.ndarray, which: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """All entries of the CSR groups ``which``: returns (group position, entry)."""
    cnt = ptr[which + 1] - ptr[which]
    pos = np.repeat(np.arange(len(which)), cnt)
    first = np.cumsum(cnt) - cnt
    idx = np.repeat(ptr[which], cnt) + (np.arange(int(cnt.sum())) - np.repeat(first, cnt))
    return pos, items[idx]


def _pairs_within(group: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Index pairs (a, b), a < b, of entries sharing a group id; ``group`` must be sorted."""
    n = len(group)
    if n < 2:
        return np.zeros(0, np.int64), np.zeros(0, np.int64)
    _, start, cnt = np.unique(group, return_index=True, return_counts=True)
    end = np.repeat(start + cnt, cnt)
    pos = np.arange(n)
    after = end - pos - 1
    a = np.repeat(pos, after)
    first = np.cumsum(after) - after
    b = np.arange(int(after.sum())) - np.repeat(first, after) + np.repeat(pos + 1, after)
    return a, b


# --------------------------------------------------------------------------------------------- geometry

def _skew(v: np.ndarray) -> np.ndarray:
    z = np.zeros(len(v))
    return np.stack([np.stack([z, -v[:, 2], v[:, 1]], 1), np.stack([v[:, 2], z, -v[:, 0]], 1),
                     np.stack([-v[:, 1], v[:, 0], z], 1)], 1)


def _so3_exp(w: np.ndarray) -> np.ndarray:
    import cv2

    return cv2.Rodrigues(np.asarray(w, np.float64).reshape(3, 1))[0]


def _midpoint(c1: np.ndarray, d1: np.ndarray, c2: np.ndarray, d2: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Closest-approach triangulation of unit rays. Returns (points, ray parameter 1, ray parameter 2)."""
    w0 = c1 - c2
    b = np.einsum("ij,ij->i", d1, d2)
    d = np.einsum("ij,ij->i", d1, w0)
    e = np.einsum("ij,ij->i", d2, w0)
    den = np.maximum(1 - b * b, 1e-12)
    s = (b * e - d) / den
    u = (e - b * d) / den
    return 0.5 * (c1 + s[:, None] * d1 + c2 + u[:, None] * d2), s, u


# --------------------------------------------------------------------------------------------- bundle adjustment

def _so3_exp_batch(w: np.ndarray) -> np.ndarray:
    th = np.linalg.norm(w, axis=1)
    k = w / np.maximum(th, 1e-12)[:, None]
    K = np.zeros((len(w), 3, 3))
    K[:, 0, 1], K[:, 0, 2], K[:, 1, 0] = -k[:, 2], k[:, 1], k[:, 2]
    K[:, 1, 2], K[:, 2, 0], K[:, 2, 1] = -k[:, 0], -k[:, 1], k[:, 0]
    s, c = np.sin(th)[:, None, None], (1 - np.cos(th))[:, None, None]
    return np.eye(3)[None] + s * K + c * (K @ K)



def _bundle_adjust(R: np.ndarray, t: np.ndarray, X: np.ndarray, oc: np.ndarray, op: np.ndarray, uv: np.ndarray,
                  f0: np.ndarray, c0: np.ndarray, cg: np.ndarray, scale: np.ndarray, refine_g: np.ndarray,
                  fixed: np.ndarray, *, max_iter: int = 20, huber: float = HUBER_PX, tol: float = 1e-5,
                  heartbeat: Callable[[], None] | None = None) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, int]:
    """Sparse bundle adjustment (Levenberg–Marquardt, Schur complement on the cameras, Huber IRLS).

    R (C,3,3)/t (C,3): world→camera; X (P,3); observation i is point op[i] seen by camera oc[i] at pixel uv[i];
    f0/c0 (C,2): base focal and principal point; cg (C,): intrinsics group; scale (G,): focal multipliers, the
    groups with ``refine_g`` are optimised; ``fixed`` cameras stay constant. Returns (R, t, X, scale, iterations).
    """
    import scipy.linalg as sla
    from scipy.sparse import csr_matrix

    R, t, X, scale = R.copy(), t.copy(), X.copy(), np.asarray(scale, float).copy()
    C, P, n = len(R), len(X), len(oc)
    refine_g = np.asarray(refine_g, bool)
    free = ~np.asarray(fixed, bool)
    n_free = int(free.sum())
    gcol = -np.ones(len(scale), np.int64)
    gcol[refine_g] = 6 * n_free + np.arange(int(refine_g.sum()))
    D = 6 * n_free + int(refine_g.sum())
    if D == 0 or n == 0:
        return R, t, X, scale, 0
    cmap = np.full((C, 7), D, np.int64)
    cmap[free, :6] = (6 * np.arange(n_free))[:, None] + np.arange(6)
    has_g = gcol[cg] >= 0
    cmap[has_g, 6] = gcol[cg[has_g]]
    N = D + 1
    ones = np.ones(n)
    Mc = csr_matrix((ones, (oc, np.arange(n))), shape=(C, n))          # observation -> camera aggregator
    Mp = csr_matrix((ones, (op, np.arange(n))), shape=(P, n))          # observation -> point aggregator
    order = np.argsort(op, kind="stable")
    pa, pb = _pairs_within(op[order])
    pa, pb = order[pa], order[pb]
    keys = oc[pa].astype(np.int64) * C + oc[pb]
    ukeys, kinv = np.unique(keys, return_inverse=True)
    Mk = csr_matrix((np.ones(len(pa)), (kinv, np.arange(len(pa)))), shape=(len(ukeys), len(pa)))
    ka, kb = ukeys // C, ukeys % C
    idx_cam = (cmap[:, :, None] * N + cmap[:, None, :]).reshape(C, 49)
    idx_ab = (cmap[ka][:, :, None] * N + cmap[kb][:, None, :]).reshape(-1, 49)
    idx_ba = (cmap[kb][:, :, None] * N + cmap[ka][:, None, :]).reshape(-1, 49)
    fx0, fy0, cx, cy = f0[oc, 0], f0[oc, 1], c0[oc, 0], c0[oc, 1]
    cgo = cg[oc]

    def project(R, t, X, scale):
        Ro = R[oc]
        RX = np.einsum("nij,nj->ni", Ro, X[op])
        Xc = RX + t[oc]
        sg = scale[cgo]
        z = Xc[:, 2]
        with np.errstate(divide="ignore", invalid="ignore"):
            pr = np.stack([sg * fx0 * Xc[:, 0] / z + cx, sg * fy0 * Xc[:, 1] / z + cy], 1)
        return pr, RX, Xc

    def robust_cost(res):
        e = np.sqrt(res[:, 0] ** 2 + res[:, 1] ** 2)
        return float(np.where(e <= huber, e * e, 2 * huber * e - huber * huber).sum())

    pred, RX, Xc = project(R, t, X, scale)
    res = pred - uv
    cost = robust_cost(res) if np.all(Xc[:, 2] > 1e-9) else np.inf
    lam = 1e-4
    it = 0
    for it in range(1, max_iter + 1):
        if heartbeat:
            heartbeat()
        e = np.sqrt(res[:, 0] ** 2 + res[:, 1] ** 2)
        sw = np.sqrt(np.where(e <= huber, 1.0, huber / np.maximum(e, 1e-12)))
        iz = 1.0 / Xc[:, 2]
        sg = scale[cgo]
        a00 = sg * fx0 * iz * sw
        a11 = sg * fy0 * iz * sw
        a02 = -a00 * Xc[:, 0] * iz
        a12 = -a11 * Xc[:, 1] * iz
        rx, ry, rz = RX[:, 0], RX[:, 1], RX[:, 2]
        Jc = np.empty((n, 2, 7))
        Jc[:, 0, 0], Jc[:, 0, 1], Jc[:, 0, 2] = a02 * ry, a00 * rz - a02 * rx, -a00 * ry
        Jc[:, 1, 0], Jc[:, 1, 1], Jc[:, 1, 2] = -a11 * rz + a12 * ry, -a12 * rx, a11 * rx
        Jc[:, 0, 3], Jc[:, 0, 4], Jc[:, 0, 5] = a00, 0.0, a02
        Jc[:, 1, 3], Jc[:, 1, 4], Jc[:, 1, 5] = 0.0, a11, a12
        Jc[:, 0, 6] = fx0 * Xc[:, 0] * iz * sw
        Jc[:, 1, 6] = fy0 * Xc[:, 1] * iz * sw
        Ro = R[oc]
        Jp = np.empty((n, 2, 3))
        Jp[:, 0, :] = a00[:, None] * Ro[:, 0, :] + a02[:, None] * Ro[:, 2, :]
        Jp[:, 1, :] = a11[:, None] * Ro[:, 1, :] + a12[:, None] * Ro[:, 2, :]
        r = res * sw[:, None]
        JcT = Jc.transpose(0, 2, 1)
        Uo = (JcT @ Jc).reshape(n, 49)
        W = JcT @ Jp                                               # (n,7,3)
        Vo = (Jp.transpose(0, 2, 1) @ Jp).reshape(n, 9)
        gco = Jc[:, 0, :] * r[:, :1] + Jc[:, 1, :] * r[:, 1:]       # (n,7)
        gpo = Jp[:, 0, :] * r[:, :1] + Jp[:, 1, :] * r[:, 1:]       # (n,3)
        U = np.bincount(idx_cam.ravel(), np.asarray(Mc @ Uo).ravel(), minlength=N * N).reshape(N, N)
        g = np.bincount(cmap.ravel(), np.asarray(Mc @ gco).ravel(), minlength=N)
        V = np.asarray(Mp @ Vo).reshape(P, 3, 3)
        gp = np.asarray(Mp @ gpo)
        dU = np.diag(U)[:D].copy()
        dV = V[:, [0, 1, 2], [0, 1, 2]].copy()
        improved, rel = False, 0.0
        while True:
            Vd = V.copy()
            Vd[:, [0, 1, 2], [0, 1, 2]] += lam * dV + 1e-9
            Vi = np.linalg.inv(Vd)
            Z = W @ Vi[op]                                               # (n,7,3) = W Vinv
            Zd = (Z @ W.transpose(0, 2, 1)).reshape(n, 49)
            S = U - np.bincount(idx_cam.ravel(), np.asarray(Mc @ Zd).ravel(), minlength=N * N).reshape(N, N)
            if len(pa):
                B = (Z[pa] @ W[pb].transpose(0, 2, 1)).reshape(-1, 49)
                Bk = np.asarray(Mk @ B)
                S -= np.bincount(idx_ab.ravel(), Bk.ravel(), minlength=N * N).reshape(N, N)
                S -= np.bincount(idx_ba.ravel(), Bk.reshape(-1, 7, 7).transpose(0, 2, 1).ravel(),
                                 minlength=N * N).reshape(N, N)
            zg = (Z * gp[op][:, None, :]).sum(2)                         # (n,7)
            rhs = -g + np.bincount(cmap.ravel(), np.asarray(Mc @ zg).ravel(), minlength=N)
            Sr = S[:D, :D]
            Sr[np.diag_indices(D)] += lam * dU + 1e-9
            try:
                dx = sla.cho_solve(sla.cho_factor(Sr, check_finite=False), rhs[:D], check_finite=False)
            except (np.linalg.LinAlgError, ValueError):
                dx = np.linalg.lstsq(Sr, rhs[:D], rcond=None)[0]
            dfull = np.r_[dx, 0.0]
            dco = dfull[cmap[oc]]                                        # (n,7)
            back = (W * dco[:, :, None]).sum(1)                          # (n,3) = W^T dc
            dp = -np.einsum("pij,pj->pi", Vi, gp + np.asarray(Mp @ back))
            R2, t2, s2 = R.copy(), t.copy(), scale.copy()
            fi = np.nonzero(free)[0]
            d6 = dx[:6 * n_free].reshape(n_free, 6)
            R2[fi] = _so3_exp_batch(d6[:, :3]) @ R[fi]
            t2[fi] = t[fi] + d6[:, 3:]
            if refine_g.any():
                s2[refine_g] = scale[refine_g] + dx[gcol[refine_g]]
            X2 = X + dp
            pred2, RX2, Xc2 = project(R2, t2, X2, s2)
            res2 = pred2 - uv
            cost2 = robust_cost(res2) if np.all(Xc2[:, 2] > 1e-9) and np.all(s2 > 0.2) else np.inf
            if cost2 < cost:
                rel = (cost - cost2) / max(cost, 1e-12)
                R, t, X, scale, res, RX, Xc, cost = R2, t2, X2, s2, res2, RX2, Xc2, cost2
                lam = max(lam / 4, 1e-8)
                improved = True
                break
            lam *= 6
            if lam > 1e4:
                break
        if not improved or rel < tol:
            break
    return R, t, X, scale, it


# --------------------------------------------------------------------------------------------- incremental mapper

class _Mapper:
    def __init__(self, images: list[_Image], groups: list[_Group], tr: _Tracks, pairs: list[_Pair],
                 rep: _Reporter, ordered: bool = True) -> None:
        tr = dataclasses.replace(tr, node_track=tr.node_track.copy())
        self.images, self.groups, self.tr, self.pairs, self.rep, self.ordered = images, groups, tr, pairs, rep, ordered
        nI, T = len(images), tr.count
        self.X = np.zeros((T, 3))
        self.has_X = np.zeros(T, bool)
        self.outlier = np.zeros(len(tr.node_img), bool)
        self.reg = np.zeros(nI, bool)
        self.R = np.tile(np.eye(3), (nI, 1, 1))
        self.t = np.zeros((nI, 3))
        self.order: list[int] = []
        self.tries = np.zeros(nI, int)
        self.tried_at = np.full(nI, -10)
        self.extended = 0
        self.depth_prior: list[int] = []
        self.pnp_inliers: dict[int, int] = {}
        self.last_global = 0
        self.ba_time = 0.0
        self.pairs_of: list[list[_Pair]] = [[] for _ in images]
        for p in pairs:
            self.pairs_of[p.i].append(p)
            self.pairs_of[p.j].append(p)
        self._rel: dict[tuple[int, int], tuple[np.ndarray, np.ndarray] | None] = {}

    # --- helpers
    def Ks(self) -> np.ndarray:
        return np.array([self.groups[im.group].K() for im in self.images])

    def centers(self, imgs: np.ndarray) -> np.ndarray:
        return -np.einsum("nji,nj->ni", self.R[imgs], self.t[imgs])

    def rays(self, nodes: np.ndarray, Ks: np.ndarray) -> np.ndarray:
        im = self.tr.node_img[nodes]
        K = Ks[im]
        xy = self.tr.node_xy[nodes]
        d = np.stack([(xy[:, 0] - K[:, 0, 2]) / K[:, 0, 0], (xy[:, 1] - K[:, 1, 2]) / K[:, 1, 1], np.ones(len(xy))], 1)
        d = np.einsum("nji,nj->ni", self.R[im], d)   # camera → world: R^T d
        return d / np.linalg.norm(d, axis=1, keepdims=True)

    def reproj(self, nodes: np.ndarray, P: np.ndarray, Ks: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        im = self.tr.node_img[nodes]
        Xc = np.einsum("nij,nj->ni", self.R[im], P) + self.t[im]
        K = Ks[im]
        z = Xc[:, 2]
        with np.errstate(divide="ignore", invalid="ignore"):
            u = K[:, 0, 0] * Xc[:, 0] / z + K[:, 0, 2]
            v = K[:, 1, 1] * Xc[:, 1] / z + K[:, 1, 2]
        err = np.hypot(u - self.tr.node_xy[nodes, 0], v - self.tr.node_xy[nodes, 1])
        return np.where(z > 1e-9, err, np.inf), z

    def image_nodes(self, i: int) -> np.ndarray:
        im = self.images[i]
        return np.arange(im.node0, im.node0 + len(im.xy))

    # --- triangulation
    def triangulate(self, tracks: np.ndarray, anchor: np.ndarray | None = None) -> int:
        """Create points for ``tracks`` from their best-angled consistent pair of registered observations.
        With ``anchor`` (one node per track) the pair must include that node. Returns points created."""
        tracks = np.asarray(tracks, np.int64)
        if len(tracks) == 0:
            return 0
        tr, Ks = self.tr, self.Ks()
        pos, nodes = _expand(tr.ptr, tr.nodes, tracks)
        keep = self.reg[tr.node_img[nodes]]
        pos, nodes = pos[keep], nodes[keep]
        if len(nodes) < 2:
            return 0
        if anchor is not None:
            a_nodes = anchor[pos]
            sel = nodes != a_nodes
            ia, ib, grp = a_nodes[sel], nodes[sel], pos[sel]
        else:
            a, b = _pairs_within(pos)
            ia, ib, grp = nodes[a], nodes[b], pos[a]
        if len(ia) == 0:
            return 0
        da, db = self.rays(ia, Ks), self.rays(ib, Ks)
        ca, cb = self.centers(tr.node_img[ia]), self.centers(tr.node_img[ib])
        Pm, sa, sb = _midpoint(ca, da, cb, db)
        ang = np.degrees(np.arccos(np.clip(np.einsum("ij,ij->i", da, db), -1, 1)))
        ea, za = self.reproj(ia, Pm, Ks)
        eb, zb = self.reproj(ib, Pm, Ks)
        ok = (ang >= MIN_TRI_ANGLE_DEG) & (za > 0) & (zb > 0) & (ea < MAX_REPROJ_PX) & (eb < MAX_REPROJ_PX)
        if not ok.any():
            return 0
        grp, ia, Pm, ang = grp[ok], ia[ok], Pm[ok], ang[ok]
        o = np.lexsort((-ang, grp))
        first = np.r_[True, grp[o][1:] != grp[o][:-1]]
        sel = o[first]
        new_tracks = tracks[grp[sel]]
        self.X[new_tracks] = Pm[sel]
        self.has_X[new_tracks] = True
        self.refresh(new_tracks)
        return len(new_tracks)

    def refresh(self, tracks: np.ndarray) -> None:
        """Recompute the inlier flags of every registered observation of ``tracks``; drop points that keep
        fewer than two inlier observations."""
        if len(tracks) == 0:
            return
        tr, Ks = self.tr, self.Ks()
        pos, nodes = _expand(tr.ptr, tr.nodes, tracks)
        keep = self.reg[tr.node_img[nodes]]
        pos, nodes = pos[keep], nodes[keep]
        err, z = self.reproj(nodes, self.X[tracks[pos]], Ks)
        bad = (err > MAX_REPROJ_PX) | (z <= 0)
        self.outlier[nodes] = bad
        good = np.bincount(pos[~bad], minlength=len(tracks))
        dead = tracks[good < 2]
        if len(dead):
            self.has_X[dead] = False

    def filter_angles(self) -> int:
        """Remove points whose inlier observations never see them under FILTER_MIN_ANGLE_DEG (unstable depth)."""
        tracks = np.nonzero(self.has_X)[0]
        if len(tracks) == 0:
            return 0
        tr = self.tr
        pos, nodes = _expand(tr.ptr, tr.nodes, tracks)
        keep = self.reg[tr.node_img[nodes]] & ~self.outlier[nodes]
        pos, nodes = pos[keep], nodes[keep]
        c = self.centers(tr.node_img[nodes])
        v = c - self.X[tracks[pos]]
        v /= np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-12)
        a, b = _pairs_within(pos)
        cosmin = np.ones(len(tracks))
        if len(a):
            np.minimum.at(cosmin, pos[a], np.einsum("ij,ij->i", v[a], v[b]))
        bad = cosmin > math.cos(math.radians(FILTER_MIN_ANGLE_DEG))
        self.has_X[tracks[bad]] = False
        return int(bad.sum())

    # --- registration
    def correspondences(self, i: int) -> tuple[np.ndarray, np.ndarray]:
        nodes = self.image_nodes(i)
        trk = self.tr.node_track[nodes]
        sel = trk >= 0
        sel[sel] = self.has_X[trk[sel]]
        return nodes[sel], trk[sel]

    def rel_pose(self, p: _Pair) -> tuple[np.ndarray, np.ndarray] | None:
        """(R, t) of a verified pair with x_j ~ R x_i + t, |t| = 1 (cached)."""
        import cv2

        key = (p.i, p.j)
        if key not in self._rel:
            a, b = self.images[p.i], self.images[p.j]
            x1 = _normalize(a.xy[p.m[:, 0]], self.groups[a.group].K())
            x2 = _normalize(b.xy[p.m[:, 1]], self.groups[b.group].K())
            try:
                n, R, t, _ = cv2.recoverPose(p.E, x1, x2, np.eye(3))
                self._rel[key] = (R, t.ravel() / max(np.linalg.norm(t), 1e-12)) if n >= 0.5 * p.n else None
            except cv2.error:
                self._rel[key] = None
        return self._rel[key]

    def strong_pair(self, i: int) -> _Pair | None:
        best = None
        for p in self.pairs_of[i]:
            other = p.j if p.i == i else p.i
            if self.reg[other] and p.n >= MIN_ROTATION_PAIR and (best is None or p.n > best.n):
                best = p
        return best

    def neighbours(self, i: int) -> list[int]:
        """Registered images that overlap image i: verified pairs, plus sequence neighbours for videos."""
        nb = {p.j if p.i == i else p.i for p in self.pairs_of[i]}
        if self.ordered:
            nb |= set(range(max(0, i - SEQ_WINDOW), min(len(self.images), i + SEQ_WINDOW + 1)))
        nb.discard(i)
        return sorted(k for k in nb if self.reg[k])

    def map_matches(self, i: int) -> tuple[np.ndarray, np.ndarray]:
        """2D-3D matches of image i's features against the points its registered neighbours see (one
        descriptor per point, from the neighbour closest in the sequence / with the strongest pair)."""
        nb = self.neighbours(i)
        if not nb:
            return np.zeros(0, np.int64), np.zeros(0, np.int64)
        strength = {k: 0 for k in nb}
        for p in self.pairs_of[i]:
            o = p.j if p.i == i else p.i
            if o in strength:
                strength[o] = p.n
        nb.sort(key=lambda k: (-strength[k], abs(k - i)))
        tr = self.tr
        seen: set[int] = set()
        cand_nodes, cand_tracks = [], []
        for k in nb:
            nodes = self.image_nodes(k)
            trk = tr.node_track[nodes]
            ok = (trk >= 0) & ~self.outlier[nodes]
            ok[ok] = self.has_X[trk[ok]]
            for n_, t_ in zip(nodes[ok].tolist(), trk[ok].tolist()):
                if t_ not in seen:
                    seen.add(t_)
                    cand_nodes.append(n_)
                    cand_tracks.append(t_)
        if len(cand_nodes) < MIN_TRANSLATION_POINTS:
            return np.zeros(0, np.int64), np.zeros(0, np.int64)
        cand_nodes = np.array(cand_nodes)
        img = tr.node_img[cand_nodes]
        D = np.concatenate([self.images[k].desc[cand_nodes[img == k] - self.images[k].node0] for k in np.unique(img)])
        order = np.concatenate([np.nonzero(img == k)[0] for k in np.unique(img)])
        cand_tracks = np.array(cand_tracks)[order]
        m = _match(self.images[i].desc, D)
        if len(m) == 0:
            return np.zeros(0, np.int64), np.zeros(0, np.int64)
        return self.images[i].node0 + m[:, 0].astype(np.int64), cand_tracks[m[:, 1]]

    def _rebuild(self) -> None:
        nt = self.tr.node_track
        order = np.argsort(nt, kind="stable")
        order = order[nt[order] >= 0]
        self.tr.nodes = order
        self.tr.ptr = np.concatenate([[0], np.cumsum(np.bincount(nt[order], minlength=self.tr.count))]).astype(np.int64)

    def pair_consistent(self, i: int, R: np.ndarray, confirm: bool = False) -> bool:
        """The rotation of a newly registered image must agree with the relative rotations of its (up to three)
        strongest verified pairs with registered images. A wrong PnP solution (repetitive structure, few
        inliers) almost never does, so this keeps false registrations out of the model."""
        pairs = sorted((q for q in self.pairs_of[i] if self.reg[q.j if q.i == i else q.i]), key=lambda q: -q.n)[:3]
        votes = 0.0
        for k, q in enumerate(pairs):
            rel = self.rel_pose(q)
            if rel is None:
                continue
            Rr = rel[0]
            other = q.j if q.i == i else q.i
            R_exp = Rr.T @ self.R[other] if q.i == i else Rr @ self.R[other]
            c = (np.trace(R_exp.T @ R) - 1) / 2
            ang = math.degrees(math.acos(max(-1.0, min(1.0, c))))
            w = 1.5 if k == 0 else 1.0  # the strongest pair breaks ties
            votes += w if ang <= MAX_PAIR_ROTATION_ERR_DEG else -w
        return votes > 0 if confirm else votes >= 0

    def register(self, i: int) -> bool:
        """PnP-RANSAC on the image's 2D-3D correspondences. Weakly connected images (few correspondences:
        short tracks in fast or blurry footage) fall back to the rotation of their strongest verified pair with
        a registered image plus a translation from as few as five correspondences."""
        import cv2

        nodes, trk = self.correspondences(i)
        mn, mt = self.map_matches(i)
        if len(mn):
            new = ~np.isin(mn, nodes) & ~np.isin(mt, trk)
            nodes, trk = np.r_[nodes, mn[new]], np.r_[trk, mt[new]]
        if len(nodes) < MIN_TRANSLATION_POINTS and (self.strong_pair(i) is None or self.strong_pair(i).n < DEPTH_PRIOR_PAIR):
            return False
        obj = np.ascontiguousarray(self.X[trk])
        pts = np.ascontiguousarray(self.tr.node_xy[nodes])
        K = self.groups[self.images[i].group].K()
        pose = None
        if len(nodes) >= MIN_PNP_CORRESPONDENCES:
            try:
                ok, rvec, tvec, inl = cv2.solvePnPRansac(obj, pts, K, None, iterationsCount=1000,
                                                         reprojectionError=PNP_THRESHOLD_PX, confidence=0.9999,
                                                         flags=cv2.SOLVEPNP_AP3P)
            except cv2.error:
                ok, inl = False, None
            if ok and inl is not None:
                inl = inl.ravel()
                if len(inl) >= MIN_PNP_INLIERS and (len(inl) >= PNP_MIN_INLIER_RATIO * len(obj) or len(inl) >= 50):
                    pose = (cv2.Rodrigues(rvec)[0], np.asarray(tvec, float).ravel(), inl)
                    # few inliers: only accepted when a verified pair confirms the rotation
                    if not self.pair_consistent(i, pose[0], confirm=len(inl) < STRONG_PNP_INLIERS):
                        pose = None
        fallback = pose is None
        if fallback:
            pose = self.register_rotation(i, obj, pts, K)
        if pose is None:
            pose = self.register_depth_prior(i)
            if pose is not None:
                self.depth_prior.append(i)
        if pose is None:
            return False
        R, t, inl = pose
        if fallback and not self.pair_consistent(i, R, confirm=True):
            return False
        if not fallback and len(inl) >= 6:
            try:
                rvec, tvec = cv2.solvePnPRefineLM(obj[inl], pts[inl], K, None, cv2.Rodrigues(R)[0],
                                                  t.reshape(3, 1).copy())
                R, t = cv2.Rodrigues(rvec)[0], np.asarray(tvec, float).ravel()
            except cv2.error:
                pass
        self.R[i], self.t[i] = R, t
        self.reg[i] = True
        self.order.append(i)
        self.pnp_inliers[i] = int(len(inl))
        err, z = self.reproj(nodes, self.X[trk], self.Ks())
        good = (err <= MAX_REPROJ_PX) & (z > 0)
        # verified 2D-3D matches of unassigned features extend their point's track (one feature per image)
        ext = good & (self.tr.node_track[nodes] < 0)
        if ext.any():
            has_i = np.zeros(self.tr.count, bool)
            own = self.tr.node_track[self.image_nodes(i)]
            has_i[own[own >= 0]] = True
            ext &= ~has_i[trk]
            _, first = np.unique(trk[ext], return_index=True)
            pick = np.nonzero(ext)[0][first]
            self.tr.node_track[nodes[pick]] = trk[pick]
            self.extended += len(pick)
            self._rebuild()
        own = self.tr.node_track[nodes] == trk
        self.outlier[nodes[own]] = ~good[own]
        return True

    def register_rotation(self, i: int, obj: np.ndarray, pts: np.ndarray,
                          K: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
        """Pose of a weakly connected image from its strongest verified pair with a registered image: rotation
        and baseline direction from the essential matrix (reliable with tens of inliers), only the baseline
        length from the 2D-3D correspondences (1-DoF consensus, so a handful of correct ones suffice)."""
        p = self.strong_pair(i)
        rel = None if p is None else self.rel_pose(p)
        if rel is None or len(obj) < 4:
            return None
        Rr, tr_ = rel
        other = p.j if p.i == i else p.i
        if p.i == i:      # x_other = Rr x_i + t  -> other's centre in camera i: -Rr^T t
            R = Rr.T @ self.R[other]
            d_cam = -Rr.T @ tr_
        else:             # x_i = Rr x_other + t  -> other's centre in camera i: t
            R = Rr @ self.R[other]
            d_cam = tr_
        u = R.T @ d_cam
        u /= max(np.linalg.norm(u), 1e-12)               # world direction from camera i towards the other camera
        c_o = -self.R[other].T @ self.t[other]
        x = _normalize(pts, K)
        A = (obj - c_o) @ R.T                            # camera-i coordinates are A + s B for centre c_o - s u
        B = R @ u
        a1 = A[:, 0] - x[:, 0] * A[:, 2]
        a2 = A[:, 1] - x[:, 1] * A[:, 2]
        b1 = x[:, 0] * B[2] - B[0]
        b2 = x[:, 1] * B[2] - B[1]
        den = b1 * b1 + b2 * b2
        s_k = np.where(den > 1e-12, (a1 * b1 + a2 * b2) / np.maximum(den, 1e-12), -1.0)

        def inliers(sv: float, thr: float) -> np.ndarray:
            Y = A + sv * B
            with np.errstate(divide="ignore", invalid="ignore"):
                e = np.hypot(K[0, 0] * (Y[:, 0] / Y[:, 2] - x[:, 0]), K[1, 1] * (Y[:, 1] / Y[:, 2] - x[:, 1]))
            return np.nonzero((Y[:, 2] > 0) & (e < thr))[0]

        # the two-view rotation is good to a degree or two (tens of pixels at the image border), so the
        # consensus is loose and the full pose is then refined on the agreeing correspondences
        best = np.zeros(0, int)
        for sv in np.unique(np.round(s_k[s_k > 0], 6)):
            inl = inliers(float(sv), 4 * PNP_THRESHOLD_PX)
            if len(inl) > len(best):
                best = inl
        if len(best) < 6:
            return None
        sv = float(np.sum(a1[best] * b1[best] + a2[best] * b2[best]) / max(np.sum(den[best]), 1e-12))
        if sv <= 0:
            return None
        import cv2

        rvec, tvec = cv2.Rodrigues(R)[0], (-R @ (c_o - sv * u)).reshape(3, 1)
        for thr in (3 * PNP_THRESHOLD_PX, 2 * PNP_THRESHOLD_PX, PNP_THRESHOLD_PX):
            proj, _ = cv2.projectPoints(obj, rvec, tvec, K, None)
            Xc = obj @ cv2.Rodrigues(rvec)[0].T + tvec.ravel()
            e = np.linalg.norm(proj[:, 0] - pts, axis=1)
            inl = np.nonzero((Xc[:, 2] > 0) & (e < thr))[0]
            if len(inl) < 6:
                return None
            try:
                rvec, tvec = cv2.solvePnPRefineLM(obj[inl], pts[inl], K, None, rvec, tvec)
            except cv2.error:
                return None
        proj, _ = cv2.projectPoints(obj, rvec, tvec, K, None)
        Xc = obj @ cv2.Rodrigues(rvec)[0].T + tvec.ravel()
        inl = np.nonzero((Xc[:, 2] > 0) & (np.linalg.norm(proj[:, 0] - pts, axis=1) < PNP_THRESHOLD_PX))[0]
        if len(inl) < max(MIN_TRANSLATION_POINTS, 0.2 * len(obj)):
            return None
        return cv2.Rodrigues(rvec)[0], tvec.ravel(), inl

    def register_depth_prior(self, i: int) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
        """Last resort for an image that shares many matches with one registered image but almost no 3D points
        (sweeping camera motion): two-view pose with the baseline length chosen so the pair's triangulated
        depths agree with the depths of nearby model points in the registered image. Bundle adjustment then
        settles the scale through whatever three-view tracks exist."""
        from scipy.spatial import cKDTree

        p = self.strong_pair(i)
        if p is None or p.n < DEPTH_PRIOR_PAIR:
            return None
        rel = self.rel_pose(p)
        if rel is None:
            return None
        Rr, tr_ = rel
        o = p.j if p.i == i else p.i
        a, b = self.images[p.i], self.images[p.j]
        x1 = _normalize(a.xy[p.m[:, 0]], self.groups[a.group].K())
        x2 = _normalize(b.xy[p.m[:, 1]], self.groups[b.group].K())
        if p.i == o:   # camera 1 = registered image, camera 2 = new image
            R_io, c_i, x_o, px_o = Rr, -Rr.T @ tr_, x1, a.xy[p.m[:, 0]]
            d_o, d_i = x1, x2
        else:          # camera 1 = new image, camera 2 = registered image
            R_io, c_i, x_o, px_o = Rr.T, tr_, x2, b.xy[p.m[:, 1]]
            d_o, d_i = x2, x1
        ro = np.c_[d_o, np.ones(len(d_o))]
        ro /= np.linalg.norm(ro, axis=1, keepdims=True)
        ri = np.c_[d_i, np.ones(len(d_i))] @ R_io          # rays of the new image in the registered camera frame
        ri /= np.linalg.norm(ri, axis=1, keepdims=True)
        Pm, s1, s2 = _midpoint(np.zeros((len(ro), 3)), ro, np.tile(c_i, (len(ro), 1)), ri)
        ang = np.degrees(np.arccos(np.clip(np.einsum("ij,ij->i", ro, ri), -1, 1)))
        good = (s1 > 0) & (s2 > 0) & (ang > 1.5)
        if good.sum() < 30 or np.median(ang[good]) < 2.5:
            return None
        z_unit, px = Pm[good, 2], px_o[good]
        nodes, trk = self.correspondences(o)
        nodes, trk = nodes[~self.outlier[nodes]], trk[~self.outlier[nodes]]
        if len(nodes) < 10:
            return None
        z_m = (self.X[trk] @ self.R[o].T + self.t[o])[:, 2]
        tree = cKDTree(self.tr.node_xy[nodes])
        ratios = []
        for k, nb in enumerate(tree.query_ball_point(px, r=60.0)):
            if len(nb) >= 2:
                ratios.append(np.median(z_m[nb]) / z_unit[k])
        if len(ratios) < 15:
            return None
        sc = float(np.median(ratios))
        if not np.isfinite(sc) or sc <= 0:
            return None
        R = R_io @ self.R[o]
        c_world = -self.R[o].T @ self.t[o] + self.R[o].T @ (sc * c_i)
        return R, -R @ c_world, np.zeros(0, int)

    def triangulate_image(self, i: int) -> int:
        nodes = self.image_nodes(i)
        trk = self.tr.node_track[nodes]
        sel = trk >= 0
        sel[sel] = ~self.has_X[trk[sel]]
        if not sel.any():
            return 0
        tracks = trk[sel]
        anchor = np.full(self.tr.count, -1, np.int64)
        anchor[tracks] = nodes[sel]
        return self.triangulate(tracks, anchor[tracks])

    def retriangulate(self) -> int:
        tr = self.tr
        regnode = self.reg[tr.node_img] & (tr.node_track >= 0)
        cnt = np.bincount(tr.node_track[regnode], minlength=tr.count)
        cand = np.nonzero((cnt >= 2) & ~self.has_X)[0]
        return self.triangulate(cand)

    # --- bundle adjustment
    def bundle(self, free_imgs: np.ndarray | None, max_iter: int, refine_focal: bool) -> None:
        tr = self.tr
        if free_imgs is None:
            tracks = np.nonzero(self.has_X)[0]
        else:
            nodes = np.concatenate([self.image_nodes(int(i)) for i in free_imgs])
            trk = tr.node_track[nodes]
            ok = (trk >= 0) & ~self.outlier[nodes]
            ok[ok] = self.has_X[trk[ok]]
            tracks = np.unique(trk[ok])
        if len(tracks) == 0:
            return
        pos, nodes = _expand(tr.ptr, tr.nodes, tracks)
        keep = self.reg[tr.node_img[nodes]] & ~self.outlier[nodes]
        pos, nodes = pos[keep], nodes[keep]
        imgs = tr.node_img[nodes]
        cams, oc = np.unique(imgs, return_inverse=True)
        if free_imgs is None:
            fixed = cams == self.order[0]
        else:
            fixed = ~np.isin(cams, free_imgs) | (cams == self.order[0])
        if fixed.all():
            return
        ptsu, op = np.unique(pos, return_inverse=True)
        tracks = tracks[ptsu]
        gidx = np.array([self.images[c].group for c in cams])
        groups_used, cg = np.unique(gidx, return_inverse=True)
        f0 = np.array([[self.groups[g].K0[0, 0], self.groups[g].K0[1, 1]] for g in gidx])
        c0 = np.array([[self.groups[g].K0[0, 2], self.groups[g].K0[1, 2]] for g in gidx])
        scale = np.array([self.groups[g].scale for g in groups_used])
        refine = np.array([refine_focal and self.groups[g].refine for g in groups_used], bool)
        t0 = time.perf_counter()
        R, t, X, scale, _ = _bundle_adjust(self.R[cams], self.t[cams], self.X[tracks], oc, op,
                                           tr.node_xy[nodes], f0, c0, cg, scale, refine, fixed,
                                           max_iter=max_iter, heartbeat=lambda: self.rep(self.progress()))
        self.ba_time += time.perf_counter() - t0
        upd = ~fixed
        self.R[cams[upd]], self.t[cams[upd]] = R[upd], t[upd]
        self.X[tracks] = X
        for g, s in zip(groups_used, scale):
            self.groups[g].scale = float(np.clip(s, 0.5, 2.0))
        self.refresh(tracks)

    def local_bundle(self, i: int) -> None:
        tr = self.tr
        nodes = self.image_nodes(i)
        trk = tr.node_track[nodes]
        ok = (trk >= 0) & ~self.outlier[nodes]
        ok[ok] = self.has_X[trk[ok]]
        if not ok.any():
            return
        _, nb = _expand(tr.ptr, tr.nodes, np.unique(trk[ok]))
        nb = nb[self.reg[tr.node_img[nb]] & ~self.outlier[nb]]
        cov = np.bincount(tr.node_img[nb], minlength=len(self.images))
        cov[i] = 0
        top = np.argsort(-cov)[:LOCAL_BA_IMAGES]
        free = np.r_[i, top[cov[top] > 0]]
        self.bundle(free, max_iter=6, refine_focal=False)

    def global_bundle(self, max_iter: int) -> None:
        refine = len(self.order) >= 5
        self.bundle(None, max_iter=max_iter, refine_focal=refine)
        self.filter_angles()
        self.retriangulate()
        self.last_global = len(self.order)

    def progress(self) -> float:
        return len(self.order) / max(len(self.images), 1)

    # --- initialisation
    def two_view(self, p: _Pair) -> tuple[float, np.ndarray, np.ndarray] | None:
        """Score, rotation and translation (|t| = 1) of a verified pair as an initial model."""
        import cv2

        a, b = self.images[p.i], self.images[p.j]
        Ka, Kb = self.groups[a.group].K(), self.groups[b.group].K()
        x1 = _normalize(a.xy[p.m[:, 0]], Ka)
        x2 = _normalize(b.xy[p.m[:, 1]], Kb)
        try:
            _, R, t, _ = cv2.recoverPose(p.E, x1, x2, np.eye(3))
        except cv2.error:
            return None
        t = t.ravel() / max(np.linalg.norm(t), 1e-12)
        d1 = np.c_[x1, np.ones(len(x1))]
        d1 /= np.linalg.norm(d1, axis=1, keepdims=True)
        d2 = np.c_[x2, np.ones(len(x2))] @ R  # R^T applied to row vectors
        d2 /= np.linalg.norm(d2, axis=1, keepdims=True)
        c2 = -R.T @ t
        Pm, s1, s2 = _midpoint(np.zeros((len(d1), 3)), d1, np.tile(c2, (len(d1), 1)), d2)
        ang = np.degrees(np.arccos(np.clip(np.einsum("ij,ij->i", d1, d2), -1, 1)))
        Xc2 = Pm @ R.T + t
        with np.errstate(divide="ignore", invalid="ignore"):
            e1 = np.hypot(Ka[0, 0] * (Pm[:, 0] / Pm[:, 2] - x1[:, 0]), Ka[1, 1] * (Pm[:, 1] / Pm[:, 2] - x1[:, 1]))
            e2 = np.hypot(Kb[0, 0] * (Xc2[:, 0] / Xc2[:, 2] - x2[:, 0]), Kb[1, 1] * (Xc2[:, 1] / Xc2[:, 2] - x2[:, 1]))
        good = (s1 > 0) & (s2 > 0) & (Pm[:, 2] > 0) & (Xc2[:, 2] > 0) & (ang >= MIN_TRI_ANGLE_DEG) & (e1 < MAX_REPROJ_PX) & (e2 < MAX_REPROJ_PX)
        ng = int(good.sum())
        if ng < max(40, 0.25 * p.n):
            return None
        med = float(np.median(ang[good]))
        return ng * min(1.0, med / 8.0), R, t

    def initialise(self, p: _Pair, R: np.ndarray, t: np.ndarray) -> bool:
        self.reg[p.i] = self.reg[p.j] = True
        self.R[p.i], self.t[p.i] = np.eye(3), np.zeros(3)
        self.R[p.j], self.t[p.j] = R, t
        self.order = [p.i, p.j]
        n = self.triangulate_image(p.j)
        if n < 30:
            return False
        self.bundle(None, max_iter=15, refine_focal=False)
        self.last_global = 2
        return int(self.has_X.sum()) >= 30

    # --- main loop
    def run(self) -> None:
        nI = len(self.images)
        while True:
            tr = self.tr
            ok = tr.node_track >= 0
            ok[ok] = self.has_X[tr.node_track[ok]]
            counts = np.bincount(tr.node_img[ok], minlength=nI)
            touching = counts >= MIN_PNP_CORRESPONDENCES
            for w in np.nonzero(~self.reg & ~touching)[0]:
                touching[w] = bool(self.neighbours(int(w)))
            elig = (~self.reg) & (self.tries < MAX_REGISTRATION_TRIES) & touching & \
                   (len(self.order) >= self.tried_at + 2)
            if not elig.any():
                if self.last_global < len(self.order):
                    self.global_bundle(10)
                    continue
                break
            strength = np.zeros(nI)
            for w in np.nonzero(elig)[0]:
                strength[w] = max((p.n for p in self.pairs_of[w] if self.reg[p.j if p.i == w else p.i]), default=0)
            i = int(np.argmax(np.where(elig, counts * 4 + strength, -1)))
            self.rep(self.progress(), f"registered {len(self.order)} of {nI} images")
            if not self.register(i):
                self.tries[i] += 1
                self.tried_at[i] = len(self.order)
                continue
            self.triangulate_image(i)
            self.local_bundle(i)
            if len(self.order) >= self.last_global * GLOBAL_BA_GROWTH + 2:
                self.global_bundle(8)
        # final refinement
        self.global_bundle(25)
        self.bundle(None, max_iter=15, refine_focal=len(self.order) >= 5)
        self.filter_angles()

    def stats(self) -> tuple[int, float]:
        tracks = np.nonzero(self.has_X)[0]
        if len(tracks) == 0:
            return 0, float("nan")
        pos, nodes = _expand(self.tr.ptr, self.tr.nodes, tracks)
        keep = self.reg[self.tr.node_img[nodes]] & ~self.outlier[nodes]
        err, _ = self.reproj(nodes[keep], self.X[tracks[pos[keep]]], self.Ks())
        return int(keep.sum()), float(np.sqrt(np.mean(err ** 2))) if keep.any() else float("nan")


def _map(images: list[_Image], groups: list[_Group], tr: _Tracks, pairs: list[_Pair], rep: _Reporter,
         ordered: bool) -> _Mapper | None:
    probe = _Mapper(images, groups, tr, pairs, rep, ordered)
    scored = []
    for p in sorted(pairs, key=lambda p: -p.n)[:INIT_CANDIDATES]:
        res = probe.two_view(p)
        if res is not None:
            scored.append((res[0], p, res[1], res[2]))
    scored.sort(key=lambda s: -s[0])
    best: _Mapper | None = None
    best_scales: list[float] = []
    tried: set[int] = set()
    scale0 = [g.scale for g in groups]
    attempts = 0
    for _, p, R, t in scored:
        if p.i in tried and p.j in tried:
            continue
        if attempts >= 4:
            break
        attempts += 1
        for g, s in zip(groups, scale0):
            g.scale = s
        m = _Mapper(images, groups, tr, pairs, rep, ordered)
        if not m.initialise(p, R, t):
            tried |= {p.i, p.j}
            continue
        m.run()
        if best is None or len(m.order) > len(best.order):
            best = m
            best_scales = [g.scale for g in groups]
        tried |= set(m.order)
        if len(best.order) >= 0.6 * len(images) or len(tried) >= len(images) - 2 or len(tried) > 0.9 * len(images):
            break
    if best is not None:
        for g, s in zip(groups, best_scales):
            g.scale = s
    return best


# --------------------------------------------------------------------------------------------- outputs

def _up_and_scale(views: list[View], P: np.ndarray, camera_height_m: float | None) -> tuple[float, dict[str, Any]]:
    """Factor bringing the SfM model to about metres: camera height above the floor found in the sparse cloud
    (the same logic as ``align.camera_height_scale``), with a scene-depth prior as a fallback."""
    from ..align import CAMERA_HEIGHT_PRIOR, align
    from ..geometry3d import estimate_normals

    target = float(camera_height_m) if camera_height_m else CAMERA_HEIGHT_PRIOR
    info: dict[str, Any] = {"target_camera_height_m": target}
    rec = Reconstruction(views=views, method="sfm_cpu", world="arbitrary", metric=False, scale_source="unknown")
    cams = np.array([v.T_wc[:3, 3] for v in views])
    depth_factor = None
    try:
        med_depth = []
        for v in views:
            Pc = (P - v.T_wc[:3, 3]) @ v.T_wc[:3, :3]
            z = Pc[:, 2]
            z = z[z > 0]
            if len(z) > 20:
                med_depth.append(np.median(z))
        if med_depth:
            depth_factor = SCENE_DEPTH_PRIOR_M / float(np.median(med_depth))
            info["median_scene_depth"] = float(np.median(med_depth))
    except Exception:  # noqa: BLE001 - diagnostics only
        pass
    try:
        if len(P) < 200:
            raise PipelineError("too few points for a floor estimate")
        N = estimate_normals(P, k=12)
        a = align(rec, P, N, 1.0)
        h = float(np.median(a.apply(cams)[:, 2]))
        if not np.isfinite(h) or h <= 1e-6:
            raise PipelineError("camera height not found")
        factor = target / h
        info.update(source="camera_height_hint" if camera_height_m else "camera_height_prior", camera_height=h)
        # a desk top mistaken for the floor makes the cameras look far too low: trust the depth prior instead
        if depth_factor is not None and not (0.4 < factor / depth_factor < 2.5):
            info["rejected_height_factor"] = factor
            factor = depth_factor
            info["source"] = "scene_depth_prior"
    except PipelineError as e:
        if depth_factor is None:
            raise
        info.update(source="scene_depth_prior", floor_error=e.message)
        factor = depth_factor
    info["factor"] = float(factor)
    return float(factor), info


def _draw_matches(im1: _Image, im2: _Image, m: np.ndarray, masks: dict[int, np.ndarray]) -> np.ndarray:
    import cv2

    def prep(im: _Image) -> tuple[np.ndarray, float]:
        img = im.kf.image()
        mk = masks.get(im.kf.idx)
        if mk is not None and mk.any():  # people stay unrecognisable in Lab previews
            mk = cv2.resize(mk.astype(np.uint8), (img.shape[1], img.shape[0]), interpolation=cv2.INTER_NEAREST) > 0
            img[mk] = cv2.GaussianBlur(img, (0, 0), 25)[mk]
        s = 420 / img.shape[0]
        return cv2.resize(img, (round(img.shape[1] * s), 420), interpolation=cv2.INTER_AREA), s

    a, sa = prep(im1)
    b, sb = prep(im2)
    canvas = np.hstack([a, np.full((420, 12, 3), 255, np.uint8), b])
    off = a.shape[1] + 12
    rng = np.random.default_rng(0)
    sel = rng.choice(len(m), min(len(m), 160), replace=False) if len(m) else []
    palette = [(84, 132, 255), (90, 200, 250), (120, 220, 140), (250, 160, 90), (200, 120, 255)]
    for k, q in enumerate(sel):
        p1 = tuple(np.round(im1.xy[m[q, 0]] * sa).astype(int))
        p2 = tuple(np.round(im2.xy[m[q, 1]] * sb).astype(int) + [off, 0])
        c = palette[k % len(palette)]
        cv2.line(canvas, p1, p2, c, 1, cv2.LINE_AA)
        cv2.circle(canvas, p1, 3, c, -1, cv2.LINE_AA)
        cv2.circle(canvas, p2, 3, c, -1, cv2.LINE_AA)
    return canvas


def _draw_match_graph(n: int, pairs: list[_Pair], reg: np.ndarray) -> np.ndarray:
    import cv2

    M = np.zeros((n, n), np.float32)
    for p in pairs:
        M[p.i, p.j] = M[p.j, p.i] = p.n
    v = np.log1p(M) / max(np.log1p(M.max()), 1e-6)
    img = cv2.applyColorMap((v * 255).astype(np.uint8), cv2.COLORMAP_MAGMA)
    img[M == 0] = (40, 30, 30)
    cell = max(2, 480 // max(n, 1))
    img = cv2.resize(img, (n * cell, n * cell), interpolation=cv2.INTER_NEAREST)
    bar = np.zeros((8, n * cell, 3), np.uint8)
    for i in range(n):  # registered images marked along the top
        bar[:, i * cell:(i + 1) * cell] = (120, 220, 140) if reg[i] else (70, 70, 200)
    return np.vstack([bar, img])


def _draw_top(views: list[View], P: np.ndarray, C: np.ndarray) -> np.ndarray:
    """Top-down view of the sparse cloud (gravity from the cameras' image-down axes) with the camera path."""
    import cv2

    from ..geometry3d import rotation_between

    down = np.mean([v.T_wc[:3, 1] for v in views], axis=0)
    Rz = rotation_between(-down / max(np.linalg.norm(down), 1e-9), np.array([0.0, 0.0, 1.0]))
    Q = P @ Rz.T
    cams = np.array([v.T_wc[:3, 3] for v in views]) @ Rz.T
    allxy = np.vstack([Q[:, :2], cams[:, :2]])
    lo, hi = np.percentile(allxy, 1, axis=0) - 0.3, np.percentile(allxy, 99, axis=0) + 0.3
    span = float(max(hi - lo))
    px = 760 / max(span, 1e-6)
    W, H = int((hi[0] - lo[0]) * px) + 40, int((hi[1] - lo[1]) * px) + 40
    img = np.full((H, W, 3), 250, np.uint8)
    u = ((Q[:, 0] - lo[0]) * px + 20).astype(int)
    v = (H - ((Q[:, 1] - lo[1]) * px + 20)).astype(int)
    ok = (u >= 0) & (u < W) & (v >= 0) & (v < H)
    order = np.argsort(Q[ok, 2])  # higher points drawn last
    img[v[ok][order], u[ok][order]] = C[ok][order]
    img = cv2.erode(img, np.ones((2, 2), np.uint8))
    cu = ((cams[:, 0] - lo[0]) * px + 20).astype(int)
    cv_ = (H - ((cams[:, 1] - lo[1]) * px + 20)).astype(int)
    pts = np.stack([cu, cv_], 1).reshape(-1, 1, 2)
    cv2.polylines(img, [pts], False, (60, 120, 255), 2, cv2.LINE_AA)
    for p in pts[:, 0]:
        cv2.circle(img, (int(p[0]), int(p[1])), 4, (40, 90, 230), -1, cv2.LINE_AA)
    return img


def reconstruct_sfm_cpu(keyframes: list[Keyframe], masks: dict[int, np.ndarray], workdir: Path,
                        progress: Callable[[float, str | None], None] | None = None, *, ordered: bool,
                        refine_focal: bool | None = None, camera_height_m: float | None = None,
                        densify: bool = True, max_dense_views: int = MAX_DENSE_VIEWS) -> Reconstruction:
    """Camera poses, intrinsics and a sparse cloud from images alone, densified with stereo when possible.

    ``ordered``: keyframes of one video in time order (sequential + loop matching); False for photo sets.
    ``refine_focal``: self-calibrate the focal length per camera group; None = only for guessed intrinsics.
    ``camera_height_m``: capture hint for the metric pre-scale; with it the result is reported as metric
    (``scale_source="prior"``) so later stages keep the user's height instead of the generic 1.35 m prior.
    """
    if len(keyframes) < 3:
        raise PipelineError("structure-from-motion needs at least 3 overlapping images",
                            "Add 20–60 overlapping photos taken while walking around the room.")
    rep = _Reporter(progress)
    timing: dict[str, float] = {}
    t0 = time.perf_counter()
    rep.span(0.0, 0.2, "finding features")
    images = _extract_all(keyframes, masks, rep)
    timing["features_s"] = time.perf_counter() - t0

    # one intrinsics group per (size, K): a video's keyframes share one focal length
    gkey: dict[tuple, int] = {}
    groups: list[_Group] = []
    for im in images:
        K = im.kf.K
        key = (im.kf.size, *np.round(K[:2, :3].ravel(), 3).tolist())
        if key not in gkey:
            guess = _k_is_guess(im.kf)
            gkey[key] = len(groups)
            groups.append(_Group(K0=np.asarray(K, np.float64), refine=guess if refine_focal is None else bool(refine_focal)))
        im.group = gkey[key]

    t1 = time.perf_counter()
    rep.span(0.2, 0.45, "matching")
    cand = _candidate_pairs(images, ordered)
    pairs = _match_pairs(images, groups, cand, rep, ordered)
    timing["matching_s"] = time.perf_counter() - t1
    if len(pairs) < 2:
        raise PipelineError("the images do not overlap enough to match features",
                            "Take overlapping photos (each sharing about two thirds of the previous view) or walk slower.")

    t2 = time.perf_counter()
    rep.span(0.45, 0.8, "solving camera positions")
    tr = _build_tracks(images, pairs)
    mapper = _map(images, groups, tr, pairs, rep, ordered)
    timing["mapping_s"] = time.perf_counter() - t2
    n_reg = 0 if mapper is None else len(mapper.order)
    if mapper is None or n_reg < 3:
        raise PipelineError(f"structure-from-motion registered only {n_reg} of {len(images)} images",
                            "Move sideways while filming (not only turning on the spot) and keep good overlap.")
    obs, rms = mapper.stats()
    Ks = mapper.Ks()

    # views in capture order, camera-to-world
    reg_idx = [i for i in range(len(images)) if mapper.reg[i]]
    T_wc = {}
    for i in reg_idx:
        T = np.eye(4)
        T[:3, :3] = mapper.R[i].T
        T[:3, 3] = -mapper.R[i].T @ mapper.t[i]
        T_wc[i] = T
    tracks = np.nonzero(mapper.has_X)[0]
    P = mapper.X[tracks].copy()
    # colour of each point: its first registered observation
    pos, nodes = _expand(tr.ptr, tr.nodes, tracks)
    keep = mapper.reg[tr.node_img[nodes]]
    pos, nodes = pos[keep], nodes[keep]
    first = np.r_[True, pos[1:] != pos[:-1]]
    Cs = np.zeros((len(tracks), 3), np.uint8)
    Cs[pos[first]] = tr.node_color[nodes[first]]

    sparse_views = [View(kf=images[i].kf, K=Ks[i], T_wc=T_wc[i]) for i in reg_idx]
    factor, prescale = _up_and_scale(sparse_views, P, camera_height_m)
    P *= factor
    for i in reg_idx:
        T_wc[i][:3, 3] *= factor
    sparse_views = [View(kf=images[i].kf, K=Ks[i], T_wc=T_wc[i]) for i in reg_idx]

    sizes = np.bincount([im.group for k, im in enumerate(images) if mapper.reg[k]], minlength=len(groups))
    main = groups[int(np.argmax(sizes))]
    focal = round(float(main.K()[0, 0]), 2)
    metric = camera_height_m is not None
    world, scale_source = "arbitrary", ("prior" if metric else "unknown")
    diag: dict[str, Any] = {
        "registered": n_reg, "total": len(keyframes), "points": int(len(P)), "observations": obs,
        "reproj_rms_px": round(rms, 3), "focal_px": focal, "focal_refined": bool(main.refine),
        "focal_change": round(float(main.scale), 4), "camera_groups": len(groups),
        "pairs_matched": len(cand), "pairs_verified": len(pairs),
        "tracks": tr.count, "ordered": ordered, "prescale": prescale,
        "init_pair": [int(images[mapper.order[0]].kf.idx), int(images[mapper.order[1]].kf.idx)],
    }
    lab: list[dict[str, Any]] = []
    try:
        best = max((p for p in pairs if mapper.reg[p.i] and mapper.reg[p.j] and abs(p.i - p.j) >= 2),
                   key=lambda p: p.n, default=None) or max(pairs, key=lambda p: p.n)
        lab.append({"kind": "image", "name": "matches", "label": "Matched features between two views",
                    "bgr": _draw_matches(images[best.i], images[best.j], best.m, masks)})
        if len(images) <= 200:
            lab.append({"kind": "image", "name": "match_graph", "label": "Which images overlap (match strength)",
                        "bgr": _draw_match_graph(len(images), pairs, mapper.reg), "people": False})
        lab.append({"kind": "image", "name": "sparse_top", "label": "Sparse 3D points and camera path (top view)",
                    "bgr": _draw_top(sparse_views, P, Cs), "people": False})
    except Exception:  # noqa: BLE001 - previews must never fail a reconstruction
        log.exception("could not draw SfM previews")

    rec: Reconstruction | None = None
    t3 = time.perf_counter()
    if densify:
        rep.span(0.8, 1.0, "dense stereo")
        from .stereo import reconstruct_stereo

        posed = [dataclasses.replace(images[i].kf, K=Ks[i], T_wc=T_wc[i]) for i in reg_idx]
        try:
            st = reconstruct_stereo(posed, masks, rep, world=world, metric=metric, scale_source=scale_source,
                                    window=10 if ordered else None, min_keyframes=3, min_views=3,
                                    max_views=max_dense_views)
            samples = sum(int(np.count_nonzero(v.valid)) for v in st.views)
            diag["dense_views"], diag["dense_samples"] = len(st.views), samples
            if samples >= 20_000:
                by_idx = {kf.idx: kf for kf in keyframes}
                dense = [dataclasses.replace(v, kf=by_idx.get(v.kf.idx, v.kf)) for v in st.views]
                have = {v.kf.idx for v in dense}
                rest = [v for v in sparse_views if v.kf.idx not in have]
                views = dense + rest if len(dense) >= (len(dense) + len(rest)) / 3 else dense
                order_of = {kf.idx: k for k, kf in enumerate(keyframes)}
                views.sort(key=lambda v: order_of.get(v.kf.idx, 0))
                rec = Reconstruction(views=views, method="sfm_cpu", world=world, metric=metric,
                                     scale_source=scale_source, sparse_points=P, sparse_colors=Cs)
                diag["method_detail"] = "sfm_cpu + stereo"
            else:
                diag["dense_error"] = f"only {samples} valid depth samples"
        except PipelineError as e:
            diag["dense_error"] = e.message
    timing["dense_s"] = time.perf_counter() - t3
    if rec is None:
        rec = Reconstruction(views=sparse_views, method="sfm_cpu", world=world, metric=metric,
                             scale_source=scale_source, sparse_points=P, sparse_colors=Cs)
        diag["method_detail"] = "sfm_cpu (sparse)"
    timing["ba_s"] = mapper.ba_time
    timing["total_s"] = time.perf_counter() - t0
    diag["timing"] = {k: round(v, 2) for k, v in timing.items()}
    lab.append({"kind": "json", "name": "sfm", "label": "Structure-from-motion summary", "data": {
        **{k: diag[k] for k in ("registered", "total", "points", "reproj_rms_px", "focal_px", "pairs_verified",
                                "method_detail", "timing")},
        "images": [{"idx": int(im.kf.idx), "features": int(len(im.xy)), "registered": bool(mapper.reg[k]),
                    "pnp_inliers": mapper.pnp_inliers.get(k)} for k, im in enumerate(images)],
    }})
    rec.diagnostics = diag
    rec.lab = lab
    log.info("sfm_cpu: %d/%d registered, %d points, %.2f px, %s, %.1f s", n_reg, len(keyframes), len(P), rms,
             diag["method_detail"], timing["total_s"])
    return rec
