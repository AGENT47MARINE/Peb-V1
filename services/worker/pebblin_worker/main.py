"""The worker process: `uv run python -m pebblin_worker.main`."""

import asyncio
import logging
import os
import socket
from datetime import UTC, datetime

import httpx
from psycopg_pool import AsyncConnectionPool

from pebblin_core.config import Settings
from pebblin_core.dates.runner import recover_dates
from pebblin_core.db import get_pool
from pebblin_core.jobs import claim_next, complete, fail
from pebblin_core.llm.gateway import OllamaGateway
from pebblin_core.models import force_offline
from pebblin_core.persona.vectors import BgeM3Embedder
from pebblin_core.photos.cpu_models import NsfwClassifier
from pebblin_core.photos.tagging import SiglipShortlister
from pebblin_core.winloop import use_selector_loop
from pebblin_worker.handlers import HANDLERS, CpuModels, Deps, requeue_pending_photos
from pebblin_worker.scheduler import tick

IDLE_SECONDS = 1.0
TICK_SECONDS = 60.0

log = logging.getLogger(__name__)


async def run_once(pool: AsyncConnectionPool, deps: Deps, worker_id: str) -> bool:
    """Claim and run one job. Return False if none was due.

    Claiming, handling and marking the result are separate transactions, so a handler
    can commit its work before it sends NOTIFY.
    """
    async with pool.connection() as conn:
        job = await claim_next(conn, worker_id)
    if job is None:
        return False
    try:
        async with pool.connection() as conn:
            await HANDLERS[job.kind](conn, job, deps)
    except Exception as exc:
        # The class name only: messages can carry turn text.
        async with pool.connection() as conn:
            await fail(conn, job.id, type(exc).__name__)
    else:
        async with pool.connection() as conn:
            await complete(conn, job.id)
    return True


async def _job_loop(pool: AsyncConnectionPool, deps: Deps, worker_id: str) -> None:
    """One job at a time, because the GPU jobs cannot overlap."""
    while True:
        try:
            busy = await run_once(pool, deps, worker_id)
        except Exception as exc:  # e.g. the database restarting
            log.error("job loop failed: %s", type(exc).__name__)
            busy = False
        if not busy:
            await asyncio.sleep(IDLE_SECONDS)


async def _tick_loop(pool: AsyncConnectionPool, deps: Deps) -> None:
    """Separate from the job loop, so a long job cannot delay the tick."""
    while True:
        await tick(pool, deps, datetime.now(UTC))
        await asyncio.sleep(TICK_SECONDS)


async def main(settings: Settings) -> None:
    pool = await get_pool(settings)
    cpu_models = CpuModels(
        nsfw=NsfwClassifier(settings.data_dir / "models" / "hub"),
        shortlister=SiglipShortlister(data_dir=settings.data_dir),
    )
    embedder = BgeM3Embedder(data_dir=settings.data_dir)  # loads on first use
    worker_id = f"{socket.gethostname()}:{os.getpid()}"
    log.info("worker %s started", worker_id)
    try:
        async with pool.connection() as conn:
            await requeue_pending_photos(conn)
            await recover_dates(conn)  # dates resume from their persisted turns
        async with httpx.AsyncClient() as http:
            llm = OllamaGateway(settings, http)
            deps = Deps(settings, llm=llm, cpu_models=cpu_models, embedder=embedder)
            async with asyncio.TaskGroup() as group:
                group.create_task(_job_loop(pool, deps, worker_id))
                group.create_task(_tick_loop(pool, deps))
    finally:
        await pool.close()


def run() -> None:
    settings = Settings()
    force_offline(settings.data_dir)  # first: before any model library reads the variables
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    use_selector_loop()
    try:
        asyncio.run(main(settings))
    except KeyboardInterrupt:
        log.info("worker stopped")


if __name__ == "__main__":
    run()
