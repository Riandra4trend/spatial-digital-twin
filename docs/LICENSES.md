# Licence register

Audience: whoever approves releases (engineering lead, legal). It lists every third-party component the product
ships or downloads, its licence, and whether it may be used commercially. The PRD's risk register notes that many
strong 3D models are non-commercial. The backend enforces this for model checkpoints in
`backend/app/pipeline/licenses.py`: in production only checkpoints marked commercial may load, and anything not in
the register is refused until someone reviews it.

Re-check this list when dependencies are upgraded. The versions are the ones the project was developed and tested
with (October 2026).

## Model checkpoints (downloaded at runtime)

| Checkpoint | Used for | Licence | Commercial use |
| --- | --- | --- | --- |
| `facebook/map-anything-apache` | Feed-forward metric reconstruction (GPU) | Apache-2.0 | ✅ default |
| `facebook/map-anything` | (same, stronger) | CC-BY-NC-4.0 | ❌ blocked in prod |
| RF-DETR-Seg (`rf-detr-seg-preview`, `rf-detr-base`) | People and furniture masks | Apache-2.0 | ✅ |
| YuNet `face_detection_yunet_2023mar.onnx` (`yunet`), © 2020 Shiqi Yu, OpenCV model zoo | Face blurring | MIT | ✅ (baked into the images) |
| YOLOX-S `object_detection_yolox_2022nov.onnx` (`yolox-s`), Megvii YOLOX exported by the OpenCV model zoo | People in CCTV, video-file and device frames; people masking on CPU | Apache-2.0 | ✅ |
| YOLOX-Tiny `yolox_tiny.onnx` (`yolox-tiny`), official Megvii release 0.1.1rc0 | Faster person detector (optional) | Apache-2.0 | ✅ |
| Depth Anything V2 Small, metric indoor: `depth_anything_v2_vits_indoor_dynamic.onnx` (`depth-anything-v2-small-metric-indoor`; Hypersim fine-tune, ONNX export by fabio-sim/Depth-Anything-ONNX, Apache-2.0) | Depth from one photo; CCTV auto-calibration without a GPU | Apache-2.0 | ✅ |
| Depth Anything V2 Base / Large / Giant (`depth-anything-v2-base`, `-large`) | (not used) | CC-BY-NC-4.0 per the official README, even where a Hugging Face card says otherwise | ❌ blocked |
| Depth Anything 3 | Monocular depth for CCTV auto-calibration (GPU) | Varies per checkpoint (some CC-BY-NC) | ⚠️ choose an Apache-2.0 checkpoint and add it to the register |
| SpatialLM | (evaluated, not used) | CC-BY-NC-4.0 | ❌ |
| SAM 3 | (evaluated, not used) | SAM licence | ⚠️ review before use |

`SDT_ALLOW_NONCOMMERCIAL_MODELS=true` exists for research builds only. Startup refuses it when `SDT_ENV=prod`.

The ONNX files are fetched by `backend/scripts/download_models.py` (or *Admin › System* in the app) from the URLs
pinned in `backend/app/samples/catalog.py`, and each download is checked against its pinned sha256. The OpenCV zoo
files come from `media.githubusercontent.com` (the `raw.githubusercontent.com` URLs serve Git LFS pointers only).

## Sample data (downloaded at runtime)

The *Samples* page and `python -m app.samples` download real footage so users can see the product work on real
data. Nothing below is committed to the repository except a list of frame timestamps (see the TUM row). The app
shows each sample's attribution next to it and stores it with the space it creates.

| Data | Used as | Licence | Attribution shown |
| --- | --- | --- | --- |
| TUM RGB-D benchmark, sequence `freiburg1_room`: the RGB-D archive, `-rgb.avi`, `-external.avi`, `-groundtruth.txt` from https://cvg.cit.tum.de/data/datasets/rgbd-dataset | Office RGB-D scan (`tum-office-rgbd`), plain video (`tum-office-video`), photo set (`tum-office-photos`), fixed camera with people (`cctv-tum-office`) | CC BY 4.0 | TUM RGB-D benchmark, sequence freiburg1_room (RGB-D images, ground truth, RGB and external-camera movies). J. Sturm, N. Engelhard, F. Endres, W. Burgard, D. Cremers, "A Benchmark for the Evaluation of RGB-D SLAM Systems", Proc. IROS 2012. https://cvg.cit.tum.de/data/datasets/rgbd-dataset — licensed CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/). Modified: subsampled, re-encoded, depth converted to millimetres, poses converted to a Y-up frame. |
| `backend/app/samples/data/tum_fr1_room_rgb_timestamps.txt` (the timestamp column of the sequence's `rgb.txt`, bundled) | Matching the plain video and photos to the ground truth | CC BY 4.0 | as above |
| Intel IoT Devkit `sample-videos`: `people-detection.mp4`, `store-aisle-detection.mp4` (pinned to commit `57978890822836f2b4743852f04f62fc511757e4`) | Looping virtual CCTV cameras (`cctv-intel-studio`, `cctv-intel-aisle`) | CC BY 4.0 | "<file>" from Intel IoT Devkit sample-videos (https://github.com/intel-iot-devkit/sample-videos), © Intel Corporation, licensed under CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/). Changes: looped as a virtual camera; detection overlays added. |

* **People in the footage.** CC BY 4.0 does not license publicity or privacy rights (§2(b)(1)). The app shows the
  people in these clips only as anonymous positions; camera previews are blurred and never stored. When the sample
  photo set is cut from the TUM walkthrough, frames without people are preferred and any remaining heads are
  blurred.
* **Deliberately not used.** OpenCV's `vtest.avi` (PETS 2009 footage, research use only), Pexels/Pixabay clips (their
  terms forbid automated downloading and standalone redistribution), mip-NeRF 360 (no licence stated), Tanks and
  Temples (non-commercial in practice) and ETH3D (CC BY-NC-SA).

## Backend (Python)

| Package | Licence | Notes |
| --- | --- | --- |
| FastAPI, Starlette, Uvicorn | MIT, BSD-3-Clause, BSD-3-Clause | |
| SQLAlchemy | MIT | |
| psycopg 3 | **LGPL-3.0** | Used unmodified as a dynamically loaded library, which is compatible with proprietary use |
| pydantic, pydantic-settings | MIT | |
| PyJWT, python-multipart, email-validator | MIT, Apache-2.0, Unlicense | |
| httpx, boto3, temporalio | BSD-3-Clause, Apache-2.0, MIT | |
| NumPy, SciPy, Shapely, scikit-image | BSD-3-Clause | |
| opencv-python-headless | Apache-2.0 (OpenCV) + MIT (wrapper) | The wheel bundles FFmpeg under **LGPL-2.1**, dynamically linked |
| Pillow | MIT-CMU (HPND) | |
| OR-Tools | Apache-2.0 | |
| SimPy | MIT | |
| ReportLab (open-source edition) | BSD-3-Clause | |
| ezdxf | MIT | |
| pypdfium2 / PDFium | Apache-2.0 or BSD-3-Clause / BSD-3-Clause | |
| google-genai | Apache-2.0 | The Gemini API itself is under Google's API terms; see "Services" |
| onnxruntime | MIT | Runs Depth Anything V2 on CPU |
| *GPU extras:* PyTorch, gsplat, rfdetr, map-anything (code) | BSD-3-Clause, Apache-2.0, Apache-2.0, Apache-2.0 | |
| *Optional:* JuPedSim | **LGPL-3.0** | Only when installed; used unmodified for evacuation movement |
| *Optional binaries:* COLMAP, GLOMAP | BSD-3-Clause | Reconstruction fallback |

## Web app (npm)

| Package | Licence |
| --- | --- |
| React, react-dom, react-router | MIT |
| three, @react-three/fiber, @react-three/drei | MIT |
| @mkkellogg/gaussian-splats-3d | MIT |
| zustand | MIT |
| Vite, Vitest, @vitejs/plugin-react | MIT |
| @vitejs/plugin-basic-ssl (development only: HTTPS on the LAN for phone cameras) | MIT |
| TypeScript | Apache-2.0 |
| @fontsource-variable/plus-jakarta-sans, @fontsource-variable/space-grotesk, @fontsource-variable/jetbrains-mono (self-hosted fonts) | OFL-1.1 |
| lucide-react (icons) | ISC |
| qrcode (pairing QR codes for phone cameras) | MIT |

## Capture app

| Component | Licence |
| --- | --- |
| Flutter SDK and engine | BSD-3-Clause |
| http, path_provider, crypto, shared_preferences, connectivity_plus, camera, flutter_secure_storage | BSD-3-Clause |
| provider, permission_handler | MIT |
| Google ARCore SDK for Android (`com.google.ar:core`) | Apache-2.0 (the AR services app is under Google Play terms) |
| ARKit, AVFoundation, SceneKit | Apple platform SDKs (Apple Developer Program terms) |

## Infrastructure images

| Image | Licence |
| --- | --- |
| PostgreSQL | PostgreSQL Licence |
| SeaweedFS | Apache-2.0 |
| Caddy | Apache-2.0 |
| Temporal (optional) | MIT |
| python, node, nvidia/cuda base images | PSF / MIT / NVIDIA Deep Learning Container licence (CUDA runtime redistribution terms) |

## Services

| Service | Terms | How the product uses it |
| --- | --- | --- |
| Google Gemini API | Gemini API terms; free-tier content may be used to improve Google products | Optional. It receives only masked or blurred imagery, metrics JSON and user text, never imagery from private homes on the free tier. Use the paid tier (`SDT_GEMINI_TIER=paid`) for customer data. |
| Hugging Face Hub | Per-model licences (above) | Downloads checkpoints on the GPU worker. Pre-fetch them with `scripts/download_models.py --gpu`. |
| Public file hosts: `media.githubusercontent.com`, `github.com` releases, `huggingface.co` (mirror), `cvg.cit.tum.de`, `raw.githubusercontent.com` | Per-file licences (above) | Only when an admin downloads models or a user loads a sample. Plain downloads; nothing is uploaded. |
