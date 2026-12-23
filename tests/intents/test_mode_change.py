"""Switching to Off or Ask-me-first withdraws the user's trailers at once (spec 5.3)."""

import pytest

from helpers import all_
from intents_helpers import (
    chats,
    consents,
    date_status,
    insert_date,
    insert_item,
    insert_trailer,
    item_of,
    jobs_of,
    open_chat,
    trailer_count,
    turn_count,
)
from pebblin_core.dates.runner import start_date
from pebblin_core.matching.modes import CONSENT_HANDLERS, on_mode_change
from pebblin_worker.main import run_once


async def start_running_short_date(pool, deps, a: int, b: int) -> int:
    async with pool.connection() as conn:
        date_id = await start_date(conn, "short", a, b)
    for _ in range(2):
        assert await run_once(pool, deps, "test")
    return date_id


async def change_mode(pool, user_id: int, old: str, new: str) -> None:
    async with pool.connection() as conn:
        await on_mode_change(conn, user_id, consents(old), consents(new))


async def test_mode_change_aborts_running_date(pool, db, pair, deps, fake_llm):
    a, b = pair
    d = await start_running_short_date(pool, deps, a, b)
    assert await date_status(db, d) == ("running", None) and await turn_count(db, d) == 2
    mine = await insert_item(db, a, b, "preparing", d)
    theirs = await insert_item(db, b, a, "preparing", d)

    await change_mode(pool, a, "scout", "ask")

    assert await date_status(db, d) == ("aborted", "withdrawn")
    assert await turn_count(db, d) == 0
    assert await item_of(db, theirs) == ("plain", None)
    assert await item_of(db, mine) == ("plain", None)
    # Its queued turn finds the date stopped, and nothing more is generated or saved.
    assert await run_once(pool, deps, "test")
    assert await turn_count(db, d) == 0 and len(fake_llm.calls) == 2
    assert await jobs_of(db, "date.turn") == []


@pytest.mark.parametrize("new", ["off", "ask"])
async def test_mode_change_withdraws_finished_trailers(pool, db, people, new):
    a, b, c = await people(3)
    done = await insert_date(db, "short", b, a)
    await insert_trailer(db, done)
    failed = await insert_date(db, "short", a, c, status="failed", turns=3)
    b_sees_a = await insert_item(db, b, a, "trailer", done)
    a_sees_b = await insert_item(db, a, b, "acted", done)
    a_sees_c = await insert_item(db, a, c, "plain", failed)

    await change_mode(pool, a, "scout", new)

    assert await date_status(db, done) == ("aborted", "withdrawn")
    assert await date_status(db, failed) == ("failed", None)
    assert (await turn_count(db, done), await turn_count(db, failed)) == (0, 0)
    assert await trailer_count(db, done) == 0
    assert await item_of(db, b_sees_a) == ("plain", None)  # the trailer card is a plain card again
    assert await item_of(db, a_sees_b) == ("acted", None)  # what was acted on stays so
    assert await item_of(db, a_sees_c) == ("plain", None)
    # The withdrawn date no longer counts as theirs, so the pair may have a new one later.
    async with pool.connection() as conn:
        assert await start_date(conn, "short", a, b) != done


async def test_open_chat_survives_mode_change(pool, db, people):
    a, b, c = await people(3)
    chat_id = await open_chat(db, a, b)
    short = await insert_date(db, "short", a, b)
    await insert_trailer(db, short)
    premiere = await insert_date(db, "premiere", a, b, status="running", turns=4, chat_id=chat_id)
    kept = await insert_item(db, b, a, "trailer", short)
    other = await insert_date(db, "short", c, a)
    await insert_trailer(db, other)
    withdrawn = await insert_item(db, c, a, "trailer", other)

    await change_mode(pool, a, "scout", "off")

    assert await date_status(db, short) == ("done", None)
    assert (await turn_count(db, short), await trailer_count(db, short)) == (6, 1)
    assert await date_status(db, premiere) == ("running", None)
    assert await turn_count(db, premiere) == 4
    assert await item_of(db, kept) == ("trailer", short)
    assert [row[4] for row in await chats(db)] == ["open"]
    # Without a chat, the same switch withdraws.
    assert await date_status(db, other) == ("aborted", "withdrawn")
    assert await item_of(db, withdrawn) == ("plain", None)


@pytest.mark.parametrize(
    "old,new", [("ask", "scout"), ("off", "scout"), ("scout", "scout"), ("ask", "ask")]
)
async def test_only_a_switch_to_off_or_ask_withdraws(pool, db, people, old, new):
    a, b = await people(2)
    done = await insert_date(db, "short", a, b)
    await insert_trailer(db, done)
    item = await insert_item(db, b, a, "trailer", done)

    async with pool.connection() as conn:  # photo analysis changes; the mode may not
        await on_mode_change(conn, a, consents(old), consents(new, photo_analysis=True))

    assert await date_status(db, done) == ("done", None)
    assert (await turn_count(db, done), await trailer_count(db, done)) == (6, 1)
    assert await item_of(db, item) == ("trailer", done)


async def test_saving_consents_withdraws_trailers(client, db, token, people):
    """Registered in CONSENT_HANDLERS, so `PUT /me/consents` runs it."""
    assert on_mode_change in CONSENT_HANDLERS
    headers = {"Authorization": f"Bearer {token}"}
    body = {"photo_analysis": False, "ai_mode": "scout", "watch_together": False}
    (await client.put("/me/consents", json=body, headers=headers)).raise_for_status()
    [(me,)] = await all_(db, "SELECT id FROM users WHERE username = 'tester'")
    [b] = await people(1)
    done = await insert_date(db, "short", me, b)
    await insert_trailer(db, done)
    item = await insert_item(db, b, me, "trailer", done)

    switched = {**body, "ai_mode": "ask"}
    (await client.put("/me/consents", json=switched, headers=headers)).raise_for_status()

    assert await date_status(db, done) == ("aborted", "withdrawn")
    assert await trailer_count(db, done) == 0
    assert await item_of(db, item) == ("plain", None)
