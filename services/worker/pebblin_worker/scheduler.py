"""The once-a-minute tick. Later tasks add their work to `TICKS`."""

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime

from psycopg_pool import AsyncConnectionPool

from pebblin_core import drops
from pebblin_core.chat import tick_unanswered
from pebblin_core.jobs import recover_stale
from pebblin_core.premiere import fail_unreviewed, finish_sessions, lapse_invites, retry_failed
from pebblin_worker.handlers import Deps

log = logging.getLogger(__name__)

Tick = Callable[[AsyncConnectionPool, Deps, datetime], Awaitable[None]]


async def recover_stale_jobs(pool: AsyncConnectionPool, deps: Deps, now: datetime) -> None:
    async with pool.connection() as conn:
        await recover_stale(conn)  # on the database's clock


TICKS: list[Tick] = [recover_stale_jobs]


async def tick_lapse(pool: AsyncConnectionPool, deps: Deps, now: datetime) -> None:
    """Watch together invites lapse after the window, and sessions whose last line has
    played end, so the premiere can be watched together again."""
    async with pool.connection() as conn:
        await lapse_invites(conn, now, deps.settings.invite_seconds)
        await finish_sessions(conn, now, deps.settings.premiere_line_seconds)


TICKS.append(tick_lapse)


async def tick_premiere_retry(pool: AsyncConnectionPool, deps: Deps, now: datetime) -> None:
    """A finished premiere whose review is not coming fails, and an open chat whose
    premiere failed gets another, a few times."""
    async with pool.connection() as conn:  # on the database's clock
        await fail_unreviewed(conn)
        await retry_failed(conn)


TICKS.append(tick_premiere_retry)


def _on_connection(run) -> Tick:
    """A tick of the form `run(conn, settings, now)`, on a pooled connection."""

    async def tick_on_connection(pool: AsyncConnectionPool, deps: Deps, now: datetime) -> None:
        async with pool.connection() as conn:
            await run(conn, deps.settings, now)

    tick_on_connection.__name__ = run.__name__
    return tick_on_connection


# A persona chat whose reply job was lost gets another.
TICKS.append(_on_connection(tick_unanswered))
# Date Drops: expiry, preparation, batch trailers, delivery.
TICKS.extend(_on_connection(run) for run in drops.TICKS)


async def tick(pool: AsyncConnectionPool, deps: Deps, now: datetime) -> None:
    for run in TICKS:
        try:
            await run(pool, deps, now)
        except Exception as exc:  # one broken tick must not stop the others
            log.error("tick %s failed: %s", run.__name__, type(exc).__name__)
