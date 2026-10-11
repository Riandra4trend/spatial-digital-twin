"""Request/response models of the REST API (DT-FR-74)."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from .cameras import CameraSettings, CameraSource, ImageSize, StreamStatus
from .layout import SPACE_TYPES, Layout


def _as_utc(v: Any) -> Any:
    """Naive datetimes are UTC (SQLite drops the zone of ``DateTime(timezone=True)`` columns)."""
    if isinstance(v, datetime):
        return v.replace(tzinfo=timezone.utc) if v.tzinfo is None else v
    if isinstance(v, dict) and any(isinstance(x, datetime) for x in v.values()):
        return {k: _as_utc(x) for k, x in v.items()}
    if isinstance(v, list) and any(isinstance(x, datetime) for x in v):
        return [_as_utc(x) for x in v]
    return v


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    @field_validator("*", mode="after")
    @classmethod
    def _naive_datetimes_are_utc(cls, v: Any) -> Any:
        # Serialised with an explicit zone ("…Z"), so browsers do not read UTC timestamps as local time.
        return _as_utc(v)


# ------------------------------------------------------------------------------------------- auth & users
class LoginIn(BaseModel):
    email: str
    password: str


class UserOut(ORM):
    id: str
    org_id: str
    email: str
    name: str
    role: str
    is_active: bool
    created_at: datetime
    last_login_at: datetime | None = None


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_at: datetime
    user: UserOut


class RegisterIn(BaseModel):
    organization: str = Field(min_length=2, max_length=200)
    name: str = Field(min_length=1, max_length=200)
    email: EmailStr
    password: str = Field(min_length=8, max_length=200)


class UserCreateIn(BaseModel):
    email: EmailStr
    name: str = Field(min_length=1, max_length=200)
    role: Literal["admin", "manager", "planner", "designer", "technician", "approver", "viewer"] = "viewer"
    password: str = Field(min_length=8, max_length=200)


class UserUpdateIn(BaseModel):
    name: str | None = None
    role: Literal["admin", "manager", "planner", "designer", "technician", "approver", "viewer"] | None = None
    is_active: bool | None = None
    password: str | None = Field(default=None, min_length=8, max_length=200)


class ApiKeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    scopes: list[Literal["live:ingest", "read", "write", "zones:sync"]] = Field(default_factory=lambda: ["read"])
    space_id: str | None = None


class ApiKeyOut(ORM):
    id: str
    name: str
    prefix: str
    scopes: list[str]
    space_id: str | None
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None
    key: str | None = None  # only returned once, at creation


# ------------------------------------------------------------------------------------------- spaces
class SpaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    type: str = "other"
    address: str | None = Field(default=None, max_length=500)
    timezone: str = "Asia/Jakarta"
    area_m2: float | None = Field(default=None, gt=0, le=1_000_000)
    is_private_home: bool = False
    prd1_site_id: str | None = None

    @field_validator("type")
    @classmethod
    def _type(cls, v: str) -> str:
        if v not in SPACE_TYPES:
            raise ValueError(f"type must be one of {', '.join(SPACE_TYPES)}")
        return v


class SpaceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    type: str | None = None
    address: str | None = None
    timezone: str | None = None
    area_m2: float | None = Field(default=None, gt=0)
    is_private_home: bool | None = None
    prd1_site_id: str | None = None
    settings: dict[str, Any] | None = None

    @field_validator("type")
    @classmethod
    def _type(cls, v: str | None) -> str | None:
        if v is not None and v not in SPACE_TYPES:
            raise ValueError(f"type must be one of {', '.join(SPACE_TYPES)}")
        return v


class SpaceOut(ORM):
    id: str
    org_id: str
    name: str
    type: str
    address: str | None
    timezone: str
    area_m2: float | None
    is_private_home: bool
    prd1_site_id: str | None
    settings: dict[str, Any]
    created_at: datetime
    updated_at: datetime


# ------------------------------------------------------------------------------------------- scans
class UploadFileDecl(BaseModel):
    # photo sets: photo_0001.jpg … (any case; HEIC names are accepted here only to answer with "photo_unreadable")
    name: str = Field(pattern=r"^(manifest\.json|frames\.jsonl|depth\.zip|video\.(mp4|mov|webm|MP4|MOV|WEBM)"
                              r"|photo_[0-9]{4}\.([jJ][pP][eE]?[gG]|[pP][nN][gG]|[wW][eE][bB][pP]|[hH][eE][iI][cCfF]))$")
    size: int = Field(gt=0)
    sha256: str | None = Field(default=None, pattern=r"^[0-9a-fA-F]{64}$")


class CaptureHints(BaseModel):
    """What the uploader knows about the camera; stored in ``scan.manifest["capture_hints"]``."""

    hfov_deg: float | None = Field(default=None, ge=30, le=120)          # field of view across the long side
    camera_height_m: float | None = Field(default=None, ge=0.3, le=3.0)  # scale prior for photos/plain video
    source: Literal["upload", "browser", "sample"] | None = None


class ScanCreateIn(BaseModel):
    kind: Literal["phone_capture", "video_upload", "photo_set"]
    owner_consent: bool
    files: list[UploadFileDecl] = Field(min_length=1, max_length=600)
    manifest: dict[str, Any] | None = None  # required for phone captures; optional and unvalidated for photo sets
    capture_hints: CaptureHints | None = None
    level_id: str = "L0"
    twin_id: str | None = None  # add to an existing twin (multi-room / multi-floor stitching)
    scale_reference: dict[str, Any] | None = None


class UploadFileState(BaseModel):
    name: str
    size: int
    received: int


class UploadSession(BaseModel):
    chunk_size: int
    files: list[UploadFileState]


class ScanOut(ORM):
    id: str
    space_id: str
    twin_id: str | None
    kind: str
    status: str
    stage: str | None
    progress: float
    quality: dict[str, Any]
    error: str | None
    level_id: str
    scale_reference: dict[str, Any] | None
    created_at: datetime
    completed_at: datetime | None
    data_deleted_at: datetime | None
    lab_verdict: dict[str, Any] | None = None  # Pipeline Lab verdict summary {level, headline, score} for lists

    @model_validator(mode="after")
    def _lab_verdict(self) -> "ScanOut":
        if self.lab_verdict is None:
            lab = (self.quality or {}).get("lab")
            v = lab.get("verdict") if isinstance(lab, dict) else None
            if isinstance(v, dict):
                self.lab_verdict = {k: v.get(k) for k in ("level", "headline", "score")}
        return self


class ScanCreated(BaseModel):
    scan: ScanOut
    upload: UploadSession


# ------------------------------------------------------------------------------------------- twins
class TwinOut(ORM):
    id: str
    space_id: str
    version: int
    status: str
    source: str
    layout: dict[str, Any]
    dimension_report: dict[str, Any]
    scale_source: str | None
    scale_factor: float
    published_at: datetime | None
    created_at: datetime
    updated_at: datetime
    assets: dict[str, Any] = Field(default_factory=dict)
    asset_urls: dict[str, str] = Field(default_factory=dict)


class TwinCreateIn(BaseModel):
    layout: Layout | None = None
    from_demo: str | None = None


class TwinObjectOut(ORM):
    id: str
    object_key: str
    category: str
    library_id: str | None
    label: str | None
    pose: dict[str, Any]
    size: list[float]
    shape: str
    confidence: float
    size_confidence: float
    source: str
    status: str
    detection: dict[str, Any]
    crops: list[str]
    crop_urls: list[str] = Field(default_factory=list)
    verify: bool = False


class TwinObjectUpdate(BaseModel):
    status: Literal["confirmed", "rejected", "pending"] | None = None
    category: str | None = None
    library_id: str | None = None
    label: str | None = None
    pose: dict[str, float] | None = None
    size: tuple[float, float, float] | None = None
    shape: Literal["box", "round"] | None = None

    @field_validator("size")
    @classmethod
    def _size(cls, v):
        if v is not None and any(not (0 < x <= 100) for x in v):
            raise ValueError("sizes must be within (0, 100] m")
        return v


class TwinObjectCreate(BaseModel):
    category: str
    library_id: str | None = None
    label: str | None = None
    pose: dict[str, float]
    size: tuple[float, float, float]
    shape: Literal["box", "round"] = "box"


class ScaleCorrectionIn(BaseModel):
    p1: tuple[float, float, float]
    p2: tuple[float, float, float]
    true_length_m: float = Field(gt=0.05, le=500)
    note: str | None = None


class ArchitectureUpdate(BaseModel):
    layout: Layout


# ------------------------------------------------------------------------------------------- options
class OptionCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    parent_option_id: str | None = None
    notes: str | None = None


class OptionUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    notes: str | None = None
    status: Literal["draft", "proposed", "archived"] | None = None


class OptionOut(ORM):
    id: str
    twin_id: str
    space_id: str
    parent_option_id: str | None
    name: str
    notes: str | None
    status: str
    is_baseline: bool
    is_temporary: bool
    version: int
    metrics: dict[str, Any] | None
    created_at: datetime
    updated_at: datetime


class OptionDetail(OptionOut):
    layout: dict[str, Any]


class LayoutSaveIn(BaseModel):
    layout: Layout
    base_version: int
    message: str | None = Field(default=None, max_length=500)


class OptionVersionOut(ORM):
    id: str
    option_id: str
    version: int
    message: str | None
    created_by: str | None
    created_at: datetime


class CompareIn(BaseModel):
    option_ids: list[str] = Field(min_length=2, max_length=4)


class CommentIn(BaseModel):
    body: str = Field(min_length=1, max_length=5000)
    anchor: dict[str, Any] | None = None
    guest_name: str | None = Field(default=None, max_length=120)


class CommentOut(ORM):
    id: str
    option_id: str
    user_id: str | None
    guest_name: str | None
    body: str
    anchor: dict[str, Any] | None
    resolved: bool
    created_at: datetime
    author: str | None = None


class VoteIn(BaseModel):
    value: Literal[-1, 0, 1]


class DecisionIn(BaseModel):
    decision: Literal["approved", "rejected", "changes_requested"]
    note: str | None = Field(default=None, max_length=5000)


class ArrayIn(BaseModel):
    template_id: str | None = None
    library_id: str | None = None
    mode: Literal["grid", "line", "arc"] = "grid"
    count: int = Field(ge=1, le=1000)
    cols: int | None = Field(default=None, ge=1, le=200)
    spacing: float = Field(default=1.5, ge=0, le=50)
    spacing_y: float | None = Field(default=None, ge=0, le=50)
    spacing_mode: Literal["gap", "center"] = "gap"
    origin: tuple[float, float]
    rotation: float = 0.0
    direction: float = 0.0
    center: tuple[float, float] | None = None
    radius: float | None = Field(default=None, gt=0)
    start_angle: float = 0.0
    end_angle: float = 3.141592653589793
    face_center: bool = True


class NLEditIn(BaseModel):
    text: str = Field(min_length=2, max_length=1000)
    selection: list[str] = Field(default_factory=list)
    layout: Layout | None = None  # the editor's current (unsaved) layout; defaults to the saved version


class ReportIn(BaseModel):
    option_ids: list[str] = Field(min_length=1, max_length=4)
    images: dict[str, list[str]] = Field(default_factory=dict)  # option_id -> base64 PNG screenshots
    include_summary: bool = True


class GenerateOptionsIn(BaseModel):
    library_id: str
    count: int | None = Field(default=None, ge=1, le=500)  # None = as many as fit
    objective: Literal["max_seats", "target_count"] = "max_seats"
    min_aisle: float | None = Field(default=None, gt=0, le=5)
    zone_id: str | None = None
    keep_existing: bool = True
    n_options: int = Field(default=3, ge=1, le=5)
    base_option_id: str | None = None


# ------------------------------------------------------------------------------------------- measurements
class MeasurementIn(BaseModel):
    kind: Literal["distance", "area", "clearance", "height"]
    points: list[tuple[float, float, float]] = Field(min_length=1, max_length=200)
    label: str | None = Field(default=None, max_length=200)
    option_id: str | None = None
    object_ids: list[str] | None = None


class MeasurementOut(ORM):
    id: str
    twin_id: str
    option_id: str | None
    kind: str
    points: list[list[float]]
    value: float
    label: str | None
    created_at: datetime


# ------------------------------------------------------------------------------------------- jobs, share
class JobOut(ORM):
    id: str
    kind: str
    status: str
    progress: float
    stage: str | None
    message: str | None
    error: str | None
    result: dict[str, Any] | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class ShareLinkIn(BaseModel):
    space_id: str
    twin_id: str | None = None
    option_ids: list[str] = Field(default_factory=list, max_length=4)
    expires_in_hours: int = Field(default=168, ge=1, le=24 * 90)
    permission: Literal["view", "comment"] = "view"
    label: str | None = Field(default=None, max_length=200)


class ShareLinkOut(ORM):
    id: str
    space_id: str
    twin_id: str | None
    option_ids: list[str]
    permission: str
    label: str | None
    token_hint: str
    expires_at: datetime
    revoked_at: datetime | None
    access_count: int
    last_access_at: datetime | None
    created_at: datetime
    url: str | None = None


# ------------------------------------------------------------------------------------------- simulation
class ScenarioIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    option_id: str
    template: str
    config: dict[str, Any] = Field(default_factory=dict)
    baseline_scenario_id: str | None = None


class ScenarioUpdate(BaseModel):
    name: str | None = None
    option_id: str | None = None
    config: dict[str, Any] | None = None
    baseline_scenario_id: str | None = None


class ScenarioOut(ORM):
    id: str
    space_id: str
    option_id: str
    name: str
    template: str
    config: dict[str, Any]
    baseline_scenario_id: str | None
    created_at: datetime
    updated_at: datetime


class RunIn(BaseModel):
    seeds: int | None = Field(default=None, ge=1, le=50)


class RunOut(ORM):
    id: str
    scenario_id: str
    option_id: str
    option_version: int
    status: str
    progress: float
    seeds: int
    results: dict[str, Any] | None
    calibration: dict[str, Any] | None
    summary: str | None
    error: str | None
    job_id: str | None
    created_at: datetime
    completed_at: datetime | None


class CalibrateIn(BaseModel):
    observed: dict[str, float] | None = None
    from_live: dict[str, datetime] | None = None  # {"start": …, "end": …}


class WhatIfIn(BaseModel):
    text: str = Field(min_length=3, max_length=1000)
    option_id: str
    scenario_id: str | None = None
    template: str | None = None


# ------------------------------------------------------------------------------------------- live layer
class CameraIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    # prd1: external PRD 1 feed · rtsp: any network URL (RTSP, MJPEG, HLS…) · file: uploaded video looped as CCTV ·
    # browser: frames pushed by a laptop/phone browser
    source: CameraSource = "prd1"
    external_id: str | None = Field(default=None, max_length=100)
    rtsp_url: str | None = Field(default=None, max_length=1000)
    level_id: str = Field(default="L0", min_length=1, max_length=32)
    image_size: ImageSize | None = None
    settings: CameraSettings | None = None


class CameraUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    external_id: str | None = Field(default=None, max_length=100)
    rtsp_url: str | None = Field(default=None, max_length=1000)
    level_id: str | None = Field(default=None, min_length=1, max_length=32)
    image_size: ImageSize | None = None
    settings: CameraSettings | None = None  # partial: only the given keys change


class CameraOut(ORM):
    id: str
    space_id: str
    name: str
    source: str
    external_id: str | None
    level_id: str
    image_size: list[int] | None
    calibration: dict[str, Any] | None
    status: str
    created_at: datetime
    url_masked: str | None = None             # stream URL with the password replaced by ***
    coverage: list[list[float]] | None = None  # field of view on the floor (plan metres)
    stream: StreamStatus | None = None        # null for prd1 cameras


class ManualCalibrationIn(BaseModel):
    image_points: list[tuple[float, float]] = Field(min_length=4, max_length=50)
    floor_points: list[tuple[float, float]] = Field(min_length=4, max_length=50)
    image_size: ImageSize | None = None       # size of the image the points were clicked on


class Detection(BaseModel):
    track_id: str | None = None
    foot: tuple[float, float] | None = None       # image pixel of the feet (bottom centre of the box)
    bbox: tuple[float, float, float, float] | None = None  # x1, y1, x2, y2 pixels
    floor: tuple[float, float] | None = None      # already on the floor plan (metres), if PRD 1 projected it
    role: Literal["customer", "employee", "unknown"] = "unknown"
    confidence: float = Field(default=1.0, ge=0, le=1)


class IngestFrame(BaseModel):
    camera_id: str                                 # our camera id or PRD 1 external id
    t: datetime
    detections: list[Detection] = Field(default_factory=list, max_length=500)


class IngestAlert(BaseModel):
    kind: str
    message: str
    severity: Literal["info", "warning", "critical"] = "info"
    t: datetime | None = None
    camera_id: str | None = None
    foot: tuple[float, float] | None = None
    floor: tuple[float, float] | None = None
    external_id: str | None = None


class IngestBatch(BaseModel):
    space_id: str
    frames: list[IngestFrame] = Field(default_factory=list, max_length=200)
    alerts: list[IngestAlert] = Field(default_factory=list, max_length=100)
