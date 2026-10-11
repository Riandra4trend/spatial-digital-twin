"""Schemas of camera streams: CCTV/IP URLs, looped video files (virtual CCTV) and browser devices."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

StreamState = Literal["idle", "connecting", "running", "error", "stopped", "waiting_device"]
Role = Literal["customer", "employee", "unknown"]
CameraSource = Literal["prd1", "rtsp", "file", "browser"]
_Px = Annotated[int, Field(ge=16, le=16384)]
ImageSize = tuple[_Px, _Px]  # [width, height] in pixels


class CameraSettings(BaseModel):
    """Stream settings. Every field is optional; unset fields keep their stored value or the default
    (``fps_target`` 4, ``conf_threshold`` 0.45, ``default_role`` customer, ``privacy_blur`` true, ``loop`` true,
    ``max_people`` 200, ``roi`` null)."""

    model_config = ConfigDict(extra="forbid")

    fps_target: float | None = Field(default=None, ge=1, le=10)            # detections per second
    conf_threshold: float | None = Field(default=None, ge=0.05, le=0.95)   # person score threshold
    default_role: Role | None = None          # role outside staff zones (service, kitchen, bar…)
    privacy_blur: bool | None = None          # blur faces/heads in live previews
    loop: bool | None = None                  # file cameras: restart at the end
    max_people: int | None = Field(default=None, ge=1, le=500)
    roi: list[tuple[float, float]] | None = Field(default=None, min_length=3, max_length=64)  # image polygon


class StreamStatus(BaseModel):
    enabled: bool
    state: StreamState
    fps: float | None = None
    detect_ms: float | None = None
    people: int = 0
    last_frame_at: str | None = None          # ISO 8601 UTC ("…Z")
    last_error: str | None = None
    frame_size: list[int] | None = None
    latency_ms: float | None = None
    detector: str | None = None
    has_file: bool = False
    settings: dict = Field(default_factory=dict)
    device: str | None = None                 # browser cameras: what the device said in its hello


class StreamOut(StreamStatus):
    camera_id: str
    preview_url: str                          # relative, signed, multipart/x-mixed-replace JPEG stream
    snapshot_url: str                         # relative, signed, latest annotated JPEG


class CameraTestOut(BaseModel):
    ok: bool
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    ms: int = 0
    snapshot: str | None = None               # data:image/jpeg;base64,… (blurred, ≤ 960 px)
    error: str | None = None


class StillOut(BaseModel):
    url: str                                  # relative, signed
    width: int
    height: int


class PairingOut(BaseModel):
    token: str
    path: str                                 # /device/{camera_id}?pair=<token>
    expires_at: str


class LanOut(BaseModel):
    hosts: list[str]
    api_port: int | None
    https_hint: str
