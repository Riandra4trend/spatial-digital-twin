"""Shared fixtures: an isolated database + data directory and a seeded organisation with one user per role."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="sdt-test-"))
os.environ.setdefault("SDT_ENV", "test")
os.environ["SDT_DATA_DIR"] = str(_TMP / "data")
# SDT_TEST_DATABASE_URL runs the suite against another database, e.g. an empty PostgreSQL database.
os.environ["SDT_DATABASE_URL"] = os.environ.get("SDT_TEST_DATABASE_URL") or f"sqlite:///{(_TMP / 'test.db').as_posix()}"
os.environ["SDT_EMBEDDED_WORKER"] = "false"
os.environ["SDT_GEMINI_API_KEY"] = ""
os.environ["SDT_SIM_MAX_WORKERS"] = "1"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.config import get_settings  # noqa: E402

get_settings.cache_clear()

from app.db import SessionLocal, init_db  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models import Organization, User  # noqa: E402
from app.security import hash_password  # noqa: E402

PASSWORD = "test-password-1"
ROLES = ("admin", "manager", "planner", "designer", "technician", "approver", "viewer")


@pytest.fixture(scope="session")
def client() -> TestClient:
    init_db()
    with SessionLocal() as db:
        org = Organization(name="Test org")
        db.add(org)
        db.flush()
        for role in ROLES:
            db.add(User(org_id=org.id, email=f"{role}@test.local", name=role.title(), role=role,
                        password_hash=hash_password(PASSWORD)))
        other = Organization(name="Other org")
        db.add(other)
        db.flush()
        db.add(User(org_id=other.id, email="outsider@test.local", name="Outsider", role="admin",
                    password_hash=hash_password(PASSWORD)))
        db.commit()
    with TestClient(create_app()) as c:
        yield c


def _login(client: TestClient, email: str) -> dict[str, str]:
    r = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture(scope="session")
def headers(client: TestClient) -> dict[str, dict[str, str]]:
    out = {role: _login(client, f"{role}@test.local") for role in ROLES}
    out["outsider"] = _login(client, "outsider@test.local")
    return out


@pytest.fixture()
def space(client: TestClient, headers) -> dict:
    r = client.post("/api/v1/spaces", json={"name": "Test café", "type": "cafe"}, headers=headers["manager"])
    assert r.status_code == 201, r.text
    return r.json()


@pytest.fixture()
def cafe_twin(client: TestClient, headers, space) -> dict:
    r = client.post(f"/api/v1/spaces/{space['id']}/twins", json={"from_demo": "cafe"}, headers=headers["planner"])
    assert r.status_code == 201, r.text
    twin = r.json()
    opts = client.get(f"/api/v1/twins/{twin['id']}/options", headers=headers["planner"]).json()
    return {"space": space, "twin": twin, "baseline": opts[0]}


def drain_jobs() -> int:
    from app.jobs.worker import drain

    return drain()
