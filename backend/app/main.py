"""Spatial Digital Twin API (PRD 2)."""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import func, select

from .api import auth, cameras, floorplans, live, misc, options, samples, scans, simulation, spaces, twins
from .config import get_settings
from .db import SessionLocal, init_db
from .jobs.worker import Worker
from .live.hub import hub
from .live.streams import streams
from .models import Organization, User
from .security import hash_password

log = logging.getLogger("sdt")
API = "/api/v1"


def _bootstrap_admin() -> None:
    s = get_settings()
    if not (s.bootstrap_admin_email and s.bootstrap_admin_password):
        return
    with SessionLocal() as db:
        if db.scalar(select(func.count(User.id))):
            return
        org = Organization(name="Default organisation")
        db.add(org)
        db.flush()
        db.add(User(org_id=org.id, email=s.bootstrap_admin_email.lower(), name="Administrator", role="admin",
                    password_hash=hash_password(s.bootstrap_admin_password)))
        db.commit()
        log.info("bootstrap admin %s created", s.bootstrap_admin_email)


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    s.validate_for_runtime()
    init_db()
    _bootstrap_admin()
    worker = None
    if s.embedded_worker and s.job_backend == "db" and s.env != "test":
        worker = Worker(s.worker_resources, name="embedded")
        worker.start_thread()
    hub.start()
    camera_streams = s.camera_streams == "embedded" and s.env != "test"
    if camera_streams:
        streams.start()  # CCTV/IP readers, looped video files (live/streams.py)
    try:
        yield
    finally:
        if worker is not None:
            worker.stop()
        if camera_streams:
            await asyncio.to_thread(streams.stop, 5.0)
        await hub.stop()


def create_app() -> FastAPI:
    s = get_settings()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    app = FastAPI(title="Spatial Digital Twin API", version="1.0.0", lifespan=lifespan,
                  docs_url="/api/docs", openapi_url="/api/openapi.json",
                  description="Video-to-3D twins, layout editing, options A/B/C, live layer and what-if simulation.")
    app.add_middleware(GZipMiddleware, minimum_size=2048)
    app.add_middleware(CORSMiddleware, allow_origins=s.cors_origins, allow_credentials=True, allow_methods=["*"],
                       allow_headers=["*"], expose_headers=["Content-Disposition", "X-Request-ID"])

    @app.middleware("http")
    async def _headers(request: Request, call_next):
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
        t0 = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:  # pragma: no cover - last-resort handler keeps details out of responses
            log.exception("unhandled error %s %s [%s]", request.method, request.url.path, rid)
            return JSONResponse({"detail": "internal error", "request_id": rid}, status_code=500)
        response.headers["X-Request-ID"] = rid
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        dt = (time.perf_counter() - t0) * 1000
        if dt > 2000:
            log.warning("slow request %s %s %.0f ms", request.method, request.url.path, dt)
        return response

    for r in (auth.router, spaces.router, scans.router, twins.router, options.router, simulation.router,
              live.router, cameras.router, floorplans.router, samples.router, misc.router):
        app.include_router(r, prefix=API)

    dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    if dist.is_dir():
        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str):
            if path.startswith("api/"):
                return JSONResponse({"detail": "Not Found"}, status_code=404)
            target = (dist / path).resolve()
            if path and target.is_file() and dist in target.parents:
                return FileResponse(target)
            return FileResponse(dist / "index.html")

    return app


app = create_app()
