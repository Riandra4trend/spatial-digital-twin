"""Schemas of the real sample data gallery (``/samples``) and the optional model files (``/system/models``)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

SampleStatus = Literal["not_fetched", "fetched", "loading", "loaded", "failed"]


class SampleOut(BaseModel):
    id: str
    title: str
    kind: Literal["rgbd_scan", "video", "photos", "cctv"]
    description: str
    scan_kind: str | None                 # phone_capture | video_upload | photo_set; None for camera samples
    space_name: str | None                # the demo space the sample is loaded into (found or created by name)
    size_mb: float                        # total download, including files shared with other samples
    download_mb: float                    # still to download on this server (0 when cached or a local copy exists)
    licence: str
    licence_url: str
    attribution: str
    source_url: str
    recommended: bool = False
    # state in the caller's organisation
    status: SampleStatus
    progress: float | None = None         # of the running load job (0-1)
    stage: str | None = None              # download | prepare | create | finish
    message: str | None = None
    error: str | None = None              # why the last load failed
    job_id: str | None = None             # latest load job (poll GET /jobs/{id})
    space_id: str | None = None
    scan_id: str | None = None            # scan samples: open the Pipeline Lab at /scans/{scan_id}
    scan_status: str | None = None
    lab_verdict: str | None = None        # works | partial | failed
    camera_id: str | None = None          # camera samples
    camera_calibrated: bool | None = None
    twin_id: str | None = None            # the scan's twin, once processed
    published: bool | None = None


class SampleLoadIn(BaseModel):
    publish: bool = True  # after processing, confirm the detected furniture and publish the scanned twin


class ModelOut(BaseModel):
    id: str
    title: str
    purpose: str
    licence: str
    licence_url: str
    source_url: str
    attribution: str
    size_mb: float
    optional: bool
    installed: bool
    job_id: str | None = None             # latest download job (poll GET /jobs/{id})
    job_status: str | None = None
    progress: float | None = None
    error: str | None = None


class JobQueued(BaseModel):
    job_id: str
