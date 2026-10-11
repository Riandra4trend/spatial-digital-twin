"""Fetch the optional model files (see app/samples/catalog.py and docs/LICENSES.md) and check that they load.

    python scripts/download_models.py               # YOLOX-S person detector, YuNet faces, Depth Anything V2 Small
    python scripts/download_models.py --optional    # ... plus the faster YOLOX-Tiny
    python scripts/download_models.py --only yunet  # just some of them (ids: --list)
    python scripts/download_models.py --gpu         # also warm the MapAnything (Apache-2.0) and RF-DETR caches

Files go to $SDT_DATA_DIR/models (default backend/data/models), where the app finds them by name: no .env edits
are needed. Downloads resume after an interruption and are verified against pinned sha256 sums. Only permissively
licensed checkpoints are listed. With --dir elsewhere (e.g. a Docker image), the matching SDT_* settings are printed.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import get_settings  # noqa: E402
from app.samples.catalog import MODELS, ModelFile  # noqa: E402
from app.samples.fetch import FetchError, download, models_dir, verify  # noqa: E402


def _bar(name: str):
    last = [0.0]

    def show(done: int, total: int | None) -> None:
        now = time.monotonic()
        if total and done < total and now - last[0] < 0.2:
            return
        last[0] = now
        size = f"{done / 1e6:6.1f}/{total / 1e6:.1f} MB" if total else f"{done / 1e6:6.1f} MB"
        print(f"\r  downloading {name:<40} {size}", end="", flush=True)

    return show


def check_load(m: ModelFile, path: Path) -> str:
    """Load the model with the runtime the app uses; returns a short verdict."""
    import cv2
    import numpy as np

    if m.id == "yunet":
        if not hasattr(cv2, "FaceDetectorYN"):
            return "this OpenCV build has no FaceDetectorYN (faces fall back to head-region blurring)"
        det = cv2.FaceDetectorYN.create(str(path), "", (320, 320), 0.6, 0.3, 5000)
        det.detect(np.full((320, 320, 3), 127, np.uint8))
        return "loads in OpenCV"
    if m.id.startswith("yolox"):
        size = 640 if m.id == "yolox-s" else 416
        blob = np.full((1, 3, size, size), 114.0, np.float32)
        engines = [("new", getattr(cv2.dnn, "ENGINE_NEW", None)), ("classic", getattr(cv2.dnn, "ENGINE_CLASSIC", None))]
        for name, engine in engines:
            try:
                net = cv2.dnn.readNet(str(path), "", "", engine) if engine is not None else cv2.dnn.readNet(str(path))
                net.setInput(blob)
                out = net.forward(net.getUnconnectedOutLayersNames())[0]
                return f"runs in OpenCV DNN ({name} engine), output {tuple(out.shape)}"
            except cv2.error:
                continue
        return "FAILED to run in OpenCV DNN"
    if m.id.startswith("depth-anything"):
        try:
            import onnxruntime as ort
        except ImportError:
            return "downloaded; needs onnxruntime to run (pip install -r requirements.txt)"
        sess = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
        inp = sess.get_inputs()[0]
        out = sess.run(None, {inp.name: np.zeros((1, 3, 518, 518), np.float32)})[0]
        return f"runs in onnxruntime, output {tuple(out.shape)}"
    return "downloaded"


def warm_gpu_models() -> None:
    s = get_settings()
    try:
        from mapanything.models import MapAnything

        MapAnything.from_pretrained(s.mapanything_checkpoint)
        print(f"ok  MapAnything checkpoint cached: {s.mapanything_checkpoint}")
    except ImportError:
        print("- mapanything not installed (pip install -r requirements-gpu.txt)")
    try:
        from rfdetr import RFDETRSegPreview

        RFDETRSegPreview()
        print("ok  RF-DETR-Seg weights cached")
    except ImportError:
        print("- rfdetr not installed (pip install -r requirements-gpu.txt)")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", type=Path, help="target directory (default: $SDT_DATA_DIR/models, auto-discovered)")
    ap.add_argument("--only", help="comma-separated model ids (see --list)")
    ap.add_argument("--optional", action="store_true", help="also fetch optional models (YOLOX-Tiny)")
    ap.add_argument("--no-check", action="store_true", help="skip the load test after downloading")
    ap.add_argument("--list", action="store_true", help="list the models and exit")
    ap.add_argument("--gpu", action="store_true", help="also download MapAnything / RF-DETR weights")
    args = ap.parse_args()

    if args.list:
        for m in MODELS.values():
            flag = " (optional)" if m.optional else ""
            print(f"{m.id:<40} {m.file.size_mb:6.1f} MB  {m.licence:<11} {m.title}{flag}")
        return 0
    if args.only:
        wanted = [w.strip() for w in args.only.split(",") if w.strip()]
        unknown = [w for w in wanted if w not in MODELS]
        if unknown:
            print(f"unknown model id(s): {', '.join(unknown)} (see --list)", file=sys.stderr)
            return 2
        chosen = [MODELS[w] for w in wanted]
    else:
        chosen = [m for m in MODELS.values() if args.optional or not m.optional]
    target = Path(args.dir).absolute() if args.dir else models_dir()
    print(f"Models folder: {target}")
    rows: list[tuple[str, str, str]] = []
    failed = False
    for m in chosen:
        dest = target / m.file.name
        try:
            if verify(m.file, dest):
                state = "present, sha256 ok"
            else:
                download(m.file, dest, progress=_bar(m.file.name))
                print()
                state = "downloaded, sha256 ok"
            note = "" if args.no_check else check_load(m, dest)
            failed |= note.startswith("FAILED")
        except (FetchError, OSError) as e:
            print()
            state, note, failed = "FAILED", str(e), True
        except Exception as e:  # noqa: BLE001 - a load check must not hide the summary
            state, note, failed = "downloaded", f"FAILED load check: {type(e).__name__}: {e}", True
        rows.append((m.id, state, note))
        print(f"{'ok ' if not state.startswith('FAILED') else '!! '} {m.id}: {state}{'; ' + note if note else ''}")
    if args.gpu:
        warm_gpu_models()

    print("\nSummary")
    for mid, state, note in rows:
        m = MODELS[mid]
        print(f"  {mid:<40} {m.file.size_mb:6.1f} MB  {m.licence:<11} {state}")
    default_dir = (get_settings().data_dir / "models").resolve()
    if target.resolve() == default_dir:
        print("\nThe app finds these files in its models folder by name; no settings are needed.")
    else:
        print("\nThis is not the app's models folder; point the settings at the files:")
        done: set[str] = set()
        for mid, state, _ in rows:  # catalog order: the preferred model of each setting comes first
            m = MODELS[mid]
            if m.setting and m.setting not in done and not state.startswith("FAILED"):
                done.add(m.setting)
                print(f"  SDT_{m.setting.upper()}={target / m.file.name}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
