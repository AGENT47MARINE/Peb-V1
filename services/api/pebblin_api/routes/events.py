"""The activity stream: one SSE connection per phone while the app is in the foreground.
And the same activity as a list, for a phone that has just opened."""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import StreamingResponse
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from pydantic import BaseModel

from pebblin_api import sse
from pebblin_api.deps import Conn, CurrentUser

router = APIRouter()

PAGE = 100


class ActivityItem(BaseModel):
    """One row, as the stream sends it."""

    id: int
    kind: str
    payload: dict
    created_at: str


def _item(row: dict) -> dict:
    return {**row, "created_at": row["created_at"].isoformat()}


async def _activity_after(conn: AsyncConnection, user_id: int, after: int) -> list[dict]:
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        "SELECT id, kind, payload, created_at FROM activity WHERE user_id = %s AND id > %s "
        "ORDER BY id LIMIT %s",
        (user_id, after, PAGE),
    )
    return [_item(row) for row in await cur.fetchall()]


async def _activity_events(request: Request, user_id: int, after: int) -> AsyncIterator[bytes]:
    hub, pool = request.app.state.hub, request.app.state.pool
    channel = f"user:{user_id}"
    queue = hub.subscribe(channel)  # before the first read, so nothing falls between
    try:
        yield sse.comment("connected")
        # The position the stream starts from, so a phone that drops before the first event
        # has an id to resume from. Where it starts, not the newest row: a reconnect that
        # drops again before its backlog arrives must not skip it.
        yield sse.event({}, id=after, name="ready")
        while True:
            async with pool.connection() as conn:
                rows = await _activity_after(conn, user_id, after)
            for row in rows:
                yield sse.event(row, id=row["id"])
                after = row["id"]
            if len(rows) < PAGE and not await sse.woken(queue):
                if (ping := await sse.keep_alive(request, user_id)) is None:
                    return  # signed out, or the session ran out
                yield ping
    finally:
        hub.unsubscribe(channel, queue)


@router.get("/events")
async def events(
    request: Request,
    user: CurrentUser,
    conn: Conn,
    after_id: int | None = None,
    last_event_id: Annotated[int | None, Header()] = None,
) -> StreamingResponse:
    """The caller's activity after a reconnect's `Last-Event-ID`, else after `after_id`;
    with neither, only what happens from now on. Unnamed events; ids are activity ids. First
    comes one `ready` event, `{}`, whose id is the position the stream starts from."""
    after = last_event_id if last_event_id is not None else after_id
    if after is None:
        cur = await conn.execute(
            "SELECT coalesce(max(id), 0) FROM activity WHERE user_id = %s", (user.id,)
        )
        (after,) = await cur.fetchone()
    return sse.response(_activity_events(request, user.id, after))


@router.get("/activity")
async def activity(
    user: CurrentUser, conn: Conn, limit: Annotated[int, Query(ge=1, le=PAGE)] = 50
) -> list[ActivityItem]:
    """The caller's latest activity, newest first."""
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        "SELECT id, kind, payload, created_at FROM activity WHERE user_id = %s "
        "ORDER BY id DESC LIMIT %s",
        (user.id, limit),
    )
    return [ActivityItem(**_item(row)) for row in await cur.fetchall()]
