"""Demo data: ``python -m app.seed`` creates an organisation, users for every role, one space per space type
with an as-built twin, a few options and a simulation scenario, plus a live-ingest API key."""
from __future__ import annotations

import argparse
import math

from sqlalchemy import select

from .db import SessionLocal, init_db
from .demo_layouts import DEMO_LAYOUTS, place
from .library.catalog import get_item
from .models import ApiKey, Camera, Organization, Scenario, Space, User
from .schemas.layout import Layout
from .security import hash_password, new_api_key
from .services.options import create_option
from .services.twins import create_manual_twin

DEMO_ORG = "Demo Hospitality Group"
PASSWORD = "demo12345"
USERS = [
    ("admin@demo.local", "Ayu Admin", "admin"), ("manager@demo.local", "Budi Manager", "manager"),
    ("planner@demo.local", "Citra Planner", "planner"), ("designer@demo.local", "Dewi Designer", "designer"),
    ("tech@demo.local", "Eko Technician", "technician"), ("approver@demo.local", "Fajar Approver", "approver"),
    ("viewer@demo.local", "Gita Viewer", "viewer"),
]
SPACES = [
    ("Kopi Senja – Kemang", "cafe", "Jl. Kemang Raya 10, Jakarta Selatan", "cafe_service"),
    ("Grand Ballroom – Hotel Nusantara", "event", "Jl. M.H. Thamrin 1, Jakarta Pusat", "event_arrival"),
    ("Mini Market – Bintaro", "retail", "Bintaro Sektor 7, Tangerang Selatan", "retail_checkout"),
    ("Cikarang Distribution Center", "warehouse", "Kawasan Industri Jababeka, Cikarang", "warehouse_picking"),
    ("Studio Office – SCBD", "office", "SCBD Lot 8, Jakarta Selatan", None),
]


def _cafe_option_b(layout: Layout) -> Layout:
    """Option B: replace the right-hand 4-tops with two banquette booths and a bar ledge."""
    objs = [o for o in layout.objects if not (o.category == "table" and o.position[0] > 11)]
    objs += [place("cafe.booth_4", 12.6, 2.2, rotation=-math.pi / 2), place("cafe.booth_4", 12.6, 4.4, rotation=-math.pi / 2)]
    return layout.model_copy(update={"objects": objs})


def _event_option_b(layout: Layout) -> Layout:
    """Option B: banquet tables for 8 in long rows instead of rounds."""
    item = get_item("event.banquet_8")
    objs = [o for o in layout.objects if o.category != "table"]
    n = 0
    for x in (3.2, 7.3, 22.7, 26.8):
        for y in (3.0, 6.0, 9.0, 12.0, 15.0):
            if x in (3.2, 26.8) and y == 15.0:
                continue
            n += 1
            objs.append(place(item.id, x, y, label=f"Banquet {n}"))
    return layout.model_copy(update={"objects": objs})


def seed(reset: bool = False) -> dict:
    init_db()
    with SessionLocal() as db:
        org = db.scalar(select(Organization).where(Organization.name == DEMO_ORG))
        if org is not None and not reset:
            return {"status": "exists", "org_id": org.id}
        org = Organization(name=DEMO_ORG)
        db.add(org)
        db.flush()
        users = {}
        for email, name, role in USERS:
            u = db.scalar(select(User).where(User.email == email))
            if u is None:
                u = User(org_id=org.id, email=email, name=name, role=role, password_hash=hash_password(PASSWORD))
                db.add(u)
            users[role] = u
        db.flush()
        admin = users["admin"]
        created = []
        for (name, stype, address, template) in SPACES:
            space = Space(org_id=org.id, name=name, type=stype, address=address, created_by=admin.id)
            db.add(space)
            db.flush()
            layout = DEMO_LAYOUTS[stype]()
            twin, baseline = create_manual_twin(db, space, layout, admin.id)
            if stype == "cafe":
                create_option(db, twin, "Option B – booths", _cafe_option_b(layout), admin.id, parent_id=baseline.id)
            if stype == "event":
                create_option(db, twin, "Option B – banquet rows", _event_option_b(layout), admin.id,
                              parent_id=baseline.id)
            if template:
                try:
                    from .services.simulation import build_config

                    db.add(Scenario(space_id=space.id, option_id=baseline.id, name="Saturday peak", template=template,
                                    config=build_config(template, {}), created_by=admin.id))
                except Exception as e:  # simulation engine not installed / template missing
                    print(f"  (scenario skipped for {name}: {e})")
            if stype == "cafe":
                db.add(Camera(space_id=space.id, name="Counter cam", source="prd1", external_id="cam-counter",
                              image_size=[1920, 1080]))
                db.add(Camera(space_id=space.id, name="Seating cam", source="prd1", external_id="cam-seating",
                              image_size=[1920, 1080]))
            created.append((space.id, name))
        full, prefix, secret_hash = new_api_key()
        db.add(ApiKey(org_id=org.id, name="PRD 1 live ingest (demo)", prefix=prefix, secret_hash=secret_hash,
                      scopes=["live:ingest", "read", "zones:sync"], created_by=admin.id))
        db.commit()
        return {"status": "created", "org_id": org.id, "spaces": created, "ingest_api_key": full,
                "login": [f"{e} / {PASSWORD} ({r})" for e, _, r in USERS]}


def main() -> None:  # pragma: no cover
    ap = argparse.ArgumentParser()
    ap.add_argument("--reset", action="store_true", help="create a second demo organisation even if one exists")
    res = seed(reset=ap.parse_args().reset)
    for k, v in res.items():
        if isinstance(v, list):
            print(f"{k}:")
            for item in v:
                print(f"  - {item}")
        else:
            print(f"{k}: {v}")


if __name__ == "__main__":  # pragma: no cover
    main()
