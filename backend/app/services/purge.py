"""Deleting client data on request (privacy: scans are the client's data and deletable)."""
from __future__ import annotations

import shutil
from datetime import datetime, timezone

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Camera, CameraStream, Scan, Space, TrackPoint, Twin
from ..storage import get_storage


def purge_scan_data(db: Session, scan: Scan, commit: bool = True) -> int:
    """Remove raw video, poses, depth and stored frames of one scan. Derived twin geometry is kept."""
    store = get_storage()
    n = store.delete_prefix(f"scans/{scan.id}")
    shutil.rmtree(get_settings().data_dir / "staging" / "scans" / scan.id, ignore_errors=True)
    scan.data_deleted_at = datetime.now(timezone.utc)
    scan.files = [{**f, "key": None} for f in (scan.files or [])]
    if scan.status in ("uploading", "queued"):
        scan.status = "cancelled"
    if commit:
        db.commit()
    return n


def purge_twin_assets(db: Session, twin: Twin, commit: bool = True) -> int:
    n = get_storage().delete_prefix(f"twins/{twin.id}")
    twin.assets = {}
    if commit:
        db.commit()
    return n


def purge_camera_data(camera_id: str) -> int:
    """Remove a camera's stored files (looped video, calibration still) and any staged upload."""
    n = get_storage().delete_prefix(f"cameras/{camera_id}")
    shutil.rmtree(get_settings().data_dir / "staging" / "cameras" / camera_id, ignore_errors=True)
    return n


def purge_space_data(db: Session, space: Space) -> int:
    n = 0
    for scan in db.scalars(select(Scan).where(Scan.space_id == space.id)):
        n += purge_scan_data(db, scan, commit=False)
    for twin in db.scalars(select(Twin).where(Twin.space_id == space.id)):
        n += purge_twin_assets(db, twin, commit=False)
    for cam in db.scalars(select(Camera).where(Camera.space_id == space.id)):
        n += purge_camera_data(cam.id)
        stream = db.get(CameraStream, cam.id)
        if stream is not None:
            stream.file_key, stream.enabled = None, False
    n += get_storage().delete_prefix(f"floorplans/{space.id}")
    db.execute(delete(TrackPoint).where(TrackPoint.space_id == space.id))
    db.commit()
    return n
