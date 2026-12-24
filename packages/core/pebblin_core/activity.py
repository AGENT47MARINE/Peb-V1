"""The activity feed, and the NOTIFY that tells the API's event hub about new rows.

None of these functions commit: the caller owns the transaction. Postgres delivers a NOTIFY
only when its transaction commits, so a listener always finds the row it is told about.
"""

import json

from psycopg import AsyncConnection
from psycopg.rows import tuple_row
from psycopg.types.json import Jsonb

CHANNEL = "pebblin"
KINDS = frozenset({
    "tags_ready",
    "drop_ready",
    "liked_you",
    "agent_wants_to_meet",
    "trailer_ready",
    "chat_opened",
    "premiere_ready",
    "watch_invite",
    "watch_missed",
    "message",
})


async def notify(conn: AsyncConnection, channel: str, **fields) -> None:
    """Tell the hub's subscribers to `channel` ("user:<id>", "date:<id>") that it changed.
    The fields are ids and states only, never text."""
    await conn.execute(
        "SELECT pg_notify(%s, %s)", (CHANNEL, json.dumps({"ch": channel, **fields}))
    )


async def push(conn: AsyncConnection, user_id: int, kind: str, payload: dict) -> int:
    """Add an activity row for `user_id` and notify their stream. Returns the row id.

    One user's pushes take turns until the transaction ends. The row's id is drawn while
    this is held, so ids commit in order, and a stream that has seen one id has seen every
    smaller one. Call it last in the transaction, after every other lock (`locks`); to tell
    several people, use `push_all`."""
    if kind not in KINDS:
        raise ValueError(f"unknown activity kind {kind!r}")
    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"activity:{user_id}",)
    )
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "INSERT INTO activity (user_id, kind, payload) VALUES (%s, %s, %s) RETURNING id",
        (user_id, kind, Jsonb(payload)),
    )
    (activity_id,) = await cur.fetchone()
    await notify(conn, f"user:{user_id}", id=activity_id)
    return activity_id


Tell = tuple[int, str, dict]
"""(user_id, kind, payload): a `push` still to make."""


async def push_all(conn: AsyncConnection, tells: list[Tell]) -> None:
    """Make these pushes in the users' id order, so two transactions that tell the same
    people never deadlock. Each user's own keep their order."""
    for user_id, kind, payload in sorted(tells, key=lambda tell: tell[0]):
        await push(conn, user_id, kind, payload)


async def forget_trailers(conn: AsyncConnection, date_ids: list[int]) -> None:
    """Take "Trailer ready" for these dates out of everyone's activity: their trailers are
    withdrawn, and the row would lead to a card without one. Locked in id order."""
    await conn.execute(
        "DELETE FROM activity WHERE id IN (SELECT id FROM activity "
        "WHERE kind = 'trailer_ready' AND payload->>'date_id' = ANY(%s) ORDER BY id FOR UPDATE)",
        ([str(date_id) for date_id in date_ids],),
    )
