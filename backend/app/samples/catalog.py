"""What the real sample data and the optional model files are, where they download from, and their licences.

Every URL, size and sha256 below was checked on 2026-10-06 (HEAD request plus a full download whose hash matched an
independent second download or the server's LFS ETag). Mirrors are tried in order. Licences are verified against the
upstream LICENSE files / dataset pages; attribution text is shown in the app and in docs/LICENSES.md.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

SampleKind = Literal["rgbd_scan", "video", "photos", "cctv"]

CC_BY_4 = "CC-BY-4.0"
CC_BY_4_URL = "https://creativecommons.org/licenses/by/4.0/"
APACHE_2 = "Apache-2.0"
APACHE_2_URL = "https://www.apache.org/licenses/LICENSE-2.0"
MIT = "MIT"
MIT_URL = "https://opensource.org/license/mit"


@dataclass(frozen=True)
class RemoteFile:
    name: str                  # file name in the local cache folder
    urls: tuple[str, ...]      # mirrors, tried in order
    size: int                  # bytes
    sha256: str | None = None  # None: size check only

    @property
    def size_mb(self) -> float:
        return round(self.size / 1e6, 1)


@dataclass(frozen=True)
class Sample:
    id: str
    title: str
    kind: SampleKind
    description: str
    files: tuple[RemoteFile, ...]
    licence: str
    licence_url: str
    attribution: str
    source_url: str
    scan_kind: str | None = None          # scan kind it is loaded as (None: a camera feed)
    space_name: str | None = None         # demo space the loader creates or reuses (by name)
    space_type: str = "office"
    uses: tuple[str, ...] = ()            # samples whose downloaded files this one is derived from
    local_override: bool = False          # SDT_SAMPLES_LOCAL_TUM may stand in for the download
    params: dict[str, Any] = field(default_factory=dict, hash=False, compare=False)  # converter settings


@dataclass(frozen=True)
class ModelFile:
    id: str                    # id in the licence register (app/pipeline/licenses.py)
    title: str
    purpose: str
    file: RemoteFile           # file.name is the file name under data_dir/models (auto-discovered there)
    licence: str
    licence_url: str
    source_url: str
    attribution: str
    setting: str | None = None  # Settings field that points at an explicit path instead of auto-discovery
    optional: bool = False      # not fetched by default


# ------------------------------------------------------------------------------------------------- sample data
TUM_BASE = "https://cvg.cit.tum.de/rgbd/dataset/freiburg1/rgbd_dataset_freiburg1_room"
TUM_SEQUENCE = "rgbd_dataset_freiburg1_room"
TUM_SOURCE_URL = "https://cvg.cit.tum.de/data/datasets/rgbd-dataset/download#freiburg1_room"
TUM_ATTRIBUTION = (
    "TUM RGB-D benchmark, sequence freiburg1_room (RGB-D images, ground truth, RGB and external-camera movies). "
    "J. Sturm, N. Engelhard, F. Endres, W. Burgard, D. Cremers, \"A Benchmark for the Evaluation of RGB-D SLAM "
    "Systems\", Proc. IROS 2012. https://cvg.cit.tum.de/data/datasets/rgbd-dataset — licensed CC BY 4.0 "
    "(https://creativecommons.org/licenses/by/4.0/). Modified: subsampled, re-encoded, depth converted to "
    "millimetres, poses converted to a Y-up frame."
)
TUM_OFFICE_SPACE = "Office room — TUM real scan"

INTEL_COMMIT = "57978890822836f2b4743852f04f62fc511757e4"
INTEL_SOURCE_URL = "https://github.com/intel-iot-devkit/sample-videos"


def _intel_urls(name: str) -> tuple[str, ...]:
    return (f"https://raw.githubusercontent.com/intel-iot-devkit/sample-videos/{INTEL_COMMIT}/{name}",
            f"https://raw.githubusercontent.com/intel-iot-devkit/sample-videos/master/{name}")


def _intel_attribution(name: str) -> str:
    return (f"\"{name}\" from Intel IoT Devkit sample-videos ({INTEL_SOURCE_URL}), © Intel Corporation, licensed "
            f"under CC BY 4.0 ({CC_BY_4_URL}). Changes: looped as a virtual camera; detection overlays added. "
            "People in the clip are shown only as anonymous positions.")


TUM_TGZ = RemoteFile(f"{TUM_SEQUENCE}.tgz", (f"{TUM_BASE}.tgz",), 782_381_450,
                     "5ace47a1d2e53696bc939a84999293a04a7226958e848a609666691fd3cc38da")
TUM_GROUNDTRUTH = RemoteFile(f"{TUM_SEQUENCE}-groundtruth.txt", (f"{TUM_BASE}-groundtruth.txt",), 332_920,
                             "66b6770d887a5a3b69c94c3b186c3f76fe092ca25399772177f41aed984bd1b0")
TUM_RGB_AVI = RemoteFile(f"{TUM_SEQUENCE}-rgb.avi", (f"{TUM_BASE}-rgb.avi",), 13_765_996,
                         "904f2c932e82e1aa0acf0682800993803b5089b25e424421074ef4f27df7721a")
TUM_EXTERNAL_AVI = RemoteFile(f"{TUM_SEQUENCE}-external.avi", (f"{TUM_BASE}-external.avi",), 16_722_568,
                              "ae51589bdf807a79c3f630cd04a0b517266a56d14a9bc4031c2fbf41f6ed3600")

SAMPLES: dict[str, Sample] = {s.id: s for s in (
    Sample(
        id="tum-office-rgbd",
        title="Office room — real RGB-D scan",
        kind="rgbd_scan",
        description=("A depth camera (Kinect) carried in a full loop around a real university office: colour video, "
                     "registered depth and motion-capture camera positions from the TUM RGB-D benchmark. It runs "
                     "the same depth-fusion path as a LiDAR phone scan and should give a measured twin of the room."),
        files=(TUM_TGZ,),
        licence=CC_BY_4, licence_url=CC_BY_4_URL, attribution=TUM_ATTRIBUTION, source_url=TUM_SOURCE_URL,
        scan_kind="phone_capture", space_name=TUM_OFFICE_SPACE, space_type="office", local_override=True,
        params={"fps": 10.0},
    ),
    Sample(
        id="tum-office-video",
        title="Office room — plain walkthrough video",
        kind="video",
        description=("The same office walkthrough as an ordinary video, with no depth and no device tracking: the "
                     "app has to work out the camera motion and the 3D room by itself. The recovered camera path is "
                     "checked against the motion-capture ground truth."),
        files=(TUM_RGB_AVI, TUM_GROUNDTRUTH),
        licence=CC_BY_4, licence_url=CC_BY_4_URL, attribution=TUM_ATTRIBUTION, source_url=TUM_SOURCE_URL,
        scan_kind="video_upload", space_name=TUM_OFFICE_SPACE, space_type="office", local_override=True,
    ),
    Sample(
        id="tum-office-photos",
        title="Office room — 36 photos",
        kind="photos",
        description=("Thirty-six sharp frames picked from the office walkthrough and uploaded as a set of photos, "
                     "like taking pictures around a room with a phone. Shows what photos alone can reconstruct; the "
                     "camera positions are checked against the motion-capture ground truth."),
        files=(),
        licence=CC_BY_4, licence_url=CC_BY_4_URL, attribution=TUM_ATTRIBUTION, source_url=TUM_SOURCE_URL,
        scan_kind="photo_set", space_name=TUM_OFFICE_SPACE, space_type="office", uses=("tum-office-video",),
        params={"n_photos": 36},
    ),
    Sample(
        id="cctv-tum-office",
        title="Office room — fixed camera with people",
        kind="cctv",
        description=("A fixed camcorder filming the same office while people walk around and work at the desks. "
                     "It plays on a loop as a virtual CCTV camera on the office twin."),
        files=(TUM_EXTERNAL_AVI,),
        licence=CC_BY_4, licence_url=CC_BY_4_URL, attribution=TUM_ATTRIBUTION, source_url=TUM_SOURCE_URL,
        space_name=TUM_OFFICE_SPACE, space_type="office", local_override=True,
    ),
    Sample(
        id="cctv-intel-studio",
        title="Studio room — ceiling camera",
        kind="cctv",
        description=("A high corner camera over an empty studio with a wooden floor; people come in through the "
                     "door and walk across. Plays on a loop as a calibrated virtual CCTV camera."),
        files=(RemoteFile("people-detection.mp4", _intel_urls("people-detection.mp4"), 5_482_579,
                          "18ffe8672d741e3e29c9d891d22c59d453720b086c25b35c88b393d55f92f693"),),
        licence=CC_BY_4, licence_url=CC_BY_4_URL, attribution=_intel_attribution("people-detection.mp4"),
        source_url=INTEL_SOURCE_URL, space_name="Studio room — CCTV demo", space_type="office",
    ),
    Sample(
        id="cctv-intel-aisle",
        title="Shop aisle — shoppers",
        kind="cctv",
        description=("An elevated camera looking down a crockery-shop aisle with several shoppers browsing the "
                     "shelves. Plays on a loop as a calibrated virtual CCTV camera in a retail space."),
        files=(RemoteFile("store-aisle-detection.mp4", _intel_urls("store-aisle-detection.mp4"), 9_214_573,
                          "3526fee39cac70d6366471e4324a6d63b337c8f8ab99c015521bee0d60ed6e04"),),
        licence=CC_BY_4, licence_url=CC_BY_4_URL, attribution=_intel_attribution("store-aisle-detection.mp4"),
        source_url=INTEL_SOURCE_URL, space_name="Crockery aisle — CCTV demo", space_type="retail",
    ),
)}

# ------------------------------------------------------------------------------------------------- model files
ZOO_COMMIT = "47534e27c9851bb1128ccc0102f1145e27f23f98"  # opencv_zoo; raw.githubusercontent serves LFS pointers only


def _zoo_urls(model_dir: str, name: str) -> tuple[str, ...]:
    return (f"https://media.githubusercontent.com/media/opencv/opencv_zoo/{ZOO_COMMIT}/models/{model_dir}/{name}",
            f"https://huggingface.co/opencv/{model_dir}/resolve/main/{name}")


MODELS: dict[str, ModelFile] = {m.id: m for m in (
    ModelFile(
        id="yolox-s",
        title="Person detector (YOLOX-S)",
        purpose="Finds people in CCTV, video-file and phone camera frames, and masks them in scans on CPU.",
        file=RemoteFile("object_detection_yolox_2022nov.onnx",
                        _zoo_urls("object_detection_yolox", "object_detection_yolox_2022nov.onnx"), 35_858_002,
                        "c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063"),
        licence=APACHE_2, licence_url=APACHE_2_URL,
        source_url="https://github.com/opencv/opencv_zoo/tree/main/models/object_detection_yolox",
        attribution="YOLOX-S (Megvii, Apache-2.0), ONNX export from the OpenCV model zoo (Apache-2.0).",
        setting="person_detector_onnx",
    ),
    ModelFile(
        id="yolox-tiny",
        title="Fast person detector (YOLOX-Tiny)",
        purpose="A smaller, faster person detector for slow machines; used when YOLOX-S is not installed.",
        file=RemoteFile("yolox_tiny.onnx",
                        ("https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_tiny.onnx",),
                        20_219_662, "427cc366d34e27ff7a03e2899b5e3671425c262ea2291f88bb942bc1cc70b0f7"),
        licence=APACHE_2, licence_url=APACHE_2_URL, source_url="https://github.com/Megvii-BaseDetection/YOLOX",
        attribution="YOLOX-Tiny (Megvii, Apache-2.0), official ONNX release 0.1.1rc0.",
        setting="person_detector_onnx", optional=True,
    ),
    ModelFile(
        id="yunet",
        title="Face detector (YuNet)",
        purpose="Blurs faces in stored scan frames, Pipeline Lab images and camera previews.",
        file=RemoteFile("face_detection_yunet_2023mar.onnx",
                        _zoo_urls("face_detection_yunet", "face_detection_yunet_2023mar.onnx"), 232_589,
                        "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"),
        licence=MIT, licence_url=MIT_URL,
        source_url="https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet",
        attribution="YuNet face detector © 2020 Shiqi Yu (MIT), from the OpenCV model zoo.",
        setting="face_detector_onnx",
    ),
    ModelFile(
        id="depth-anything-v2-small-metric-indoor",
        title="Depth from one photo (Depth Anything V2 Small, metric indoor)",
        purpose=("Estimates depth in metres from a single image: 1–2 photo scans and camera auto-calibration "
                 "without a GPU."),
        file=RemoteFile("depth_anything_v2_vits_indoor_dynamic.onnx",
                        ("https://github.com/fabio-sim/Depth-Anything-ONNX/releases/download/v2.0.0/"
                         "depth_anything_v2_vits_indoor_dynamic.onnx",),
                        99_092_413, "2e25a3f332b34d885a1b3059cab471f7916a36099325810821b2d6e0471f74ad"),
        licence=APACHE_2, licence_url=APACHE_2_URL,
        source_url="https://huggingface.co/depth-anything/Depth-Anything-V2-Metric-Hypersim-Small",
        attribution=("Depth Anything V2 Small, metric indoor (Hypersim) checkpoint (Apache-2.0, L. Yang et al. 2024); "
                     "ONNX export by fabio-sim/Depth-Anything-ONNX (Apache-2.0)."),
        setting="depth_onnx",
    ),
)}


def get_sample(sample_id: str) -> Sample:
    try:
        return SAMPLES[sample_id]
    except KeyError:
        raise KeyError(f"unknown sample '{sample_id}'") from None


def get_model(model_id: str) -> ModelFile:
    try:
        return MODELS[model_id]
    except KeyError:
        raise KeyError(f"unknown model '{model_id}'") from None


def sample_files(sample_id: str) -> list[tuple[str, RemoteFile]]:
    """Every file a sample needs as ``(owner sample id, file)``: its own files, then those of the samples it uses.
    Files are cached under the owner's folder, so derived samples share one download."""
    s = get_sample(sample_id)
    out: list[tuple[str, RemoteFile]] = [(s.id, f) for f in s.files]
    for dep in s.uses:
        out += [pair for pair in sample_files(dep) if pair not in out]
    return out


def download_size(sample_id: str) -> int:
    """Bytes to download for a sample, including the files it is derived from."""
    return sum(f.size for _, f in sample_files(sample_id))
