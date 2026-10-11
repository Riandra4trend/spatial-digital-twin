"""Optional Temporal orchestration (PRD: "Temporal … GPU job queue").

Each DB job is executed by a ``RunJob`` workflow whose single activity calls the same handler as the polling
worker, so retries/timeouts come from Temporal while the ``jobs`` table keeps status for the UI. GPU and CPU
jobs use separate task queues (``<queue>-gpu`` / ``<queue>-cpu``) so a GPU box only pulls GPU work.

Requires ``pip install temporalio`` and ``SDT_JOB_BACKEND=temporal``.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from ..config import get_settings

log = logging.getLogger("sdt.temporal")

try:  # pragma: no cover - optional dependency
    from temporalio import activity, workflow
    from temporalio.client import Client
    from temporalio.common import RetryPolicy
    from temporalio.worker import Worker as TemporalWorker

    HAVE_TEMPORAL = True
except ImportError:  # pragma: no cover
    HAVE_TEMPORAL = False


def _require() -> None:
    if not HAVE_TEMPORAL:
        raise RuntimeError("SDT_JOB_BACKEND=temporal needs the 'temporalio' package (pip install temporalio)")


def _queue(resource: str) -> str:
    return f"{get_settings().temporal_task_queue}-{resource}"


if HAVE_TEMPORAL:  # pragma: no cover - exercised only with a Temporal server

    @activity.defn(name="run_sdt_job")
    async def run_sdt_job(job_id: str) -> str:
        from .queue import claim_specific, execute

        loop = asyncio.get_running_loop()

        def _run() -> str:
            if not claim_specific(job_id, worker_id=f"temporal:{activity.info().workflow_id}"):
                return "skipped"
            return execute(job_id)

        fut = loop.run_in_executor(None, _run)
        while not fut.done():
            activity.heartbeat(job_id)
            await asyncio.sleep(10)
        status = await fut
        if status == "queued":  # handler asked for a retry
            raise RuntimeError(f"job {job_id} requested retry")
        return status

    @workflow.defn(name="RunJob")
    class RunJobWorkflow:
        @workflow.run
        async def run(self, job_id: str) -> str:
            return await workflow.execute_activity(
                "run_sdt_job", job_id,
                start_to_close_timeout=timedelta(hours=4), heartbeat_timeout=timedelta(minutes=3),
                retry_policy=RetryPolicy(maximum_attempts=2, initial_interval=timedelta(seconds=30)),
            )


async def _client():  # pragma: no cover
    s = get_settings()
    return await Client.connect(s.temporal_host, namespace=s.temporal_namespace)


def start_job_workflow(job_id: str, resource: str) -> None:  # pragma: no cover
    _require()

    async def _start() -> None:
        client = await _client()
        await client.start_workflow("RunJob", job_id, id=f"sdt-job-{job_id}", task_queue=_queue(resource))

    try:
        asyncio.get_running_loop()
        asyncio.ensure_future(_start())
    except RuntimeError:
        asyncio.run(_start())


def run_temporal_worker(resources: list[str]) -> None:  # pragma: no cover
    _require()

    async def _main() -> None:
        client = await _client()
        workers = [TemporalWorker(client, task_queue=_queue(r), workflows=[RunJobWorkflow], activities=[run_sdt_job])
                   for r in resources]
        log.info("temporal workers on %s", [_queue(r) for r in resources])
        await asyncio.gather(*(w.run() for w in workers))

    asyncio.run(_main())
