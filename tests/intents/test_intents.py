"""Pair intents: the one gate to chat, private passes, AI personas' answers, blocks, reports."""

import asyncio
import math
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from random import Random

import psycopg
import pytest

from helpers import TEST_DSN, all_
from intents_helpers import (
    TRAILER_ICEBREAKER,
    act_in,
    activity,
    axis,
    chats,
    consents,
    date_status,
    insert_date,
    insert_item,
    insert_trailer,
    intents,
    item_of,
    jobs_of,
    open_chat,
)
from pebblin_core.config import Settings
from pebblin_core.dates.runner import start_date
from pebblin_core.jobs import Priority
from pebblin_core.matching.intents import IntentResult, block, date_allowed, report
from pebblin_core.matching.modes import on_mode_change
from pebblin_core.matching.synthetic import (
    interest_probability,
    response_delay,
    synthetic_interested,
)
from pebblin_core.persona.vectors import nudge
from pebblin_core.recs.picks import PASS_DAYS, compute_picks
from pebblin_worker import handlers
from pebblin_worker.main import run_once

LAT, LON = Settings(_env_file=None).city_center


# --- the pair rule ---


@pytest.mark.parametrize(
    "ma,mb,la,lb,exp",
    [
        ("scout", "scout", 0, 0, True),
        ("ask", "scout", 0, 0, False),
        ("ask", "scout", 1, 0, True),
        ("off", "scout", 1, 1, False),
        ("ask", "ask", 1, 1, True),
        ("ask", "ask", 1, 0, False),
        ("scout", "ask", 0, 1, True),
        ("scout", "off", 0, 0, False),
    ],
)
def test_date_allowed(ma, mb, la, lb, exp):
    assert date_allowed(ma, mb, bool(la), bool(lb)) is exp


# --- likes and the one gate to chat ---


async def test_scout_like_on_plain_is_final(pool, db, people):
    a, b = await people(2)
    first = await act_in(pool, b, a, "interested")  # b was interested in a's trailer
    assert first == IntentResult(chat_id=None, start_short_date=True)

    result = await act_in(pool, a, b, "like")  # a likes b's plain card: one step is enough
    [(chat_id, lo, hi, match_status, chat_status, icebreaker)] = await chats(db)
    assert result == IntentResult(chat_id=chat_id, start_short_date=True)
    assert await intents(db) == {(a, b): "interested", (b, a): "interested"}
    assert (lo, hi, match_status, chat_status, icebreaker) == (a, b, "open", "open", None)
    assert await activity(db, a) == [
        ("liked_you", {"user_id": b}),
        ("chat_opened", {"chat_id": chat_id}),
    ]
    assert await activity(db, b) == [("chat_opened", {"chat_id": chat_id})]


async def test_chat_icebreaker_comes_from_their_short_dates_trailer(pool, db, people):
    a, b = await people(2)
    date_id = await insert_date(db, "short", b, a)
    await insert_trailer(db, date_id)
    await act_in(pool, a, b, "interested")
    result = await act_in(pool, b, a, "interested")
    [(chat_id, *_, icebreaker)] = await chats(db)
    assert result == IntentResult(chat_id, start_short_date=False)  # they had their date
    assert icebreaker == TRAILER_ICEBREAKER

    # Tapping again on an open chat finds it, and tells no one anything new.
    assert await act_in(pool, a, b, "interested") == IntentResult(chat_id, False)
    assert len(await chats(db)) == 1
    assert await activity(db, a) == [("chat_opened", {"chat_id": chat_id})]
    assert await activity(db, b) == [
        ("liked_you", {"user_id": a}),
        ("chat_opened", {"chat_id": chat_id}),
    ]


async def test_ask_like_is_sent_agent(pool, db, people):
    [a] = await people(1, ai_mode="ask")
    [b] = await people(1)
    await act_in(pool, b, a, "interested")

    result = await act_in(pool, a, b, "like")  # "Send my agent"
    assert await intents(db) == {(a, b): "sent_agent", (b, a): "interested"}
    assert result == IntentResult(None, start_short_date=True)  # their agents may meet now
    assert await chats(db) == []

    confirmed = await act_in(pool, a, b, "interested")  # the second step, on the trailer
    [(chat_id, *_)] = await chats(db)
    assert confirmed.chat_id == chat_id
    # A Like afterwards never takes the interest back.
    assert (await act_in(pool, a, b, "like")).chat_id == chat_id
    assert (await intents(db))[(a, b)] == "interested"
    # Sending an agent is not a like they are told about here (Task 23 announces it).
    assert await activity(db, b) == [("chat_opened", {"chat_id": chat_id})]


async def test_off_like_is_interested_but_never_dates(pool, db, people):
    [a] = await people(1, ai_mode="off")
    [b] = await people(1)
    assert await act_in(pool, a, b, "like") == IntentResult(None, start_short_date=False)
    assert await intents(db) == {(a, b): "interested"}

    result = await act_in(pool, b, a, "like")
    [(chat_id, *_, icebreaker)] = await chats(db)
    assert result == IntentResult(chat_id, start_short_date=False)
    assert icebreaker is None


@pytest.mark.parametrize("ask_first", [True, False])
async def test_ask_and_off_mutual_like_opens_the_chat(pool, db, people, ask_first):
    """No date can run with an Off user, so an Ask-me-first Like is plain interest there:
    a mutual like opens the chat (spec 5.3), whoever likes first."""
    [ask] = await people(1, ai_mode="ask")
    [off] = await people(1, ai_mode="off")
    order = [(ask, off), (off, ask)] if ask_first else [(off, ask), (ask, off)]

    first = await act_in(pool, *order[0], "like")
    assert first == IntentResult(None, start_short_date=False)
    second = await act_in(pool, *order[1], "like")

    [(chat_id, *_)] = await chats(db)
    assert second == IntentResult(chat_id, start_short_date=False)
    assert await intents(db) == {(ask, off): "interested", (off, ask): "interested"}


async def test_ask_like_sent_before_the_other_turned_off_becomes_interest(pool, db, people):
    [ask] = await people(1, ai_mode="ask")
    [other] = await people(1)
    await act_in(pool, ask, other, "like")
    assert await intents(db) == {(ask, other): "sent_agent"}
    await db.execute("UPDATE users SET ai_mode = 'off' WHERE id = %s", (other,))

    await act_in(pool, ask, other, "like")

    assert await intents(db) == {(ask, other): "interested"}


async def test_repeated_like_is_idempotent(pool, db, people, persona):
    a, b = await people(2)

    async def updated_at() -> datetime:
        [(at,)] = await all_(
            db, "SELECT updated_at FROM pair_intents WHERE actor_id = %s AND target_id = %s",
            (a, b),
        )
        return at

    assert await act_in(pool, a, b, "like") == IntentResult(None, True)
    first = await updated_at()
    assert await act_in(pool, a, b, "like") == IntentResult(None, True)
    assert await updated_at() == first
    assert await activity(db, b) == [("liked_you", {"user_id": a})]

    for _ in range(2):
        await act_in(pool, a, persona, "like")
    assert len(await jobs_of(db, "synthetic.decide")) == 1


async def test_no_liked_you_from_someone_passed_on(pool, db, people):
    """A person who passed on the actor within the picks' window is not told the actor
    likes them (final review B-MUST); after the window, they are."""
    a, b, c = await people(3)
    await act_in(pool, b, a, "pass")
    await db.execute(
        "INSERT INTO pair_intents (actor_id, target_id, intent, updated_at) "
        "VALUES (%s, %s, 'passed', now() - interval '31 days')",
        (c, a),
    )

    await act_in(pool, a, b, "interested")
    await act_in(pool, a, c, "interested")

    assert await activity(db, b) == []
    assert await activity(db, c) == [("liked_you", {"user_id": a})]


async def test_simultaneous_interest_one_chat(pool, db, people):
    pairs = [tuple(await people(2)) for _ in range(5)]
    taps = [(x, y) for a, b in pairs for x, y in ((a, b), (b, a))]

    results = await asyncio.gather(*(act_in(pool, x, y, "interested") for x, y in taps))

    rows = await chats(db)
    assert sorted((lo, hi) for _, lo, hi, *_ in rows) == sorted(pairs)
    chat_of = {(lo, hi): chat_id for chat_id, lo, hi, *_ in rows}
    for a, b in pairs:
        opened = {r.chat_id for (x, y), r in zip(taps, results) if {x, y} == {a, b}}
        assert opened == {chat_of[(a, b)], None}  # exactly one of the two taps opened it
        for user in (a, b):
            kinds = [kind for kind, _ in await activity(db, user)]
            assert kinds.count("chat_opened") == 1
    [(matches,)] = await all_(db, "SELECT count(*) FROM matches")
    assert matches == len(pairs)


async def test_pass_never_notifies(pool, db, people, persona):
    a, b = await people(2)
    done = await insert_date(db, "short", a, b)
    mine = await insert_item(db, a, b, "trailer", done)
    theirs = await insert_item(db, b, a, "trailer", done)
    async with await psycopg.AsyncConnection.connect(TEST_DSN, autocommit=True) as listener:
        await listener.execute("LISTEN pebblin")
        result = await act_in(pool, a, b, "pass")
        assert await act_in(pool, a, persona, "pass") == IntentResult(None, False)
        notes = [n async for n in listener.notifies(timeout=0.5)]

    assert notes == []
    assert result == IntentResult(None, False)
    assert await intents(db) == {(a, b): "passed", (a, persona): "passed"}
    # Unlinked from the date, so a trailer written for it later cannot bring the card back.
    assert await item_of(db, mine) == ("acted", None)
    assert await item_of(db, theirs) == ("trailer", done)  # nothing changes on their side
    assert await activity(db, b) == []
    assert await jobs_of(db, "synthetic.decide") == []


async def backdate_pass(db, actor: int, days: int) -> None:
    await db.execute(
        "UPDATE pair_intents SET updated_at = updated_at - make_interval(days => %s) "
        "WHERE actor_id = %s AND intent = 'passed'",
        (days, actor),
    )


async def test_no_date_with_someone_who_passed_after_a_failed_date(pool, db, people):
    """The drop's date failed, so both got plain cards. B passed A, then A likes B."""
    a, b = await people(2)
    failed = await insert_date(db, "short", a, b, status="failed", turns=3)
    await insert_item(db, a, b, "plain", failed)
    await insert_item(db, b, a, "plain", failed)
    await act_in(pool, b, a, "pass")

    assert await act_in(pool, a, b, "like") == IntentResult(None, start_short_date=False)
    # Once the pass is older than the picks' window, it no longer stands in the way.
    await backdate_pass(db, b, PASS_DAYS + 1)
    assert await act_in(pool, a, b, "like") == IntentResult(None, start_short_date=True)


async def test_no_date_with_someone_who_passed_after_a_withdrawal(pool, db, people):
    """A switched to Ask-me-first and their trailer was withdrawn. B passed A, then A sends
    their agent."""
    a, b = await people(2)
    done = await insert_date(db, "short", a, b)
    await insert_trailer(db, done)
    b_sees_a = await insert_item(db, b, a, "trailer", done)
    async with pool.connection() as conn:
        await conn.execute("UPDATE users SET ai_mode = 'ask' WHERE id = %s", (a,))
        await on_mode_change(conn, a, consents("scout"), consents("ask"))
    assert await item_of(db, b_sees_a) == ("plain", None)
    await act_in(pool, b, a, "pass")

    assert await act_in(pool, a, b, "like") == IntentResult(None, start_short_date=False)
    assert (await intents(db))[(a, b)] == "sent_agent"


async def test_a_pass_after_the_window_suppresses_again(pool, db, people, vectors):
    near = f"SRID=4326;POINT({LON} {LAT})"
    ranges = {"age_min": 18, "age_max": 99, "max_km": 50, "geo": near}
    [b] = await people(1, gender="woman", interested_in=["man"], **ranges)
    [a] = await people(1, gender="man", interested_in=["woman"], **ranges)
    await vectors(b, self_axis=0, seek_axis=1)
    await vectors(a, self_axis=1, seek_axis=0)

    async def a_picked_for_b() -> bool:
        async with pool.connection() as conn:
            return a in {p.user_id for p in await compute_picks(conn, b, 5, set())}

    assert await a_picked_for_b()
    await act_in(pool, b, a, "pass")
    assert not await a_picked_for_b()
    await backdate_pass(db, b, PASS_DAYS + 1)
    assert await a_picked_for_b()  # the window is over, so a is suggested again
    await act_in(pool, b, a, "pass")
    assert not await a_picked_for_b()  # and passing again starts a new window


async def test_interest_nudges_seek_towards_the_one_liked(pool, db, people, vectors):
    a, b = await people(2)
    [c] = await people(1, ai_mode="ask")
    await vectors(a, self_axis=0, seek_axis=1)
    await vectors(b, self_axis=2, seek_axis=3)
    await vectors(c, self_axis=4, seek_axis=5)

    async def vecs(user_id: int) -> tuple[list[float], list[float]]:
        [(self_vec, seek_vec)] = await all_(
            db, "SELECT self_vec, seek_vec FROM user_vectors WHERE user_id = %s", (user_id,)
        )
        return self_vec.to_list(), seek_vec.to_list()

    await act_in(pool, a, b, "interested")
    moved = nudge(axis(1).to_list(), axis(2).to_list())
    assert (await vecs(a))[1] == pytest.approx(moved)
    assert (await vecs(a))[1][2] > 0  # a step towards who b is
    assert await vecs(b) == (axis(2).to_list(), axis(3).to_list())

    await act_in(pool, a, b, "interested")  # the same interest again: no second step
    assert (await vecs(a))[1] == pytest.approx(moved)

    # Sending an agent, or passing, is not interest.
    await act_in(pool, c, b, "like")
    await act_in(pool, c, a, "pass")
    assert await vecs(c) == (axis(4).to_list(), axis(5).to_list())


# --- AI personas answer ---


class Roll:
    """An rng whose every draw is `value`."""

    def __init__(self, value: float):
        self.value = value

    def random(self) -> float:
        return self.value


async def run_decision(pool, db, deps, monkeypatch, roll: float) -> None:
    monkeypatch.setattr(handlers, "DECIDE_RNG", Roll(roll))
    await db.execute("UPDATE jobs SET run_after = now() WHERE kind = 'synthetic.decide'")
    assert await run_once(pool, deps, "test")
    [(status,)] = await all_(db, "SELECT status FROM jobs WHERE kind = 'synthetic.decide'")
    assert status == "done"


@pytest.mark.parametrize("mode,low,high", [("demo", 3, 15), ("realistic", 5 * 60, 6 * 3600)])
async def test_like_on_persona_queues_one_decision(pool, db, people, persona, mode, low, high):
    [a] = await people(1)
    settings = Settings(_env_file=None, synthetic_mode=mode)
    before = datetime.now(UTC)
    result = await act_in(pool, a, persona, "like", settings=settings)
    after = datetime.now(UTC)

    assert result == IntentResult(None, start_short_date=True)
    [(payload, priority, key, run_after)] = await jobs_of(db, "synthetic.decide")
    assert payload == {"persona": persona, "other": a}
    assert (priority, key) == (Priority.SYNTH_DECIDE, f"synth:{persona}:{a}")
    assert before + timedelta(seconds=low) <= run_after <= after + timedelta(seconds=high)
    assert await activity(db, persona) == []  # a persona has no phone to tell


async def test_persona_interested_opens_chat(pool, db, people, persona, deps, monkeypatch):
    [a] = await people(1)
    await act_in(pool, a, persona, "interested", settings=deps.settings)
    await run_decision(pool, db, deps, monkeypatch, roll=0.0)

    [(chat_id, *_)] = await chats(db)
    assert await intents(db) == {(a, persona): "interested", (persona, a): "interested"}
    # Only that the chat opened: no score, no reason.
    assert await activity(db, a) == [("chat_opened", {"chat_id": chat_id})]
    assert await activity(db, persona) == []  # a persona has no phone to tell


async def test_persona_not_interested_leaves_no_trace(pool, db, people, persona, deps, monkeypatch):
    [a] = await people(1)
    await act_in(pool, a, persona, "interested", settings=deps.settings)
    await run_decision(pool, db, deps, monkeypatch, roll=0.999)

    assert await intents(db) == {(a, persona): "interested"}
    assert await chats(db) == []
    assert await activity(db, a) == []


@pytest.mark.parametrize("roll", [0.0, 0.999])
async def test_persona_answers_an_ask_users_like_once(
    pool, db, people, persona, deps, monkeypatch, roll
):
    [a] = await people(1, ai_mode="ask")
    await act_in(pool, a, persona, "like", settings=deps.settings)  # send my agent
    await run_decision(pool, db, deps, monkeypatch, roll=roll)
    yes = roll == 0.0

    if yes:
        assert await intents(db) == {(a, persona): "sent_agent", (persona, a): "interested"}
        assert await activity(db, a) == [("liked_you", {"user_id": persona})]
    else:
        assert await intents(db) == {(a, persona): "sent_agent"}
        assert await activity(db, a) == []
    assert await chats(db) == []

    # Confirming on the trailer asks no second time: a yes opens the chat at once.
    result = await act_in(pool, a, persona, "interested", settings=deps.settings)
    assert (result.chat_id is not None) is yes
    assert len(await chats(db)) == int(yes)
    assert await jobs_of(db, "synthetic.decide") == []


@pytest.mark.parametrize("take_back", ["pass", "block"])
async def test_persona_skips_a_like_taken_back(
    pool, db, people, persona, deps, monkeypatch, take_back
):
    [a] = await people(1)
    await act_in(pool, a, persona, "interested", settings=deps.settings)
    if take_back == "pass":
        await act_in(pool, a, persona, "pass")
    else:
        async with pool.connection() as conn:
            await block(conn, a, persona)
    await run_decision(pool, db, deps, monkeypatch, roll=0.0)

    assert (persona, a) not in await intents(db)
    assert await chats(db) == []
    assert await activity(db, a) == []


@pytest.mark.parametrize("mode,low,high", [("demo", 0.30, 0.50), ("realistic", 0.05, 0.10)])
def test_synthetic_rates_in_band(mode, low, high):
    rng = Random(2026)
    for score in (-1.0, 0.0, 0.25, 0.5, 0.75, 1.0, 3.0):
        p = interest_probability(score, mode)
        assert low <= p <= high
        rate = sum(synthetic_interested(score, mode, rng) for _ in range(2000)) / 2000
        assert abs(rate - p) < 4 * math.sqrt(p * (1 - p) / 2000), (score, rate)


def test_interest_probability_follows_the_score_inside_the_band():
    assert interest_probability(0.4, "demo") == pytest.approx(0.2 + 0.4 * 0.5)
    assert interest_probability(0.5, "realistic") == pytest.approx(0.02 + 0.5 * 0.12)
    assert interest_probability(0.0, "demo") == 0.30  # clamped up
    assert interest_probability(1.0, "realistic") == 0.10  # clamped down


@pytest.mark.parametrize("mode,low,high", [("demo", 3, 15), ("realistic", 5 * 60, 6 * 3600)])
def test_response_delay_in_band(mode, low, high):
    rng = Random(7)
    delays = [response_delay(mode, rng).total_seconds() for _ in range(2000)]
    assert low <= min(delays) and max(delays) <= high
    assert max(delays) - min(delays) > (high - low) / 2  # spread, not fixed


# --- blocks, unmatching, reports ---


async def test_block_closes_chat_and_withdraws_items(pool, db, pair, people):
    a, b = pair
    await act_in(pool, a, b, "interested")
    chat_id = (await act_in(pool, b, a, "interested")).chat_id
    async with pool.connection() as conn:
        short = await start_date(conn, "short", a, b)
        premiere = await start_date(conn, "premiere", a, b, chat_id=chat_id)
    items = [
        await insert_item(db, a, b, "preparing", short),
        await insert_item(db, b, a, "preparing", short),
    ]
    [c] = await people(1)
    unrelated = await insert_item(db, a, c, "plain")
    told = {user: await activity(db, user) for user in (a, b)}

    for _ in range(2):  # blocking twice is blocking once
        async with pool.connection() as conn:
            await block(conn, b, a)

    assert await all_(db, "SELECT blocker_id, blocked_id FROM blocks") == [(b, a)]
    assert [row[4] for row in await chats(db)] == ["closed"]
    assert [await item_of(db, item) for item in items] == [("withdrawn", None)] * 2
    assert await item_of(db, unrelated) == ("plain", None)
    assert await date_status(db, short) == ("aborted", None)
    assert await date_status(db, premiere) == ("aborted", None)
    assert {user: await activity(db, user) for user in (a, b)} == told  # a block is silent
    # In effect both ways: neither can reach the other again.
    assert await act_in(pool, a, b, "like") == IntentResult(None, False)
    assert await act_in(pool, b, a, "interested") == IntentResult(None, False)
    assert [row[4] for row in await chats(db)] == ["closed"]


async def test_unmatching_is_final(pool, db, people):
    a, b = await people(2)
    await open_chat(db, a, b)
    await db.execute("UPDATE matches SET status = 'unmatched'")
    await db.execute("UPDATE chats SET status = 'closed'")

    await act_in(pool, a, b, "interested")
    assert await act_in(pool, b, a, "interested") == IntentResult(None, False)
    assert [(row[3], row[4]) for row in await chats(db)] == [("unmatched", "closed")]
    assert await activity(db, a) == [] and await activity(db, b) == []


@pytest.fixture
async def reportable(db, people, persona) -> dict:
    """What `a` was shown: a persona's chat message, a short date's turn and its trailer."""
    a, b, c = await people(3)
    chat_id = await open_chat(db, a, persona)
    [(ai_message,)] = await all_(
        db,
        "INSERT INTO messages (chat_id, sender_id, body, is_ai) VALUES (%s, %s, 'Hi!', true) "
        "RETURNING id",
        (chat_id, persona),
    )
    [(own_message,)] = await all_(
        db,
        "INSERT INTO messages (chat_id, sender_id, body) VALUES (%s, %s, 'Hello') RETURNING id",
        (chat_id, a),
    )
    date_id = await insert_date(db, "short", a, b)
    [(turn_id,)] = await all_(
        db, "SELECT id FROM date_turns WHERE date_id = %s AND idx = 1", (date_id,)
    )
    trailer_id = await insert_trailer(db, date_id)
    return {
        "a": a, "b": b, "c": c, "ai_message": ai_message, "own_message": own_message,
        "turn": turn_id, "trailer": trailer_id,
    }


async def test_report_stores_what_the_reporter_was_shown(pool, db, reportable):
    r = reportable
    targets = [
        ("user", r["b"]),
        ("message", r["ai_message"]),
        ("persona_reply", r["ai_message"]),
        ("turn", r["turn"]),
        ("trailer", r["trailer"]),
    ]
    async with pool.connection() as conn:
        ids = [await report(conn, r["a"], kind, target, "felt off") for kind, target in targets]
    assert await all_(
        db, "SELECT id, reporter_id, target_kind, target_id, reason FROM abuse_reports ORDER BY id"
    ) == [(i, r["a"], kind, target, "felt off") for i, (kind, target) in zip(ids, targets)]


@pytest.mark.parametrize(
    "reporter,kind,target",
    [
        ("c", "turn", "turn"),  # someone else's date
        ("c", "trailer", "trailer"),
        ("c", "message", "ai_message"),  # someone else's chat
        ("a", "persona_reply", "own_message"),  # a person wrote it, not a persona
        ("a", "user", "a"),  # themselves
        ("a", "turn", None),  # no such turn
    ],
)
async def test_report_refuses_what_the_reporter_never_saw(
    pool, db, reportable, reporter, kind, target
):
    r = reportable
    async with pool.connection() as conn:
        with pytest.raises(LookupError):
            await report(conn, r[reporter], kind, r[target] if target else 10**9, "spam")
    assert await all_(db, "SELECT id FROM abuse_reports") == []


async def test_report_refuses_an_unknown_kind(pool, reportable):
    async with pool.connection() as conn:
        with pytest.raises(ValueError):
            await report(conn, reportable["a"], "photo", reportable["b"], "spam")


# --- wiring ---


def test_intents_never_import_the_llm():
    """A10: the API will import this module."""
    code = (
        "import sys, pebblin_core.matching.intents; "
        "assert 'pebblin_core.llm' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_synthetic_decide_is_registered():
    assert handlers.HANDLERS["synthetic.decide"] is handlers.synthetic_decide
