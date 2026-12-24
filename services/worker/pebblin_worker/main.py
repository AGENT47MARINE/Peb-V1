"""The worker process: `uv run python -m pebblin_worker.main`.

Ollama must be on this machine: a remote `PEBBLIN_OLLAMA_URL` is refused unless
`PEBBLIN_ALLOW_REMOTE_OLLAMA=1` is set, because every model call carries persona cards and
date turns (docs/runbooks/phase0-remote.md).
"""

import asyncio
import ipaddress
import logging
import os
import socket
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx
from psycopg_pool import AsyncConnectionPool

from pebblin_core.config import Settings
from pebblin_core.dates.runner import recover_dates
from pebblin_core.db import get_pool
from pebblin_core.jobs import claim_next, complete, fail, heartbeat, recover_at_start
from pebblin_core.llm.gateway import OllamaGateway
from pebblin_core.llm.retry import RetryingLLM
from pebblin_core.models import force_offline
from pebblin_core.persona.vectors import BgeM3Embedder
from pebblin_core.photos.cpu_models import NsfwClassifier
from pebblin_core.photos.tagging import SiglipShortlister
from pebblin_core.winloop import use_selector_loop
from pebblin_worker.handlers import (
    HANDLERS,
    CpuModels,
    Deps,
    load_turn_guards,
    requeue_pending_photos,
)
from pebblin_worker.scheduler import tick

IDLE_SECONDS = 1.0
TICK_SECONDS = 60.0
WORKER_BACKOFF = (15.0, 45.0)
"""Seconds before each retry of a call whose model failed to load. Short, so that a job
waiting on a model does not hold the worker for long."""
HEARTBEAT_SECONDS = 60.0
"""How often a running job is marked alive, well inside `jobs.STALE_AFTER` (C8)."""
ALLOW_REMOTE_OLLAMA = "PEBBLIN_ALLOW_REMOTE_OLLAMA"

log = logging.getLogger(__name__)


async def beat(pool: AsyncConnectionPool, job_id: int, stop: asyncio.Event, every: float) -> None:
    """Mark the job alive every `every` seconds until `stop` is set, on a connection of its
    own, so a long job is never taken for a lost one (C8). A beat that fails is logged and
    the next one tries again; a beat under way finishes before this returns."""
    while True:
        try:
            await asyncio.wait_for(stop.wait(), every)
            return
        except TimeoutError:
            pass
        try:
            async with pool.connection() as conn:
                await heartbeat(conn, job_id)
        except Exception as exc:
            log.warning("heartbeat for job %s failed: %s", job_id, type(exc).__name__)


async def run_once(pool: AsyncConnectionPool, deps: Deps, worker_id: str) -> bool:
    """Claim and run one job. Return False if none was due.

    Claiming, handling and marking the result are separate transactions, so a handler
    can commit its work before it sends NOTIFY. While the handler runs, `beat` keeps the
    job fresh; it stops before the job is marked done or failed.
    """
    async with pool.connection() as conn:
        job = await claim_next(conn, worker_id)
    if job is None:
        return False
    stop = asyncio.Event()
    beating = asyncio.create_task(beat(pool, job.id, stop, HEARTBEAT_SECONDS))
    try:
        try:
            async with pool.connection() as conn:
                await HANDLERS[job.kind](conn, job, deps)
        finally:
            stop.set()
            await beating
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


def _is_loopback(host: str | None) -> bool:
    """Only `localhost`, 127.0.0.0/8 and ::1 (C10). A `*.localhost` name is refused: what it
    resolves to is up to the resolver."""
    if not host:
        return False
    host = host.lower().rstrip(".")
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_ollama_url(settings: Settings) -> None:
    """Refuse an Ollama on another machine unless `PEBBLIN_ALLOW_REMOTE_OLLAMA=1`; allowed,
    say so loudly. The Phase 0 scripts do not ask: they hold no real user's data."""
    host = urlsplit(settings.ollama_url).hostname
    if _is_loopback(host):
        return
    if os.environ.get(ALLOW_REMOTE_OLLAMA) != "1":
        raise SystemExit(
            f"PEBBLIN_OLLAMA_URL points at {host}, not this machine: every model call would "
            f"send persona cards and date turns there. Set {ALLOW_REMOTE_OLLAMA}=1 to allow it."
        )
    log.warning(
        "REMOTE OLLAMA: model calls, with persona cards and date turns, go to %s (%s=1)",
        host, ALLOW_REMOTE_OLLAMA,
    )


def make_llm(settings: Settings, http: httpx.AsyncClient) -> RetryingLLM:
    """The gateway, with a call whose model failed to load tried again; a timeout is not."""
    return RetryingLLM(OllamaGateway(settings, http), WORKER_BACKOFF, retry_timeouts=False)


async def warm_up(deps: Deps) -> None:
    """Load the CPU models that check each date turn, off the event loop, so the first date
    does not wait for them. A model that will not load is logged; the first turn tries again."""
    try:
        deps.turn_guards = await asyncio.to_thread(load_turn_guards)
    except Exception as exc:
        log.error("turn guards did not load: %s", type(exc).__name__)


async def main(settings: Settings) -> None:
    check_ollama_url(settings)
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
            # First, every job a stopped worker left running, whatever its age: this POC
            # runs exactly one worker, so a crash is recovered now, not after STALE_AFTER
            # without a heartbeat.
            # A failure here must not stop the worker: the stale sweep tries again (C7).
            try:
                await recover_at_start(conn, worker_id)
            except Exception as exc:
                log.error("recovering jobs at start failed: %s", type(exc).__name__)
            await requeue_pending_photos(conn)
            await recover_dates(conn)  # dates resume from their persisted turns
        async with httpx.AsyncClient() as http:
            deps = Deps(
                settings, llm=make_llm(settings, http), cpu_models=cpu_models, embedder=embedder
            )
            await warm_up(deps)
            async with asyncio.TaskGroup() as group:
                group.create_task(_job_loop(pool, deps, worker_id))
                group.create_task(_tick_loop(pool, deps))
    finally:
        await pool.close()


def run() -> None:
    settings = Settings()
    force_offline(settings.data_dir)  # first: before any model library reads the variables
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    use_selector_loop()
    try:
        asyncio.run(main(settings))
    except KeyboardInterrupt:
        log.info("worker stopped")


if __name__ == "__main__":
    run()
