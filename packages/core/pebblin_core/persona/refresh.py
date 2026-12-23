"""Ask the worker to rebuild a date card, the vectors or the style notes, so none falls behind.

A request that lands on a live job's key updates that job's row, even when nothing changes.
The row lock stops the worker claiming the job, or letting go of its key, until the request
commits, so the job reads what the request wrote. None of these functions commit.
The API imports this module: no model code here.
"""

from psycopg import AsyncConnection
from psycopg.rows import tuple_row

from pebblin_core.jobs import Priority, enqueue


async def _enqueue_or_join(
    conn: AsyncConnection, kind: str, payload: dict, priority: Priority, key: str, join: str
) -> None:
    """Queue the job, or apply the `join` assignment to the one that holds `key`."""
    while await enqueue(conn, kind, payload, priority, dedupe_key=key) is None:
        cur = await conn.execute(
            f"UPDATE jobs SET {join} WHERE dedupe_key = %s AND status IN ('queued', 'running')",
            (key,),
        )
        if cur.rowcount:
            return
        # It finished between the two statements, so the key is free now.


async def request_card_build(conn: AsyncConnection, user_id: int, *, provisional: bool) -> None:
    """A final request makes a waiting provisional build final, never the reverse."""
    join = "payload = payload" if provisional else """payload = payload || '{"provisional": false}'"""
    await _enqueue_or_join(
        conn,
        "card.build",
        {"user_id": user_id, "provisional": provisional},
        Priority.CARD_BUILD,
        f"card:{user_id}",
        join,
    )


async def request_vectors_refresh(conn: AsyncConnection, user_id: int) -> None:
    await _enqueue_or_join(
        conn,
        "vectors.refresh",
        {"user_id": user_id},
        Priority.VECTORS_REFRESH,
        f"vectors:{user_id}",
        "payload = payload",
    )


async def request_style_notes(conn: AsyncConnection, user_id: int) -> None:
    """Call after writing an `agent_corrections` row."""
    await _enqueue_or_join(
        conn,
        "style.notes",
        {"user_id": user_id},
        Priority.STYLE_NOTES,
        f"style:{user_id}",
        "payload = payload",
    )


async def profile_changed(conn: AsyncConnection, user_id: int) -> None:
    """Call after writing anything the card is built from. Nothing happens before there is
    a card, or a first build on the way."""
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "SELECT coalesce("
        "(SELECT provisional FROM date_cards WHERE user_id = %(user)s "
        "ORDER BY version DESC LIMIT 1), "
        "(SELECT bool_and((payload->>'provisional')::boolean) FROM jobs "
        "WHERE kind = 'card.build' AND payload->>'user_id' = %(user)s::text "
        "AND status IN ('queued', 'running')))",
        {"user": user_id},
    )
    (provisional,) = await cur.fetchone()
    if provisional is None:
        return
    await request_card_build(conn, user_id, provisional=provisional)
    await request_vectors_refresh(conn, user_id)
