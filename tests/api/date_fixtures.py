"""Fixtures for the date and event streams, imported by `conftest.py`."""

import asyncio
import json
import secrets
from datetime import UTC, datetime, timedelta
from random import Random

import pytest
import uvicorn
from psycopg.types.json import Jsonb

from access_cases import Owned
from helpers import all_
from pebblin_core.activity import push
from pebblin_core.dates.scenarios import make_spec


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def user_id_of(db, username: str) -> int:
    [(uid,)] = await all_(db, "SELECT id FROM users WHERE username = %s", (username,))
    return uid


async def session_for(db, user_id: int) -> str:
    """A session for a user made without the API, such as a persona."""
    token = secrets.token_urlsafe(16)
    await db.execute(
        "INSERT INTO sessions (token, user_id, expires_at) VALUES (%s, %s, %s)",
        (token, user_id, datetime.now(UTC) + timedelta(days=1)),
    )
    return token


async def insert_date(
    db, kind: str, a: int, b: int, *, status: str = "done", turns: int = 8
) -> int:
    """A date with `turns` saved turns, as the runner leaves them."""
    spec = make_spec(kind, Random(1), None, None)
    [(date_id,)] = await all_(
        db,
        "INSERT INTO dates (kind, user_a, user_b, scenario_id, spec, status) "
        "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
        (kind, a, b, spec.scenario_id, Jsonb(spec.model_dump(mode="json")), status),
    )
    for idx in range(turns):
        await db.execute(
            "INSERT INTO date_turns (date_id, idx, speaker, response, inner_thought, "
            "interest_delta, wants_to_end) VALUES (%s, %s, %s, %s, %s, 2, true)",
            (date_id, idx, "ab"[idx % 2], f"Line {idx}", f"secret thought {idx}"),
        )
    return date_id


@pytest.fixture
async def tester_id(db, token) -> int:
    return await user_id_of(db, "tester")


@pytest.fixture
async def done_date(db, token, tester_id, make_users) -> Owned:
    """The tester's finished practice date with an AI persona: 8 turns."""
    [persona] = await make_users(1, is_synthetic=True)
    return Owned(token, {"date_id": await insert_date(db, "practice", tester_id, persona)})


@pytest.fixture
async def owned_activity(db, token, tester_id) -> Owned:
    """The tester has one activity row."""
    await push(db, tester_id, "liked_you", {"user_id": 1})
    return Owned(token)


@pytest.fixture
async def live_url(app):
    """The app served over real HTTP, so a stream can be read while it is still open."""
    config = uvicorn.Config(
        app, host="127.0.0.1", port=0, lifespan="off", log_level="warning",
        timeout_graceful_shutdown=1,
    )
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task


def parse_sse(text: str) -> list[dict]:
    """The events of a whole stream body. Comments are dropped; `data` is decoded JSON."""
    return [event for block in text.split("\n\n") if (event := _event(block.splitlines()))]


def _event(lines: list[str]) -> dict:
    event = {}
    for line in lines:
        if line.startswith(":"):
            continue
        name, _, value = line.partition(":")
        event[name] = value.removeprefix(" ")
    if "data" in event:
        event["data"] = json.loads(event["data"])
    return event


PING_LINES = ["event: ping", "data: {}"]
"""A keep-alive, `event: ping\ndata: {}\n\n`, as lines (final review D-I3)."""


class SseReader:
    """Reads an open stream one event, or one comment, at a time."""

    def __init__(self, response):
        self._lines = response.aiter_lines()

    async def _next_lines(self) -> list[str]:
        lines = []
        while True:
            line = await anext(self._lines)
            if line and not line.startswith(":"):
                lines.append(line)
            elif not line and lines:
                return lines

    async def next_event(self) -> dict:
        """The next event. Comments and keep-alive pings are skipped."""
        async with asyncio.timeout(10):
            while (lines := await self._next_lines()) == PING_LINES:
                pass
            return _event(lines)

    async def ready(self) -> int:
        """Wait for the activity stream's first event; return the position it carries."""
        event = await self.next_event()
        assert event == {"event": "ready", "id": event["id"], "data": {}}
        return int(event["id"])

    async def next_raw(self) -> list[str]:
        """The lines of the next event, pings included, exactly as sent."""
        async with asyncio.timeout(10):
            return await self._next_lines()

    async def ended(self) -> bool:
        """Read on until the server ends the stream; True once it has."""
        async with asyncio.timeout(10):
            try:
                while True:
                    await anext(self._lines)
            except StopAsyncIteration:
                return True

    async def next_comment(self) -> str:
        """The next comment line, such as ": keep-alive". Events are skipped."""
        async with asyncio.timeout(10):
            while not (line := await anext(self._lines)).startswith(":"):
                pass
            return line

    async def connected(self) -> None:
        """Wait for the comment a stream sends once it has subscribed."""
        assert await self.next_comment() == ": connected"
