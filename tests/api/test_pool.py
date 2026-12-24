"""The API's connection pool is not exhausted by slow entry checks (final review C-I2)."""

import asyncio
import threading

import pytest

from chat_fixtures import open_chat
from helpers import TEST_DSN
from pebblin_api.app import create_app
from pebblin_api.entry_guards import get_guards
from pebblin_core.config import Settings
from pebblin_core.guards.entry import EntryResult
from pebblin_core.persona.store import load_prompts

CONSENTS = {"photo_analysis": False, "ai_mode": "scout", "watch_together": False}
BASICS = {
    "first_name": "Asha",
    "birth_date": "1998-07-14",
    "gender": "woman",
    "interested_in": ["man"],
    "age_min": 24,
    "age_max": 34,
    "max_km": 15,
}
OFF = {"on": False, "line": None}


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def test_the_pool_holds_sixteen_connections(pool):
    assert pool.max_size == 16


class CountingGuards:
    """Entry checks that note how many pooled connections are out while they run."""

    def __init__(self, pool):
        self.pool = pool
        self.out: list[int] = []

    async def check(self, texts: list[str], *, kind: str) -> list[EntryResult]:
        stats = self.pool.get_stats()
        self.out.append(stats["pool_size"] - stats["pool_available"])
        return [EntryResult(clean=text, removed=[], rejected=None) for text in texts]


@pytest.fixture
def counting(app):
    guards = CountingGuards(app.state.pool)
    app.dependency_overrides[get_guards] = lambda: guards
    return guards


@pytest.fixture
async def consented(client, token):
    response = await client.put("/me/consents", json=CONSENTS, headers=auth(token))
    response.raise_for_status()
    return token


@pytest.mark.parametrize(
    "path, body",
    [
        ("basics", BASICS),
        ("prompts", [
            {"prompt_id": prompt_id, "answer": f"Answer {n}"}
            for n, prompt_id in enumerate(list(load_prompts())[:3])
        ]),
        ("hot-takes", ["Monsoon is the best season"]),
        ("share", {"work": {"on": True, "line": "I teach maths"}, "family": OFF,
                   "past_relationships": OFF}),
    ],
)
async def test_profile_text_is_checked_with_no_connection_held(
    client, consented, counting, path, body
):
    """The checks run with no pooled connection out: a slow check, or many at once, cannot
    take the pool's connections from every other request."""
    response = await client.put(f"/me/{path}", json=body, headers=auth(consented))
    assert response.status_code < 300, response.text
    assert counting.out == [0]


async def test_a_message_to_a_persona_is_checked_with_no_connection_held(
    client, db, token, tester_id, make_users, counting
):
    [persona] = await make_users(1, is_synthetic=True, first_name="Kabir")
    chat_id = await open_chat(db, tester_id, persona)
    response = await client.post(
        f"/chats/{chat_id}/messages", json={"body": "Hey Kabir!"}, headers=auth(token)
    )
    assert response.status_code == 201, response.text
    assert counting.out == [0]


class Warmable:
    def __init__(self):
        self.threads: list[str] = []

    def warm(self) -> None:
        """The public warm-up, and nothing private: both models are warmed through it."""
        self.threads.append(threading.current_thread().name)


async def test_the_api_warms_its_cpu_models_before_serving(db):
    app = create_app(Settings(_env_file=None, database_url=TEST_DSN))
    app.state.guards, app.state.nsfw = Warmable(), Warmable()
    async with app.router.lifespan_context(app):
        for model in (app.state.guards, app.state.nsfw):
            assert len(model.threads) == 1  # loaded once, off the event loop
            assert model.threads[0] != threading.main_thread().name


async def test_entry_guards_warm_loads_once():
    from pebblin_api.entry_guards import EntryGuards

    loads = []
    guards = EntryGuards(lambda: loads.append(1) or ("d", "i", "t"))
    await asyncio.gather(asyncio.to_thread(guards.warm), asyncio.to_thread(guards.warm))
    assert loads == [1]
