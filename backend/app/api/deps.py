from __future__ import annotations

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from ..models import Camera, Option, Scan, Scenario, SimulationRun, Space, Twin
from ..security import Principal, check_option_visible, check_space


def space_or_404(db: Session, principal: Principal, space_id: str) -> Space:
    return check_space(principal, db.get(Space, space_id))


def twin_or_404(db: Session, principal: Principal, twin_id: str) -> Twin:
    twin = db.get(Twin, twin_id)
    if twin is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "twin not found")
    space_or_404(db, principal, twin.space_id)
    if principal.share is not None and principal.share.twin_id and principal.share.twin_id != twin.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "twin not found")
    return twin


def option_or_404(db: Session, principal: Principal, option_id: str) -> Option:
    opt = db.get(Option, option_id)
    if opt is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "option not found")
    space_or_404(db, principal, opt.space_id)
    check_option_visible(principal, opt.id)
    return opt


def scan_or_404(db: Session, principal: Principal, scan_id: str) -> Scan:
    scan = db.get(Scan, scan_id)
    if scan is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "scan not found")
    space_or_404(db, principal, scan.space_id)
    if principal.share is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "scan not found")
    return scan


def scenario_or_404(db: Session, principal: Principal, scenario_id: str) -> Scenario:
    sc = db.get(Scenario, scenario_id)
    if sc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "scenario not found")
    space_or_404(db, principal, sc.space_id)
    if principal.share is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "scenario not found")
    return sc


def camera_or_404(db: Session, principal: Principal, camera_id: str) -> Camera:
    """The camera if it is in a space the principal can see (another organisation's camera is a 404)."""
    cam = db.get(Camera, camera_id)
    if cam is None or principal.share is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "camera not found")
    try:
        space_or_404(db, principal, cam.space_id)
    except HTTPException:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "camera not found") from None
    return cam


def run_or_404(db: Session, principal: Principal, run_id: str) -> SimulationRun:
    run = db.get(SimulationRun, run_id)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "run not found")
    scenario_or_404(db, principal, run.scenario_id)
    return run


def conflict(msg: str, **extra) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, {"message": msg, **extra})


def unprocessable(msg: str, **extra) -> HTTPException:
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, {"message": msg, **extra})
