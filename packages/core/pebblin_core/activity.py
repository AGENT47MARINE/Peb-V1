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
    """Add an activity row for `user_id` and notify their stream. Returns the row id."""
    if kind not in KINDS:
        raise ValueError(f"unknown activity kind {kind!r}")
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "INSERT INTO activity (user_id, kind, payload) VALUES (%s, %s, %s) RETURNING id",
        (user_id, kind, Jsonb(payload)),
    )
    (activity_id,) = await cur.fetchone()
    await notify(conn, f"user:{user_id}", id=activity_id)
    return activity_id
