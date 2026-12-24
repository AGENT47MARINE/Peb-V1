"""Fixtures for the premiere routes, imported by `conftest.py`.

The tester is side a of every premiere here, and "Ravi", a second real tester, is side b.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from random import Random

import pytest
from psycopg.types.json import Jsonb

from access_cases import Owned
from date_fixtures import session_for
from helpers import all_
from pebblin_core.dates.scenarios import make_spec

DEFAULT_MOMENTS = [2, 5, 9]
ASK = "Mountains or the sea?"


@dataclass
class Pair:
    tester: int
    token: str
    other: int
    other_token: str


@pytest.fixture
async def premiere_pair(db, token, tester_id, make_users) -> Pair:
    """The tester, Tess, and Ravi, both with Watch together on."""
    await db.execute(
        "UPDATE users SET first_name = 'Tess', watch_together = true, ai_mode = 'scout' "
        "WHERE id = %s",
        (tester_id,),
    )
    [other] = await make_users(1, first_name="Ravi", watch_together=True, ai_mode="scout")
    return Pair(tester_id, token, other, await session_for(db, other))


async def insert_premiere(
    db, a: int, b: int, *, turns: int = 12, status: str = "done", reviewed: bool = True,
    chat_status: str = "open",
) -> int:
    """A premiere of `a` and `b` in their chat, as the runner and the editor leave it."""
    [(match_id,)] = await all_(
        db,
        "INSERT INTO matches (user_a, user_b, status) VALUES (%s, %s, 'open') RETURNING id",
        (a, b),
    )
    [(chat_id,)] = await all_(
        db,
        "INSERT INTO chats (match_id, status) VALUES (%s, %s) RETURNING id",
        (match_id, chat_status),
    )
    spec = make_spec("premiere", Random(1), None, None, scenario="weekend_trip")
    [(date_id,)] = await all_(
        db,
        "INSERT INTO dates (kind, user_a, user_b, scenario_id, spec, status, chat_id) "
        "VALUES ('premiere', %s, %s, %s, %s, %s, %s) RETURNING id",
        (a, b, spec.scenario_id, Jsonb(spec.model_dump(mode="json")), status, chat_id),
    )
    for idx in range(turns):
        await db.execute(
            "INSERT INTO date_turns (date_id, idx, speaker, response, inner_thought, "
            "interest_delta) VALUES (%s, %s, %s, %s, %s, %s)",
            (date_id, idx, "ab"[idx % 2], f"Line {idx}", f"secret thought {idx}", idx % 3 - 1),
        )
    if reviewed:
        await review(db, date_id)
    return date_id


async def review(db, date_id: int) -> None:
    """The editor's review, as `premiere.review` saves it."""
    await db.execute(
        "INSERT INTO premiere_reviews (date_id, default_moments, ask_in_person, signals) "
        "VALUES (%s, %s, %s, %s)",
        (date_id, DEFAULT_MOMENTS, ASK, Jsonb({"reciprocity": 4, "shared_ground": 3})),
    )


async def insert_session(
    db, date_id: int, invited_by: int, status: str, *, invited_at: datetime | None = None,
    started_at: datetime | None = None,
) -> int:
    [(session_id,)] = await all_(
        db,
        "INSERT INTO premiere_sessions (date_id, mode, status, invited_by, invited_at, "
        "started_at) VALUES (%s, 'together', %s, %s, %s, %s) RETURNING id",
        (date_id, status, invited_by, invited_at or datetime.now(UTC), started_at),
    )
    return session_id


@pytest.fixture
async def ready_premiere(db, premiere_pair) -> Owned:
    """A reviewed premiere of 12 lines: the tester may watch it."""
    date_id = await insert_premiere(db, premiere_pair.tester, premiere_pair.other)
    return Owned(premiere_pair.token, {"date_id": date_id})


@pytest.fixture
async def invited_session(db, premiere_pair, ready_premiere) -> Owned:
    """The tester has just invited Ravi to watch together: Ravi may join."""
    session_id = await insert_session(
        db, ready_premiere.params["date_id"], premiere_pair.tester, "inviting"
    )
    return Owned(premiere_pair.other_token, {"session_id": session_id})


@pytest.fixture
async def watched_premiere(db, premiere_pair, ready_premiere) -> Owned:
    """They have watched together already, so the tester's stream ends at once."""
    started = datetime.now(UTC) - timedelta(minutes=5)
    await insert_session(
        db, ready_premiere.params["date_id"], premiere_pair.tester, "done",
        invited_at=started, started_at=started,
    )
    return ready_premiere


@pytest.fixture
async def playing_session(db, premiere_pair, ready_premiere, frozen_time) -> Owned:
    """Ravi joined the tester's invite; the first line plays at the frozen clock's now."""
    date_id = ready_premiere.params["date_id"]
    session_id = await insert_session(
        db, date_id, premiere_pair.tester, "playing",
        invited_at=frozen_time.now - timedelta(seconds=10), started_at=frozen_time.now,
    )
    return Owned(premiere_pair.other_token, {"date_id": date_id, "session_id": session_id})
