"""The Postgres job queue. None of these functions commit: the caller owns the transaction."""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import IntEnum

from psycopg import AsyncConnection
from psycopg.rows import class_row, tuple_row
from psycopg.types.json import Jsonb

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
BACKOFF_SECONDS = 5
"""A failed job waits this long times its attempts before it runs again."""
LLM_KINDS = frozenset({
    "date.turn", "trailer.write", "premiere.review", "persona.reply", "photo.tag",
    "card.build", "style.notes",
})
"""Jobs that call a language model, which may be loading or swapping for a minute."""
LLM_BACKOFF_SECONDS = (15, 45)
"""What an LLM job waits after its first and its second failure. The wait is spent queued,
so it never counts towards `STALE_AFTER`."""
STALE_AFTER = timedelta(minutes=5)
"""A job running this long is taken to be lost with its worker."""

DeadHook = Callable[[AsyncConnection, dict], Awaitable[None]]
DEAD_HOOKS: dict[str, DeadHook] = {}
"""What else happens when a job of each kind ends dead: called with the job's payload, in
the transaction that marks it dead. The module that queues a kind registers its hook."""


class Priority(IntEnum):
    """Lowest number runs first."""

    PREMIERE_TURN = 0
    PREMIERE_REVIEW = 5
    PERSONA_REPLY = 10
    PRACTICE_TURN = 12
    STYLE_NOTES = 13
    SYNTH_DECIDE = 15
    PHOTO = 20
    CARD_BUILD = 22
    VECTORS_REFRESH = 23
    DROP_PREP = 25
    SHORT_TURN = 30
    TRAILER = 35


@dataclass
class Job:
    id: int
    kind: str
    payload: dict
    priority: int
    attempts: int  # counts the current run


async def enqueue(
    conn: AsyncConnection,
    kind: str,
    payload: dict,
    priority: Priority,
    run_after: datetime | None = None,
    dedupe_key: str | None = None,
    *,
    delay: timedelta | None = None,
) -> int | None:
    """Return the new job's id, or None if a queued or running job holds `dedupe_key`.

    `delay` holds the job back from the database's `now()`, the clock it is claimed by, so
    a laptop clock that differs from the database's cannot shift it. Prefer it to
    `run_after`."""
    async with conn.cursor(row_factory=tuple_row) as cur:
        await cur.execute(
            "INSERT INTO jobs (kind, payload, priority, run_after, dedupe_key) "
            "VALUES (%s, %s, %s, coalesce(%s::timestamptz, now() + coalesce(%s::interval, "
            "interval '0')), %s) "
            "ON CONFLICT (dedupe_key) WHERE status IN ('queued', 'running') DO NOTHING "
            "RETURNING id",
            (kind, Jsonb(payload), priority, run_after, delay, dedupe_key),
        )
        row = await cur.fetchone()
    return row[0] if row else None


async def claim_next(
    conn: AsyncConnection, worker_id: str, now: datetime | None = None
) -> Job | None:
    """Mark the most urgent due job as running and return it. Due on the database's clock,
    which `enqueue` counts delays on; `now` stands in for it only in tests."""
    async with conn.cursor(row_factory=class_row(Job)) as cur:
        await cur.execute(
            "UPDATE jobs SET status = 'running', attempts = attempts + 1, locked_by = %(worker)s, "
            "updated_at = coalesce(%(now)s::timestamptz, now()) "
            "WHERE id = ("
            "  SELECT id FROM jobs "
            "  WHERE status = 'queued' AND run_after <= coalesce(%(now)s::timestamptz, now()) "
            "  ORDER BY priority, run_after, id "
            "  FOR UPDATE SKIP LOCKED LIMIT 1"
            ") RETURNING id, kind, payload, priority, attempts",
            {"worker": worker_id, "now": now},
        )
        return await cur.fetchone()


async def complete(conn: AsyncConnection, job_id: int) -> None:
    await conn.execute(
        "UPDATE jobs SET status = 'done', locked_by = NULL, updated_at = now() WHERE id = %s",
        (job_id,),
    )


async def fail(conn: AsyncConnection, job_id: int, error: str, max_attempts: int = MAX_ATTEMPTS) -> None:
    """Requeue with back-off, or mark the job dead. `error` is logged: pass the class name only."""
    async with conn.transaction(), conn.cursor(row_factory=tuple_row) as cur:
        first, second = LLM_BACKOFF_SECONDS
        await cur.execute(
            "UPDATE jobs SET "
            "status = CASE WHEN attempts >= %(max)s THEN 'dead' ELSE 'queued' END, "
            "run_after = now() + make_interval(secs => CASE "
            "WHEN kind = ANY(%(llm)s) THEN CASE WHEN attempts <= 1 THEN %(first)s "
            "ELSE %(second)s END ELSE attempts * %(step)s END), "
            "last_error = %(error)s, locked_by = NULL, updated_at = now() "
            "WHERE id = %(job)s RETURNING kind, status, payload",
            {
                "max": max_attempts, "llm": sorted(LLM_KINDS), "first": first,
                "second": second, "step": BACKOFF_SECONDS, "error": error, "job": job_id,
            },
        )
        row = await cur.fetchone()
        if row is None:
            return
        kind, status, payload = row
        if status != "dead":
            log.warning("job %s (%s) failed, will retry: %s", job_id, kind, error)
            return
        log.error("job %s (%s) is dead: %s", job_id, kind, error)
        if hook := DEAD_HOOKS.get(kind):
            await hook(conn, payload)


async def recover_stale(conn: AsyncConnection) -> None:
    """Recover jobs left running for more than `STALE_AFTER`, e.g. by a crashed worker.

    A job with attempts left is requeued. One that has used them all goes through `fail`,
    so a job that keeps killing the worker ends dead. Ages are read on the database's
    clock, which wrote them: the worker's may differ (final review B minor).
    """
    stale = "status = 'running' AND updated_at < now() - %(stale)s::interval"
    params = {"stale": STALE_AFTER, "max": MAX_ATTEMPTS}
    async with conn.transaction(), conn.cursor(row_factory=tuple_row) as cur:
        await cur.execute(
            f"SELECT id FROM jobs WHERE {stale} AND attempts >= %(max)s FOR UPDATE SKIP LOCKED",
            params,
        )
        for (job_id,) in await cur.fetchall():
            await fail(conn, job_id, "StaleJob")
        await cur.execute(
            "UPDATE jobs SET status = 'queued', locked_by = NULL, updated_at = now() "
            f"WHERE {stale} AND attempts < %(max)s",
            params,
        )
