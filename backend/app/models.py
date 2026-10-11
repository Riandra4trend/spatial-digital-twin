"""Database entities (PRD 2 "Key data entities" plus auth, jobs, audit and live-layer tables)."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base

JSONType = JSON().with_variant(JSONB(), "postgresql")


def uid() -> str:
    return uuid.uuid4().hex


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow,
                                                 nullable=False)


# --------------------------------------------------------------------------------------------------- tenancy
class Organization(Base, TimestampMixin):
    __tablename__ = "organizations"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    name: Mapped[str] = mapped_column(String(200))
    settings: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)


class User(Base, TimestampMixin):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    email: Mapped[str] = mapped_column(String(254), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200))
    password_hash: Mapped[str] = mapped_column(String(300))
    role: Mapped[str] = mapped_column(String(32), default="viewer")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    token_version: Mapped[int] = mapped_column(Integer, default=0)  # bump to revoke all tokens


class ApiKey(Base, TimestampMixin):
    """Integration keys (PRD 1 live ingest, REST API clients). Only a hash of the secret is stored."""

    __tablename__ = "api_keys"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    prefix: Mapped[str] = mapped_column(String(16), index=True)
    secret_hash: Mapped[str] = mapped_column(String(128))
    scopes: Mapped[list[str]] = mapped_column(JSONType, default=list)
    space_id: Mapped[str | None] = mapped_column(ForeignKey("spaces.id", ondelete="CASCADE"))
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# --------------------------------------------------------------------------------------------------- spaces
class Space(Base, TimestampMixin):
    __tablename__ = "spaces"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    type: Mapped[str] = mapped_column(String(32), default="other")
    address: Mapped[str | None] = mapped_column(String(500))
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Jakarta")
    area_m2: Mapped[float | None] = mapped_column(Float)
    is_private_home: Mapped[bool] = mapped_column(Boolean, default=False)  # keeps scans off the Gemini free tier
    prd1_site_id: Mapped[str | None] = mapped_column(String(100))
    settings: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    twins: Mapped[list["Twin"]] = relationship(back_populates="space", cascade="all, delete-orphan")


class Scan(Base, TimestampMixin):
    __tablename__ = "scans"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    space_id: Mapped[str] = mapped_column(ForeignKey("spaces.id", ondelete="CASCADE"), index=True)
    twin_id: Mapped[str | None] = mapped_column(ForeignKey("twins.id", ondelete="SET NULL"), index=True)
    kind: Mapped[str] = mapped_column(String(32))  # phone_capture | video_upload | cctv
    status: Mapped[str] = mapped_column(String(32), default="uploading", index=True)
    stage: Mapped[str | None] = mapped_column(String(64))
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    manifest: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    files: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, default=list)  # [{name,size,sha256,received,key}]
    scale_reference: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    quality: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    error: Mapped[str | None] = mapped_column(Text)
    level_id: Mapped[str] = mapped_column(String(32), default="L0")
    transform: Mapped[list[float] | None] = mapped_column(JSONType)  # 4x4 row-major scan → twin (stitching)
    owner_consent: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    data_deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Twin(Base, TimestampMixin):
    __tablename__ = "twins"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    space_id: Mapped[str] = mapped_column(ForeignKey("spaces.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(32), default="draft")  # draft|processing|review|published|archived
    source: Mapped[str] = mapped_column(String(32), default="manual")  # manual|scan|floorplan
    layout: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)  # architecture + confirmed objects
    assets: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)  # storage keys: points, mesh, splat…
    dimension_report: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    scale_source: Mapped[str | None] = mapped_column(String(32))
    scale_factor: Mapped[float] = mapped_column(Float, default=1.0)
    parent_twin_id: Mapped[str | None] = mapped_column(ForeignKey("twins.id", ondelete="SET NULL"))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    space: Mapped[Space] = relationship(back_populates="twins")


class TwinObject(Base, TimestampMixin):
    """A detected (or review-added) object of a scanned twin, with its review state (DT-FR-12…15)."""

    __tablename__ = "twin_objects"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    twin_id: Mapped[str] = mapped_column(ForeignKey("twins.id", ondelete="CASCADE"), index=True)
    object_key: Mapped[str] = mapped_column(String(64))  # id used in the layout JSON
    category: Mapped[str] = mapped_column(String(64))
    library_id: Mapped[str | None] = mapped_column(String(100))
    label: Mapped[str | None] = mapped_column(String(200))
    pose: Mapped[dict[str, Any]] = mapped_column(JSONType)  # {x, y, z, rotation, level}
    size: Mapped[list[float]] = mapped_column(JSONType)     # [w, d, h]
    shape: Mapped[str] = mapped_column(String(16), default="box")
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    size_confidence: Mapped[float] = mapped_column(Float, default=0.0)
    source: Mapped[str] = mapped_column(String(16), default="detected")  # detected|drawn
    status: Mapped[str] = mapped_column(String(16), default="pending")   # pending|confirmed|corrected|rejected
    detection: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)  # original prediction, views, points
    crops: Mapped[list[str]] = mapped_column(JSONType, default=list)
    reviewed_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TrainingSample(Base, TimestampMixin):
    """A reviewer correction kept as training data (DT-FR-15)."""

    __tablename__ = "training_samples"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    twin_id: Mapped[str | None] = mapped_column(ForeignKey("twins.id", ondelete="SET NULL"))
    twin_object_id: Mapped[str | None] = mapped_column(ForeignKey("twin_objects.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String(32))  # class|size|pose|rejection|addition|dimension
    before: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    after: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    crops: Mapped[list[str]] = mapped_column(JSONType, default=list)
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


# --------------------------------------------------------------------------------------------------- options
class Option(Base, TimestampMixin):
    __tablename__ = "options"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    twin_id: Mapped[str] = mapped_column(ForeignKey("twins.id", ondelete="CASCADE"), index=True)
    space_id: Mapped[str] = mapped_column(ForeignKey("spaces.id", ondelete="CASCADE"), index=True)
    parent_option_id: Mapped[str | None] = mapped_column(ForeignKey("options.id", ondelete="SET NULL"))
    name: Mapped[str] = mapped_column(String(200))
    notes: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), default="draft")  # draft|proposed|approved|rejected|archived
    is_baseline: Mapped[bool] = mapped_column(Boolean, default=False)
    is_temporary: Mapped[bool] = mapped_column(Boolean, default=False)  # created by natural-language what-if
    layout: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    version: Mapped[int] = mapped_column(Integer, default=1)
    metrics: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    metrics_version: Mapped[int | None] = mapped_column(Integer)
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class OptionVersion(Base):
    __tablename__ = "option_versions"
    __table_args__ = (UniqueConstraint("option_id", "version"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    option_id: Mapped[str] = mapped_column(ForeignKey("options.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    layout: Mapped[dict[str, Any]] = mapped_column(JSONType)
    message: Mapped[str | None] = mapped_column(String(500))
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Comment(Base, TimestampMixin):
    __tablename__ = "comments"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    option_id: Mapped[str] = mapped_column(ForeignKey("options.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    guest_name: Mapped[str | None] = mapped_column(String(120))
    share_link_id: Mapped[str | None] = mapped_column(ForeignKey("share_links.id", ondelete="SET NULL"))
    body: Mapped[str] = mapped_column(Text)
    anchor: Mapped[dict[str, Any] | None] = mapped_column(JSONType)  # {x, y} or {object_id}
    resolved: Mapped[bool] = mapped_column(Boolean, default=False)


class Vote(Base, TimestampMixin):
    __tablename__ = "votes"
    __table_args__ = (UniqueConstraint("option_id", "user_id"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    option_id: Mapped[str] = mapped_column(ForeignKey("options.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    value: Mapped[int] = mapped_column(Integer)


class OptionDecision(Base):
    __tablename__ = "option_decisions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    option_id: Mapped[str] = mapped_column(ForeignKey("options.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    decision: Mapped[str] = mapped_column(String(32))  # approved|rejected|changes_requested
    note: Mapped[str | None] = mapped_column(Text)
    option_version: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Measurement(Base, TimestampMixin):
    __tablename__ = "measurements"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    twin_id: Mapped[str] = mapped_column(ForeignKey("twins.id", ondelete="CASCADE"), index=True)
    option_id: Mapped[str | None] = mapped_column(ForeignKey("options.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # distance|area|clearance|height
    points: Mapped[list[list[float]]] = mapped_column(JSONType)
    value: Mapped[float] = mapped_column(Float)
    label: Mapped[str | None] = mapped_column(String(200))
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


# --------------------------------------------------------------------------------------------------- simulation
class Scenario(Base, TimestampMixin):
    __tablename__ = "scenarios"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    space_id: Mapped[str] = mapped_column(ForeignKey("spaces.id", ondelete="CASCADE"), index=True)
    option_id: Mapped[str] = mapped_column(ForeignKey("options.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    template: Mapped[str] = mapped_column(String(64))
    config: Mapped[dict[str, Any]] = mapped_column(JSONType)
    baseline_scenario_id: Mapped[str | None] = mapped_column(ForeignKey("scenarios.id", ondelete="SET NULL"))
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class SimulationRun(Base, TimestampMixin):
    __tablename__ = "simulation_runs"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    scenario_id: Mapped[str] = mapped_column(ForeignKey("scenarios.id", ondelete="CASCADE"), index=True)
    option_id: Mapped[str] = mapped_column(ForeignKey("options.id", ondelete="CASCADE"))
    option_version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(32), default="queued")
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    seeds: Mapped[int] = mapped_column(Integer, default=10)
    config: Mapped[dict[str, Any]] = mapped_column(JSONType)
    results: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    calibration: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    summary: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    job_id: Mapped[str | None] = mapped_column(String(32))
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# --------------------------------------------------------------------------------------------------- sharing
class ShareLink(Base, TimestampMixin):
    __tablename__ = "share_links"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    space_id: Mapped[str] = mapped_column(ForeignKey("spaces.id", ondelete="CASCADE"), index=True)
    twin_id: Mapped[str | None] = mapped_column(ForeignKey("twins.id", ondelete="CASCADE"))
    option_ids: Mapped[list[str]] = mapped_column(JSONType, default=list)
    token_hash: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    token_hint: Mapped[str] = mapped_column(String(12))
    permission: Mapped[str] = mapped_column(String(16), default="view")  # view|comment
    label: Mapped[str | None] = mapped_column(String(200))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    access_count: Mapped[int] = mapped_column(Integer, default=0)
    last_access_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = (Index("ix_audit_org_time", "org_id", "created_at"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    org_id: Mapped[str | None] = mapped_column(String(32), index=True)
    user_id: Mapped[str | None] = mapped_column(String(32))
    actor: Mapped[str | None] = mapped_column(String(254))
    action: Mapped[str] = mapped_column(String(64), index=True)
    target_type: Mapped[str | None] = mapped_column(String(32))
    target_id: Mapped[str | None] = mapped_column(String(64))
    space_id: Mapped[str | None] = mapped_column(String(32), index=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    ip: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# --------------------------------------------------------------------------------------------------- jobs
class Job(Base, TimestampMixin):
    __tablename__ = "jobs"
    __table_args__ = (Index("ix_jobs_poll", "status", "resource", "priority", "created_at"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    kind: Mapped[str] = mapped_column(String(64), index=True)
    resource: Mapped[str] = mapped_column(String(16), default="cpu")  # cpu|gpu
    payload: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="queued")  # queued|running|done|failed|cancelled
    priority: Mapped[int] = mapped_column(Integer, default=100)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=2)
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    stage: Mapped[str | None] = mapped_column(String(64))
    message: Mapped[str | None] = mapped_column(String(500))
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    error: Mapped[str | None] = mapped_column(Text)
    locked_by: Mapped[str | None] = mapped_column(String(100))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    org_id: Mapped[str | None] = mapped_column(String(32), index=True)
    space_id: Mapped[str | None] = mapped_column(String(32), index=True)


# --------------------------------------------------------------------------------------------------- live layer
class Camera(Base, TimestampMixin):
    __tablename__ = "cameras"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    space_id: Mapped[str] = mapped_column(ForeignKey("spaces.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    source: Mapped[str] = mapped_column(String(16), default="prd1")  # prd1|rtsp
    external_id: Mapped[str | None] = mapped_column(String(100), index=True)  # PRD 1 camera id
    rtsp_url: Mapped[str | None] = mapped_column(String(1000))
    level_id: Mapped[str] = mapped_column(String(32), default="L0")
    image_size: Mapped[list[int] | None] = mapped_column(JSONType)
    calibration: Mapped[dict[str, Any] | None] = mapped_column(JSONType)  # homography image→floor, pose, method
    status: Mapped[str] = mapped_column(String(32), default="uncalibrated")


class TrackPoint(Base):
    """Fused, anonymous floor positions (replay, heatmaps, routes, demand history)."""

    __tablename__ = "track_points"
    __table_args__ = (Index("ix_track_space_time", "space_id", "t"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    space_id: Mapped[str] = mapped_column(String(32))
    t: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    track_id: Mapped[str] = mapped_column(String(48))
    x: Mapped[float] = mapped_column(Float)
    y: Mapped[float] = mapped_column(Float)
    level_id: Mapped[str] = mapped_column(String(32), default="L0")
    role: Mapped[str] = mapped_column(String(16), default="customer")
    cameras: Mapped[int] = mapped_column(Integer, default=1)


class LiveAlert(Base):
    __tablename__ = "live_alerts"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    space_id: Mapped[str] = mapped_column(String(32), index=True)
    t: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    kind: Mapped[str] = mapped_column(String(64))
    message: Mapped[str] = mapped_column(String(500))
    severity: Mapped[str] = mapped_column(String(16), default="info")
    x: Mapped[float | None] = mapped_column(Float)
    y: Mapped[float | None] = mapped_column(Float)
    level_id: Mapped[str] = mapped_column(String(32), default="L0")
    camera_id: Mapped[str | None] = mapped_column(String(32))
    external_id: Mapped[str | None] = mapped_column(String(100))
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class FloorPlanImport(Base, TimestampMixin):
    __tablename__ = "floorplan_imports"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    space_id: Mapped[str] = mapped_column(ForeignKey("spaces.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(8))  # png|jpg|pdf|dxf
    file_key: Mapped[str] = mapped_column(String(500))
    image_key: Mapped[str | None] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(32), default="processing")
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    error: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class Asset(Base, TimestampMixin):
    """Imported 3D assets / custom library items per organisation (DT-FR-33 custom objects, DT-FR-38)."""

    __tablename__ = "assets"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    category: Mapped[str] = mapped_column(String(64), default="other")
    space_types: Mapped[list[str]] = mapped_column(JSONType, default=list)
    size: Mapped[list[float]] = mapped_column(JSONType)
    shape: Mapped[str] = mapped_column(String(16), default="box")
    seats: Mapped[int] = mapped_column(Integer, default=0)
    color: Mapped[str] = mapped_column(String(16), default="#b0bec5")
    model_key: Mapped[str | None] = mapped_column(String(500))  # glb in storage
    source: Mapped[str] = mapped_column(String(16), default="dimensions")  # dimensions|gltf|obj|photos
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class CameraStream(Base, TimestampMixin):
    """Server-side stream of a camera (source rtsp|file|browser): people detection published to the live hub."""

    __tablename__ = "camera_streams"
    camera_id: Mapped[str] = mapped_column(String(32), ForeignKey("cameras.id", ondelete="CASCADE"), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    file_key: Mapped[str | None] = mapped_column(String(500), nullable=True)  # storage key for source=file
    # fps_target, conf_threshold, default_role, privacy_blur, loop, max_people, roi (see live/streams.py)
    settings: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
