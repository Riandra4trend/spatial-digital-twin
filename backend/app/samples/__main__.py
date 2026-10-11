"""``python -m app.samples list | fetch <id|all> | load <id|all> [--publish] [--wait]`` (run from ``backend/``).

* ``list``: every sample and model file, whether it is downloaded, and its state in the demo organisation.
* ``fetch``: download a sample (resumable, checksum-verified; ``SDT_SAMPLES_LOCAL_TUM`` stands in for the TUM files).
* ``load``: load a sample into the demo organisation (``--org``/``--user`` pick another one). Scans are queued for
  the server's worker; ``--wait`` processes them right here and prints the Pipeline Lab verdict and the ground-truth
  check. ``--publish`` publishes the scanned twin once processed (detected furniture confirmed).
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from typing import Any

from sqlalchemy import select

from ..config import get_settings
from ..db import SessionLocal, init_db
from ..models import Job, Organization, Scan, User
from . import catalog, fetch
from .load import SampleLoadError, load_sample, sample_states

TERMINAL = ("done", "failed", "cancelled")


def _say(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


class _Bar:
    """One progress line on stderr, rewritten in place."""

    def __init__(self, label: str) -> None:
        self.label, self.last = label, 0.0

    def __call__(self, value: float, stage: str, message: str | None = None) -> None:
        now = time.monotonic()
        if now - self.last < 0.25 and value < 1.0:
            return
        self.last = now
        sys.stderr.write(f"\r{self.label}: {value * 100:5.1f}%  {stage:<9} {(message or '')[:60]:<60}")
        sys.stderr.flush()

    def done(self) -> None:
        sys.stderr.write("\n")


def _org_and_user(org_ref: str | None, email: str | None) -> tuple[str, str | None]:
    from ..seed import DEMO_ORG

    with SessionLocal() as db:
        ref = org_ref or DEMO_ORG
        org = db.get(Organization, ref) or db.scalar(select(Organization).where(Organization.name == ref)
                                                      .order_by(Organization.created_at))
        if org is None:
            raise SampleLoadError(f"organisation '{ref}' not found (run `python -m app.seed` or pass --org)")
        if email:
            user = db.scalar(select(User).where(User.email == email.lower()))
            if user is None or user.org_id != org.id:
                raise SampleLoadError(f"user {email} is not in organisation '{org.name}'")
        else:
            users = list(db.scalars(select(User).where(User.org_id == org.id, User.is_active.is_(True))
                                    .order_by(User.created_at)))
            user = next((u for u in users if u.role == "admin"), None) or \
                next((u for u in users if u.role == "manager"), None)
        return org.id, user.id if user is not None else None


def _run_job(job_id: str | None, label: str) -> str | None:
    """Run a queued job in this process, or wait for the worker that already took it."""
    from ..jobs.queue import claim_specific, execute

    if not job_id:
        return None
    if claim_specific(job_id, f"cli:{os.getpid()}"):
        _say(f"{label}: running job {job_id} here")
        return execute(job_id)
    _say(f"{label}: job {job_id} is handled by another worker; waiting")
    while True:
        with SessionLocal() as db:
            job = db.get(Job, job_id)
            status = job.status if job is not None else "missing"
        if status in TERMINAL or status == "missing":
            return status
        time.sleep(2.0)


def _summary(scan_id: str) -> dict[str, Any]:
    with SessionLocal() as db:
        scan = db.get(Scan, scan_id)
        if scan is None:
            return {"scan_id": scan_id, "status": "missing"}
        q = scan.quality or {}
        lab = q.get("lab") if isinstance(q.get("lab"), dict) else {}
        verdict = lab.get("verdict") or {}
        return {"scan_id": scan.id, "status": scan.status, "error": scan.error, "twin_id": scan.twin_id,
                "verdict": {k: verdict.get(k) for k in ("level", "headline", "score", "reasons")} if verdict else None,
                "ground_truth": q.get("ground_truth"),
                "stages": [(s.get("name"), s.get("status"), s.get("summary")) for s in lab.get("stages") or []]}


def _ids(arg: str) -> list[str]:
    if arg == "all":
        return list(catalog.SAMPLES)
    catalog.get_sample(arg)  # KeyError for an unknown id
    return [arg]


def cmd_list(args: argparse.Namespace) -> int:
    states: dict[str, dict[str, Any]] = {}
    try:
        org_id, _ = _org_and_user(args.org, None)
        with SessionLocal() as db:
            states = {s["id"]: s for s in sample_states(db, org_id)}
    except SampleLoadError as e:
        _say(f"({e}; showing the downloads only)")
    print(f"{'sample':<20} {'kind':<9} {'MB':>7} {'files':<12} {'state':<10} title")
    for s in catalog.SAMPLES.values():
        st = fetch.sample_status(s.id)
        files = "local copy" if any(f["local_copy"] for f in st["files"]) else ("downloaded" if st["fetched"] else
                                                                                 f"{st['missing_bytes'] / 1e6:.0f} MB to get")
        state = states.get(s.id, {}).get("status", "-")
        print(f"{s.id:<20} {s.kind:<9} {catalog.download_size(s.id) / 1e6:7.1f} {files:<12} {state:<10} {s.title}")
    print()
    print(f"{'model':<40} {'MB':>7} installed")
    for m in catalog.MODELS.values():
        print(f"{m.id:<40} {m.file.size_mb:7.1f} {'yes' if fetch.model_path(m.id) else 'no'}")
    return 0


def cmd_fetch(args: argparse.Namespace) -> int:
    for sid in _ids(args.sample):
        bar = _Bar(sid)
        try:
            paths = fetch.fetch_sample(sid, progress=lambda d, t: bar(d / max(t or 1, 1), "download",
                                                                      f"{d / 1e6:.1f} MB"))
        finally:
            bar.done()
        print(json.dumps({"sample": sid, "files": {k: str(v) for k, v in paths.items()}}, indent=1))
    return 0


def cmd_load(args: argparse.Namespace) -> int:
    org_id, user_id = _org_and_user(args.org, args.user)
    results = []
    for sid in _ids(args.sample):
        bar = _Bar(sid)
        try:
            res = load_sample(sid, org_id, user_id, publish=args.publish, progress=bar)
        finally:
            bar.done()
        if args.wait and res.get("scan_id"):
            _run_job(res.get("scan_job_id"), f"{sid} processing")
            _run_job(res.get("finish_job_id"), f"{sid} finishing")
            res["result"] = _summary(res["scan_id"])
        elif res.get("scan_id"):
            _say(f"{sid}: scan {res['scan_id']} is queued; a running server processes it (or use --wait)")
        results.append(res)
    print(json.dumps(results, indent=1, default=str))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.samples", description=(__doc__ or "").split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    ls = sub.add_parser("list", help="samples, downloads, models and the demo organisation's state")
    ls.add_argument("--org", help="organisation id or name (default: the demo organisation)")
    f = sub.add_parser("fetch", help="download a sample (or all)")
    f.add_argument("sample", help="sample id or 'all'")
    ld = sub.add_parser("load", help="load a sample (or all) into the demo organisation")
    ld.add_argument("sample", help="sample id or 'all'")
    ld.add_argument("--publish", action="store_true", help="publish scanned twins once processed")
    ld.add_argument("--wait", action="store_true", help="process the scans here and print the results")
    ld.add_argument("--org", help="organisation id or name (default: the demo organisation)")
    ld.add_argument("--user", help="e-mail of the user the load acts for (default: the first admin)")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):  # titles have dashes a Windows code page may not encode: never crash
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    logging.basicConfig(level=logging.INFO if args.cmd != "list" else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    get_settings().validate_for_runtime()
    init_db()
    try:
        return {"list": cmd_list, "fetch": cmd_fetch, "load": cmd_load}[args.cmd](args)
    except (SampleLoadError, fetch.FetchError) as e:
        _say(f"error: {e}")
        return 1
    except KeyError as e:
        _say(f"error: {e.args[0] if e.args else e}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
