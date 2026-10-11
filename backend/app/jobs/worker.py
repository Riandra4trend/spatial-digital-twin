"""Job worker: ``python -m app.jobs.worker --resources gpu`` (GPU box) or ``--resources cpu`` (CPU workers).

In development the API process starts an embedded worker thread (``SDT_EMBEDDED_WORKER=true``).
"""
from __future__ import annotations

import argparse
import logging
import os
import socket
import threading
import time

from ..config import get_settings
from ..db import init_db
from .queue import claim, execute, requeue_stale

log = logging.getLogger("sdt.worker")


class Worker:
    def __init__(self, resources: list[str], poll_interval: float | None = None, name: str | None = None) -> None:
        self.resources = resources
        self.poll = poll_interval or get_settings().job_poll_interval_s
        self.id = name or f"{socket.gethostname()}:{os.getpid()}:{threading.get_ident() % 10000}"
        self.stop_event = threading.Event()
        self._last_stale_check = 0.0

    def run_once(self) -> bool:
        if time.monotonic() - self._last_stale_check > 60:
            self._last_stale_check = time.monotonic()
            try:
                requeue_stale()
            except Exception:  # pragma: no cover - database hiccup
                log.exception("stale check failed")
        job_id = claim(self.id, self.resources)
        if job_id is None:
            return False
        log.info("worker %s running job %s", self.id, job_id)
        status = execute(job_id)
        log.info("job %s finished: %s", job_id, status)
        return True

    def run_forever(self) -> None:
        log.info("worker %s started for %s", self.id, self.resources)
        while not self.stop_event.is_set():
            try:
                busy = self.run_once()
            except Exception:  # pragma: no cover - keep the loop alive
                log.exception("worker loop error")
                busy = False
            if not busy:
                self.stop_event.wait(self.poll)

    def start_thread(self) -> threading.Thread:
        t = threading.Thread(target=self.run_forever, name=f"sdt-worker-{'-'.join(self.resources)}", daemon=True)
        t.start()
        return t

    def stop(self) -> None:
        self.stop_event.set()


def drain(resources: list[str] | None = None, max_jobs: int = 100) -> int:
    """Run queued jobs synchronously until none are left (tests and CLI)."""
    w = Worker(resources or ["cpu", "gpu"], name="drain")
    n = 0
    while n < max_jobs and w.run_once():
        n += 1
    return n


def main() -> None:  # pragma: no cover - CLI
    ap = argparse.ArgumentParser(description="Spatial Digital Twin job worker")
    ap.add_argument("--resources", default="cpu,gpu", help="comma separated: cpu,gpu")
    ap.add_argument("--temporal", action="store_true", help="run as a Temporal worker instead of polling the DB")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    get_settings().validate_for_runtime()
    init_db()
    resources = [r.strip() for r in args.resources.split(",") if r.strip()]
    if args.temporal or get_settings().job_backend == "temporal":
        from .temporal_backend import run_temporal_worker

        run_temporal_worker(resources)
        return
    Worker(resources).run_forever()


if __name__ == "__main__":  # pragma: no cover
    main()
