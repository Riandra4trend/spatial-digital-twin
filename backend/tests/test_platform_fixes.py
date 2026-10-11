"""Platform fixes: job registry resolves, UTC datetimes in API output, subst-safe data_dir, schema top-up, sim org."""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, select, text

from app.config import Settings
from app.db import Base, SessionLocal, _add_missing_columns
from app.jobs import queue
from app.models import Job, SimulationRun
from app.schemas.api import ORM, UserOut


def test_every_job_handler_and_failure_hook_resolves():
    """Handlers are imported lazily when a job runs, so a typo only shows up in production: resolve them all."""
    for kind, target in {**queue.HANDLERS, **{f"hook:{k}": v for k, v in queue.FAILURE_HOOKS.items()}}.items():
        fn = queue._resolve(target)
        assert callable(fn), f"{kind} -> {target} is not callable"
    assert set(queue.FAILURE_HOOKS) <= set(queue.HANDLERS)
    assert set(queue.GPU_KINDS) <= set(queue.HANDLERS)
    assert "report.render" not in queue.HANDLERS  # the PDF report renders synchronously (api/options.py)


def test_orm_datetimes_are_serialised_as_utc():
    naive = datetime(2026, 10, 6, 15, 14, 56, 77133)
    out = UserOut.model_validate({"id": "u", "org_id": "o", "email": "a@b.c", "name": "A", "role": "viewer",
                                  "is_active": True, "created_at": naive, "last_login_at": None})
    assert out.created_at.tzinfo is not None
    assert out.model_dump(mode="json")["created_at"] == "2026-10-06T15:14:56.077133Z"
    aware = datetime(2026, 10, 6, 22, 0, tzinfo=timezone.utc).astimezone()
    out = UserOut.model_validate({"id": "u", "org_id": "o", "email": "a@b.c", "name": "A", "role": "viewer",
                                  "is_active": True, "created_at": aware})
    assert out.created_at == aware  # zone-aware values are kept as they are

    class Probe(ORM):  # every ORM-based output model inherits the rule, including dicts of datetimes
        period: dict[str, datetime] | None = None

    assert Probe(period={"start": naive}).model_dump(mode="json")["period"]["start"].endswith("Z")


def test_api_timestamps_carry_a_zone(client, headers, space):
    """SQLite drops the zone of DateTime(timezone=True): the API must still say it is UTC (no "7 h ago")."""
    r = client.get(f"/api/v1/spaces/{space['id']}", headers=headers["manager"])
    assert r.status_code == 200
    stamp = r.json()["created_at"]
    assert stamp.endswith("Z") or stamp.endswith("+00:00"), stamp
    parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    assert abs((datetime.now(timezone.utc) - parsed).total_seconds()) < 3600


def test_data_dir_is_absolute_but_not_resolved(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    s = Settings(data_dir=Path("./a/../data"), samples_local_tum=None)
    assert s.data_dir == tmp_path / "data"
    assert s.samples_dir is None
    s = Settings(data_dir=Path("~") / "sdt-x", samples_dir=Path("cache"))
    assert s.data_dir == Path(os.path.expanduser("~")) / "sdt-x"
    assert s.samples_dir == tmp_path / "cache"


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are a Windows feature")
def test_data_dir_does_not_follow_junctions(tmp_path):
    """``subst`` drives and junctions must stay as given (resolving them made storage keys exceed MAX_PATH)."""
    import _winapi

    target = tmp_path / "physical" / "deep" / "folder"
    target.mkdir(parents=True)
    link = tmp_path / "short"
    _winapi.CreateJunction(str(target), str(link))
    try:
        assert Settings(data_dir=link).data_dir == link
    finally:
        os.rmdir(link)


def test_add_missing_columns_tops_up_nullable_columns(tmp_path, caplog):
    from app import models  # noqa: F401 - register every table

    eng = create_engine(f"sqlite:///{(tmp_path / 'old.db').as_posix()}")
    try:
        Base.metadata.create_all(eng)
        with eng.begin() as conn:  # an older database: one nullable and one NOT NULL column are missing
            conn.execute(text("ALTER TABLE spaces DROP COLUMN address"))
            conn.execute(text("ALTER TABLE spaces DROP COLUMN timezone"))
        assert _add_missing_columns(eng) == ["spaces.address"]
        cols = {c["name"] for c in inspect(eng).get_columns("spaces")}
        assert "address" in cols and "timezone" not in cols
        assert "spaces.timezone" in caplog.text  # NOT NULL needs a real migration: reported, not guessed
        assert _add_missing_columns(eng) == []
    finally:
        eng.dispose()


def test_simulation_jobs_belong_to_the_space_org(client, headers, cafe_twin):
    h = headers["planner"]
    sid, oid = cafe_twin["space"]["id"], cafe_twin["baseline"]["id"]
    sc = client.post(f"/api/v1/spaces/{sid}/scenarios", json={
        "name": "Org check", "option_id": oid, "template": "cafe_service", "config": {"seeds": 1, "duration_min": 30}},
        headers=h).json()
    run = client.post(f"/api/v1/scenarios/{sc['id']}/runs", json={}, headers=h).json()
    with SessionLocal() as db:
        job_id = db.get(SimulationRun, run["id"]).job_id
        assert job_id, "the run must record its job (cancel and progress use it)"
        job = db.get(Job, job_id)
        org_id = db.execute(text("SELECT org_id FROM spaces WHERE id = :s"), {"s": sid}).scalar_one()
        assert job.kind == "sim.run" and job.org_id == org_id and job.space_id == sid
    # the job is listed for its organisation and hidden from others
    listed = client.get("/api/v1/jobs", params={"space_id": sid}, headers=headers["manager"]).json()
    assert job_id in {j["id"] for j in listed}
    assert client.get(f"/api/v1/jobs/{job_id}", headers=headers["outsider"]).status_code == 404
    # cancelling the run cancels its queued job (keeps other tests' drain_jobs() short, too)
    assert client.post(f"/api/v1/runs/{run['id']}/cancel", headers=h).json()["status"] == "cancelled"
    with SessionLocal() as db:
        assert db.scalar(select(Job.status).where(Job.id == job_id)) == "cancelled"
