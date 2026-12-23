"""Server-sent events for the phone.

Each event is its own chunk, sent as soon as it is yielded, with headers that ask proxies
not to buffer or cache. A comment goes out on connect, so headers reach the client at once,
and every `KEEPALIVE_SECONDS` while idle, so an idle stream is not cut.
"""

import asyncio
import json
from collections.abc import AsyncIterator

from fastapi.responses import StreamingResponse
from fastapi.sse import format_sse_event

KEEPALIVE_SECONDS = 15.0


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
