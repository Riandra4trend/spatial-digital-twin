"""Runtime settings. Every value can be overridden with an ``SDT_``-prefixed environment variable."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_INSECURE_DEFAULT_SECRET = "dev-insecure-secret-change-me-before-production"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="SDT_", extra="ignore")

    env: Literal["dev", "test", "prod"] = "dev"
    database_url: str = "sqlite:///./data/sdt.db"
    data_dir: Path = Path("./data")

    # Object storage: local filesystem for development, S3 API (SeaweedFS gateway) in production.
    storage_backend: Literal["local", "s3"] = "local"
    s3_endpoint_url: str | None = None
    s3_bucket: str = "sdt"
    s3_access_key: str | None = None
    s3_secret_key: str | None = None
    s3_region: str = "ap-southeast-3"
    s3_cache_max_gb: float = 20.0  # local read cache of S3 objects (workers, file serving); LRU-evicted

    # Security
    secret_key: str = _INSECURE_DEFAULT_SECRET
    access_token_minutes: int = 12 * 60
    file_url_ttl_s: int = 6 * 3600
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173", "http://127.0.0.1:5173"])
    public_base_url: str = "http://localhost:8000"
    frontend_base_url: str = "http://localhost:5173"
    bootstrap_admin_email: str | None = None
    bootstrap_admin_password: str | None = None

    # Jobs
    job_backend: Literal["db", "temporal"] = "db"
    embedded_worker: bool = True
    worker_resources: list[str] = Field(default_factory=lambda: ["cpu", "gpu"])
    job_poll_interval_s: float = 1.0
    job_stale_after_s: int = 15 * 60
    temporal_host: str = "localhost:7233"
    temporal_namespace: str = "default"
    temporal_task_queue: str = "sdt-jobs"

    # Uploads
    upload_chunk_size: int = 8 * 1024 * 1024
    max_upload_bytes: int = 4 * 1024**3
    max_video_seconds: int = 20 * 60
    min_video_seconds: float = 5.0

    # AI / 3D pipeline
    torch_device: str = "auto"
    mapanything_checkpoint: str = "facebook/map-anything-apache"
    allow_noncommercial_models: bool = False
    rfdetr_variant: str = "seg"
    person_detector_onnx: Path | None = None
    face_detector_onnx: Path | None = None
    # Depth Anything V2 metric-indoor Small ONNX (CPU mono depth); None: auto-discovered in data_dir/models
    depth_onnx: Path | None = None
    require_people_masking: bool = False
    colmap_bin: str = "colmap"
    glomap_bin: str = "glomap"
    max_keyframes: int = 240
    splat_iterations: int = 7000
    splat_max_gaussians: int = 1_500_000
    splat_web_gaussians: int = 400_000

    # Gemini (google-genai). Gemini never computes sizes or runs simulations.
    gemini_api_key: str | None = None
    gemini_tier: Literal["free", "paid"] = "free"
    gemini_model_flash: str = "gemini-3.8-flash"
    gemini_model_lite: str = "gemini-3.5-flash-lite"
    gemini_timeout_s: float = 30.0

    # Integrations
    prd1_api_url: str | None = None
    prd1_api_key: str | None = None
    decor_api_url: str | None = None
    decor_api_key: str | None = None
    hosting_region: str = "asia-southeast2"

    # Simulation
    sim_max_workers: int = 8
    sim_default_seeds: int = 10

    # Live layer
    live_fusion_radius_m: float = 0.6
    live_track_timeout_s: float = 3.0
    live_broadcast_hz: float = 4.0

    # Camera streams (CCTV/IP URLs, looped video files, browser devices): "embedded" runs them in the API process
    camera_streams: Literal["embedded", "off"] = "embedded"
    allow_loopback_cameras: bool | None = None  # None: allowed in dev/test, refused in prod
    allow_private_cameras: bool = True          # CCTV usually lives on the LAN
    stream_max_cameras: int = 16                # concurrent server-side readers (url/file cameras)

    # Real sample data (app/samples): downloads are cached in samples_dir (default: data_dir/samples).
    samples_dir: Path | None = None
    # Local copy of TUM RGB-D fr1_room (the extracted rgbd_dataset_freiburg1_room folder or its .tgz) so the
    # 782 MB archive is not downloaded again.
    samples_local_tum: Path | None = None

    @field_validator("data_dir", "samples_dir", "samples_local_tum")
    @classmethod
    def _resolve_dir(cls, v: Path | None) -> Path | None:
        # abspath, not resolve(): resolve() follows subst/junctions back to long physical paths, which pushes
        # storage keys past the Windows MAX_PATH limit.
        return None if v is None else Path(os.path.abspath(v.expanduser()))

    def validate_for_runtime(self) -> None:
        if self.env == "prod":
            if self.secret_key == _INSECURE_DEFAULT_SECRET or len(self.secret_key) < 32:
                raise RuntimeError("SDT_SECRET_KEY must be set to a random value of at least 32 characters in prod")
            if self.allow_noncommercial_models:
                raise RuntimeError("Non-commercial model checkpoints cannot be enabled in prod (license register)")

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    s.data_dir.mkdir(parents=True, exist_ok=True)
    return s
