"""The Postgres job queue. None of these functions commit: the caller owns the transaction."""

import logging
from dataclasses import dataclass
from datetime import datetime
from enum import IntEnum

from psycopg import AsyncConnection
from psycopg.rows import class_row, tuple_row
from psycopg.types.json import Jsonb

from pebblin_core.activity import notify

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3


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
) -> int | None:
    """Return the new job's id, or None if a queued or running job holds `dedupe_key`."""
    async with conn.cursor(row_factory=tuple_row) as cur:
        await cur.execute(
            "INSERT INTO jobs (kind, payload, priority, run_after, dedupe_key) "
            "VALUES (%s, %s, %s, coalesce(%s::timestamptz, now()), %s) "
            "ON CONFLICT (dedupe_key) WHERE status IN ('queued', 'running') DO NOTHING "
            "RETURNING id",
            (kind, Jsonb(payload), priority, run_after, dedupe_key),
        )
        row = await cur.fetchone()
    return row[0] if row else None


async def claim_next(
    conn: AsyncConnection, worker_id: str, now: datetime | None = None
) -> Job | None:
    """Mark the most urgent due job as running and return it."""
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
        await cur.execute(
            "UPDATE jobs SET "
            "status = CASE WHEN attempts >= %s THEN 'dead' ELSE 'queued' END, "
            "run_after = now() + attempts * interval '5 seconds', "
            "last_error = %s, locked_by = NULL, updated_at = now() "
            "WHERE id = %s RETURNING kind, status, payload",
            (max_attempts, error, job_id),
        )
        row = await cur.fetchone()
        if row is None:
            return
        kind, status, payload = row
        if status != "dead":
            log.warning("job %s (%s) failed, will retry: %s", job_id, kind, error)
            return
        log.error("job %s (%s) is dead: %s", job_id, kind, error)
        if kind == "date.turn":
            # A date cannot continue past a lost turn.
            await cur.execute(
                "UPDATE dates SET status = 'failed', ended_at = now() "
                "WHERE id = %s AND status IN ('queued', 'running')",
                (payload["date_id"],),
            )
            if cur.rowcount:  # so open streams of the date end
                await notify(conn, f"date:{payload['date_id']}", status="failed")


async def recover_stale(conn: AsyncConnection, now: datetime) -> None:
    """Recover jobs left running for more than 5 minutes, e.g. by a crashed worker.

    A job with attempts left is requeued. One that has used them all goes through `fail`,
    so a job that keeps killing the worker ends dead.
    """
    stale = "status = 'running' AND updated_at < %(now)s - interval '5 minutes'"
    params = {"now": now, "max": MAX_ATTEMPTS}
    async with conn.transaction(), conn.cursor(row_factory=tuple_row) as cur:
        await cur.execute(
            f"SELECT id FROM jobs WHERE {stale} AND attempts >= %(max)s FOR UPDATE SKIP LOCKED",
            params,
        )
        for (job_id,) in await cur.fetchall():
            await fail(conn, job_id, "StaleJob")
        await cur.execute(
            "UPDATE jobs SET status = 'queued', locked_by = NULL, updated_at = %(now)s "
            f"WHERE {stale} AND attempts < %(max)s",
            params,
        )
