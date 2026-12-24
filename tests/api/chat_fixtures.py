"""Fixtures for the chat, report and block routes, imported by `conftest.py`."""

import pytest

from access_cases import Owned
from helpers import all_


async def open_chat(db, a: int, b: int, *, icebreaker: str | None = None) -> int:
    """A match and its open chat, as `act` leaves them."""
    [(match_id,)] = await all_(
        db,
        "INSERT INTO matches (user_a, user_b, status) VALUES (%s, %s, 'open') RETURNING id",
        (min(a, b), max(a, b)),
    )
    [(chat_id,)] = await all_(
        db,
        "INSERT INTO chats (match_id, icebreaker, status) VALUES (%s, %s, 'open') RETURNING id",
        (match_id, icebreaker),
    )
    return chat_id


@pytest.fixture
async def chat_partner(make_users) -> int:
    """A real person, not an AI persona."""
    [other] = await make_users(1, first_name="Ravi", avatar_seed="ravi-seed")
    return other


@pytest.fixture
async def owned_chat(db, token, tester_id, chat_partner) -> Owned:
    """The tester's open chat with a real person."""
    return Owned(token, {"chat_id": await open_chat(db, tester_id, chat_partner)})


@pytest.fixture
async def blockable_user(token, chat_partner) -> Owned:
    """Someone any signed-in user may block (A25)."""
    return Owned(token, {"user_id": chat_partner})
