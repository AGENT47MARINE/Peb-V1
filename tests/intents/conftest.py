from datetime import date

import pytest

from helpers import save_fresh_card
from intents_helpers import axis, line, worker
from pebblin_core.geo import snap
from pebblin_core.llm.fake import FakeLLM
from pebblin_worker.handlers import Deps

MUMBAI = snap(19.0760, 72.8777)


@pytest.fixture
def fake_llm() -> FakeLLM:
    return FakeLLM([line(i) for i in range(40)])


@pytest.fixture
def deps(fake_llm) -> Deps:
    return worker(fake_llm)


@pytest.fixture
def people(make_users):
    """`await people(2, ai_mode="ask")`: onboarded users in Scout mode unless told otherwise."""

    async def make(n: int = 1, **columns) -> list[int]:
        columns = {
            "ai_mode": "scout",
            "birth_date": date(1998, 7, 14),
            "h3_cell": MUMBAI.h3_cell,
            "onboarding_complete": True,
            **columns,
        }
        return await make_users(n, **columns)

    return make


@pytest.fixture
async def pair(db, people) -> tuple[int, int]:
    """Two Scout users whose date cards match their profiles, so a date can run."""
    a, b = await people(2)
    await save_fresh_card(db, a)
    await save_fresh_card(db, b)
    return a, b


@pytest.fixture
async def persona(people) -> int:
    """An AI persona: always in Scout mode."""
    [persona] = await people(1, is_synthetic=True)
    return persona


@pytest.fixture
def vectors(db):
    """`await vectors(user, self_axis, seek_axis)` stores unit vectors for a user."""

    async def store(user_id: int, self_axis: int, seek_axis: int) -> None:
        await db.execute(
            "INSERT INTO user_vectors (user_id, self_vec, seek_vec) VALUES (%s, %s, %s)",
            (user_id, axis(self_axis), axis(seek_axis)),
        )

    return store
