"""A card is never left older than the inputs it was built from (A32)."""

import asyncio
import threading
from datetime import date

import pytest

from helpers import all_
from pebblin_core.guards.pii import PiiSpan
from pebblin_core.llm.fake import FakeLLM
from pebblin_core.persona.build import build_date_card, current_input_hash
from pebblin_core.persona.refresh import request_card_build, request_vectors_refresh
from pebblin_core.persona.store import add_never_share, set_field
from pebblin_worker.handlers import Deps
from pebblin_worker.main import run_once


@pytest.fixture
async def uid(db, make_users) -> int:
    [user_id] = await make_users(1, first_name="Asha", birth_date=date(1998, 7, 14))
    await set_prompts(db, user_id, "Infosys canteen is great", "Pineapple on pizza")
    return user_id


async def set_prompts(db, uid, *texts: str) -> None:
    ids = ["perfect_sunday", "argue_about"]
    value = [{"prompt_id": i, "answer": t} for i, t in zip(ids, texts)]
    await set_field(db, uid, "prompts", value, "user")


class HeldLLM(FakeLLM):
    """The first call waits until `release` is set."""

    def __init__(self) -> None:
        super().__init__(["Cheerful."] * 9)
        self.started, self.release = asyncio.Event(), asyncio.Event()

    async def generate_text(self, role, messages):
        self.started.set()
        await self.release.wait()
        return await super().generate_text(role, messages)


async def cards(db) -> list:
    return await all_(db, "SELECT version, provisional, card::text FROM date_cards ORDER BY version")


async def job_rows(db) -> list:
    return await all_(db, "SELECT status, payload->>'provisional', dedupe_key FROM jobs ORDER BY id")


async def test_current_input_hash_follows_the_inputs(db, uid):
    card = await build_date_card(db, uid, FakeLLM(["Cheerful."]), provisional=False)
    assert await current_input_hash(db, uid) == card.hash

    await set_prompts(db, uid, "A long walk")

    assert await current_input_hash(db, uid) != card.hash


async def test_secret_added_during_a_build_is_built_out(pool, db, uid, settings):
    llm = HeldLLM()
    await request_card_build(db, uid, provisional=False)
    running = asyncio.create_task(run_once(pool, Deps(settings, llm=llm), "test"))
    await llm.started.wait()

    await add_never_share(db, uid, [PiiSpan("Infosys", "org", 0, 7, True)])
    llm.release.set()
    assert await running

    (_, _, first), (version, _, latest) = await cards(db)
    assert "Infosys" in first and version == 2 and "Infosys" not in latest
    assert await job_rows(db) == [("done", "false", None)]


async def test_inputs_that_keep_changing_requeue_after_three_builds(pool, db, uid, settings):
    class Restless(FakeLLM):
        async def generate_text(self, role, messages):
            await set_prompts(db, uid, f"answer {len(self.calls)}")
            return await super().generate_text(role, messages)

    llm = Restless(["Cheerful."] * 9)
    await request_card_build(db, uid, provisional=True)

    assert await run_once(pool, Deps(settings, llm=llm), "test")

    [(job_id,), _] = await all_(db, "SELECT id FROM jobs ORDER BY id")
    assert len(llm.calls) == 3
    assert await job_rows(db) == [
        ("done", "true", None),
        ("queued", "true", f"card:{uid}:r{job_id}"),
    ]


async def test_final_request_behind_a_queued_provisional_one(pool, db, uid, settings):
    await request_card_build(db, uid, provisional=True)
    await request_card_build(db, uid, provisional=False)
    await request_card_build(db, uid, provisional=True)  # does not undo the final one
    assert await job_rows(db) == [("queued", "false", f"card:{uid}")]

    assert await run_once(pool, Deps(settings, llm=FakeLLM(["Cheerful."])), "test")

    assert [(v, p) for v, p, _ in await cards(db)] == [(1, False)]


async def test_final_request_behind_a_running_provisional_one(pool, db, uid, settings):
    llm = HeldLLM()
    deps = Deps(settings, llm=llm)
    await request_card_build(db, uid, provisional=True)
    running = asyncio.create_task(run_once(pool, deps, "test"))
    await llm.started.wait()

    await request_card_build(db, uid, provisional=False)
    llm.release.set()
    assert await running
    assert await run_once(pool, deps, "test")

    assert [(v, p) for v, p, _ in await cards(db)] == [(1, False)]


async def test_vectors_requested_during_a_refresh_run_again(pool, db, uid, settings):
    class HeldEmbedder:
        def __init__(self):
            self.started, self.release = threading.Event(), threading.Event()

        def embed(self, texts):
            self.started.set()
            assert self.release.wait(10)
            return [[1.0] * 1024 for _ in texts]

    embedder = HeldEmbedder()
    await request_vectors_refresh(db, uid)
    running = asyncio.create_task(run_once(pool, Deps(settings, embedder=embedder), "test"))
    assert await asyncio.to_thread(embedder.started.wait, 10)

    await request_vectors_refresh(db, uid)
    embedder.release.set()
    assert await running

    assert [(s, k) for s, _, k in await job_rows(db)] == [
        ("done", None),
        ("queued", f"vectors:{uid}"),
    ]
