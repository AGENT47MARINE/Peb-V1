"""The once-a-minute tick. Later tasks add their work to `TICKS`."""

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime

from psycopg_pool import AsyncConnectionPool

from pebblin_core.jobs import recover_stale
from pebblin_worker.handlers import Deps

log = logging.getLogger(__name__)

Tick = Callable[[AsyncConnectionPool, Deps, datetime], Awaitable[None]]


async def recover_stale_jobs(pool: AsyncConnectionPool, deps: Deps, now: datetime) -> None:
    async with pool.connection() as conn:
        await recover_stale(conn, now)


TICKS: list[Tick] = [recover_stale_jobs]


async def tick(pool: AsyncConnectionPool, deps: Deps, now: datetime) -> None:
    for run in TICKS:
        try:
            await run(pool, deps, now)
        except Exception as exc:  # one broken tick must not stop the others
            log.error("tick %s failed: %s", run.__name__, type(exc).__name__)
