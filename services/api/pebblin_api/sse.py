"""Server-sent events for the phone.

Each event is its own chunk, sent as soon as it is yielded, with headers that ask proxies
not to buffer or cache. A comment goes out on connect, so headers reach the client at once.
Every `KEEPALIVE_SECONDS` while idle the stream checks its session again, ends if it was
signed out or ran out, and otherwise sends `PING`, so an idle stream is not cut and the
phone's watchdog knows it is alive.
"""

import asyncio
import json
from collections.abc import AsyncIterator

from fastapi import Request
from fastapi.responses import StreamingResponse
from fastapi.sse import format_sse_event

from pebblin_api.deps import session_user

KEEPALIVE_SECONDS = 15.0
PING = b"event: ping\ndata: {}\n\n"
"""The keep-alive: a named event the phone can listen for, unlike a comment. It has no
`id:` line, so it never moves `Last-Event-ID` (final review D-I3)."""


def event(data: dict, *, id: int | None = None, name: str | None = None) -> bytes:
    """`data` as JSON. Unnamed events reach the client's default "message" listener."""
    return format_sse_event(
        data_str=json.dumps(data), event=name, id=None if id is None else str(id)
    )


def comment(text: str) -> bytes:
    return format_sse_event(comment=text)


def response(stream: AsyncIterator[bytes]) -> StreamingResponse:
    return StreamingResponse(
        stream,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def signed_in(request: Request, user_id: int) -> bool:
    """Whether the session that opened the stream still belongs to `user_id` and has not
    expired. Read on a connection given back at once."""
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return False
    async with request.app.state.pool.connection() as conn:
        user = await session_user(conn, token.strip())
    return user is not None and user.id == user_id


async def keep_alive(request: Request, user_id: int) -> bytes | None:
    """`PING` while the caller is still signed in, else None: the stream should end."""
    return PING if await signed_in(request, user_id) else None


async def woken(queue: asyncio.Queue) -> bool:
    """Wait for a cue on `queue`, and take every cue waiting. False if the keep-alive
    interval passed first."""
    try:
        async with asyncio.timeout(KEEPALIVE_SECONDS):
            await queue.get()
    except TimeoutError:
        return False
    while not queue.empty():
        queue.get_nowait()
    return True
