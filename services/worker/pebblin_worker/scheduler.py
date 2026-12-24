"""The once-a-minute tick. Later tasks add their work to `TICKS`."""

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime

from psycopg_pool import AsyncConnectionPool

from pebblin_core import drops
from pebblin_core.jobs import recover_stale
from pebblin_worker.handlers import Deps

log = logging.getLogger(__name__)

Tick = Callable[[AsyncConnectionPool, Deps, datetime], Awaitable[None]]


async def recover_stale_jobs(pool: AsyncConnectionPool, deps: Deps, now: datetime) -> None:
    async with pool.connection() as conn:
        await recover_stale(conn, now)


TICKS: list[Tick] = [recover_stale_jobs]


def _on_connection(run) -> Tick:
    """A tick of the form `run(conn, settings, now)`, on a pooled connection."""

    async def tick_on_connection(pool: AsyncConnectionPool, deps: Deps, now: datetime) -> None:
        async with pool.connection() as conn:
            await run(conn, deps.settings, now)

    tick_on_connection.__name__ = run.__name__
    return tick_on_connection


# Date Drops: expiry, preparation, batch trailers, delivery.
TICKS.extend(_on_connection(run) for run in drops.TICKS)


async def tick(pool: AsyncConnectionPool, deps: Deps, now: datetime) -> None:
    for run in TICKS:
        try:
            await run(pool, deps, now)
        except Exception as exc:  # one broken tick must not stop the others
            log.error("tick %s failed: %s", run.__name__, type(exc).__name__)
