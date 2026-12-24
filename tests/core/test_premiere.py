"""The premiere: made when a chat opens, read by the editor, then watched alone or together,
with reactions and a recap computed in code (spec 5.8)."""

import asyncio
import dataclasses
import json
import logging
import math
import subprocess
import sys
from datetime import UTC, date, datetime, timedelta
from random import Random

import psycopg
import pytest
from psycopg.types.json import Jsonb

from drops_helpers import blocked
from helpers import TEST_DSN, all_, save_fresh_card
from pebblin_api.privacy import assert_no_private
from pebblin_core import premiere
from pebblin_core.chat import unmatch
from pebblin_core.config import Settings
from pebblin_core.dates.editor_models import InventedFact, Signals
from pebblin_core.dates.engine import TurnGuards, TurnOutput
from pebblin_core.dates.runner import abort_date
from pebblin_core.dates.scenarios import make_spec
from pebblin_core.geo import snap
from pebblin_core.guards.output import OutputChecker
from pebblin_core.guards.pii import RegexPiiDetector
from pebblin_core.jobs import MAX_ATTEMPTS, Priority
from pebblin_core.llm.fake import FakeLLM
from pebblin_core.locks import lock_pair
from pebblin_core.matching.intents import act, block
from pebblin_core.matching.modes import CONSENT_HANDLERS, Consents, on_consent_change
from pebblin_core.premiere import (
    Gone,
    MomentTurn,
    NotNow,
    ReviewPicks,
    card_status,
    compute_recap,
    current_line,
)
from pebblin_worker import scheduler
from pebblin_worker.handlers import Deps
from pebblin_worker.main import run_once

MUMBAI = snap(19.0760, 72.8777)
SETTINGS = Settings(_env_file=None)
WINDOW = {"invite_seconds": 60, "line_seconds": 3.5}
T0 = datetime(2026, 12, 24, 20, 0, tzinfo=UTC)
NOUNS = (
    "tea coffee rain mangoes trains cricket hiking novels jazz biryani monsoon sunsets "
    "kites lassi chess podcasts museums bicycles samosas puppies gardens rooftops"
).split()


def dt(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def line(i: int) -> TurnOutput:
    """A line that passes every guard and never repeats another. Both sides want to end,
    so a premiere stops at its minimum of 10 turns."""
    return TurnOutput(
        inner_thought=f"private thought {i}",
        response=f"Honestly, {NOUNS[i % len(NOUNS)]} beats {NOUNS[(i + 7) % len(NOUNS)]} any day.",
        interest_delta=1,
        wants_to_end=True,
    )


class NoRisk:
    def score(self, text: str) -> float:
        return 0.0


def worker(llm: FakeLLM) -> Deps:
    guards = TurnGuards(OutputChecker(RegexPiiDetector()), NoRisk(), NoRisk())
    return Deps(SETTINGS, llm=llm, turn_guards=guards)


async def run_all(pool, deps) -> None:
    while await run_once(pool, deps, "test"):
        pass


def consents(watch_together: bool, ai_mode: str = "scout") -> Consents:
    return Consents(photo_analysis=False, ai_mode=ai_mode, watch_together=watch_together)


@pytest.fixture
def people(make_users):
    """`await people(2, ai_mode="off")`: onboarded Scout users with Watch together on."""

    async def make(n: int = 1, **columns) -> list[int]:
        columns = {
            "ai_mode": "scout",
            "watch_together": True,
            "birth_date": date(1998, 7, 14),
            "h3_cell": MUMBAI.h3_cell,
            "onboarding_complete": True,
            **columns,
        }
        return await make_users(n, **columns)

    return make


async def open_chat(db, a: int, b: int, status: str = "open") -> int:
    [(match_id,)] = await all_(
        db,
        "INSERT INTO matches (user_a, user_b, status) VALUES (%s, %s, 'open') RETURNING id",
        (a, b),
    )
    [(chat_id,)] = await all_(
        db, "INSERT INTO chats (match_id, status) VALUES (%s, %s) RETURNING id", (match_id, status)
    )
    return chat_id


async def insert_premiere(
    db, a: int, b: int, *, deltas: list[int] | None = None, status: str = "done",
    reviewed: bool = True, chat_id: int | None = None,
) -> int:
    """A premiere of `a` and `b` as the runner and the editor leave it: one turn per entry
    of `deltas` (the speaker's interest), sides alternating from a."""
    deltas = [0] * 12 if deltas is None else deltas
    chat_id = chat_id or await open_chat(db, a, b)
    spec = make_spec("premiere", Random(1), None, None, scenario="weekend_trip")
    [(date_id,)] = await all_(
        db,
        "INSERT INTO dates (kind, user_a, user_b, scenario_id, spec, status, chat_id) "
        "VALUES ('premiere', %s, %s, %s, %s, %s, %s) RETURNING id",
        (a, b, spec.scenario_id, Jsonb(spec.model_dump(mode="json")), status, chat_id),
    )
    for idx, delta in enumerate(deltas):
        await db.execute(
            "INSERT INTO date_turns (date_id, idx, speaker, response, inner_thought, "
            "interest_delta) VALUES (%s, %s, %s, %s, 'secret', %s)",
            (date_id, idx, "ab"[idx % 2], f"Line {idx}", delta),
        )
    if reviewed:
        await db.execute(
            "INSERT INTO premiere_reviews (date_id, default_moments, ask_in_person, signals) "
            "VALUES (%s, '{2,5,9}', 'Mountains or the sea?', '{\"reciprocity\": 4}')",
            (date_id,),
        )
    return date_id


async def sessions(db) -> list[tuple]:
    return await all_(
        db,
        "SELECT id, date_id, mode, status, invited_by, invited_at, started_at "
        "FROM premiere_sessions ORDER BY id",
    )


async def activity(db, user_id: int) -> list[tuple]:
    return await all_(
        db, "SELECT kind, payload FROM activity WHERE user_id = %s ORDER BY id", (user_id,)
    )


async def live_jobs(db, kind: str) -> list[tuple]:
    return await all_(
        db,
        "SELECT payload, priority, dedupe_key FROM jobs "
        "WHERE kind = %s AND status IN ('queued', 'running') ORDER BY id",
        (kind,),
    )


async def invite(pool, date_id: int, user_id: int, now: datetime):
    async with pool.connection() as conn:
        return await premiere.invite(conn, date_id, user_id, now, **WINDOW)


async def notes_during(coro, prefix: str = "premiere:") -> list[dict]:
    """The NOTIFY messages on `<prefix>*` channels sent while `coro` runs and commits."""
    async with await psycopg.AsyncConnection.connect(TEST_DSN, autocommit=True) as listener:
        await listener.execute("LISTEN pebblin")
        await coro
        notes = [json.loads(n.payload) async for n in listener.notifies(timeout=0.5)]
    return [n for n in notes if n["ch"].startswith(prefix)]


async def unmatch_chat(pool, chat_id: int, user_id: int) -> None:
    async with pool.connection() as conn:
        await unmatch(conn, chat_id, user_id)


async def with_cards(db, date_id: int, a: int, b: int) -> None:
    """Give an inserted premiere the date cards the editor reads."""
    cards = [await save_fresh_card(db, uid) for uid in (a, b)]
    await db.execute(
        "UPDATE dates SET card_a_id = %s, card_b_id = %s WHERE id = %s", (*cards, date_id)
    )


# --- playback timing ---


def test_current_line():
    t0 = T0
    assert current_line(t0, t0 + timedelta(seconds=7.1), 12, 3.5) == 2
    assert current_line(t0, t0 + timedelta(hours=1), 12, 3.5) == 11
    # The lead-in before the first line, A23.
    assert current_line(t0, t0 - timedelta(seconds=2), 12, 3.5) == 0
    assert current_line(t0, t0 + timedelta(seconds=3.5), 12, 3.5) == 1


@pytest.mark.parametrize(
    ("status", "reviewed", "card"),
    [
        ("queued", False, "generating"),
        ("running", False, "generating"),
        ("done", False, "generating"),  # the editor has not read it yet
        ("done", True, "ready"),
        ("failed", False, "unavailable"),
        ("aborted", False, "unavailable"),
    ],
)
def test_card_status(status, reviewed, card):
    assert card_status(status, reviewed) == card


# --- made when the chat opens ---


async def test_chat_open_starts_the_premiere(pool, db, people):
    a, b = await people(2)
    async with pool.connection() as conn:
        await act(conn, a, b, "interested")
    async with pool.connection() as conn:
        result = await act(conn, b, a, "interested")

    [(date_id, kind, user_a, user_b, chat_id, scenario)] = await all_(
        db, "SELECT id, kind, user_a, user_b, chat_id, scenario_id FROM dates"
    )
    assert (kind, chat_id, {user_a, user_b}) == ("premiere", result.chat_id, {a, b})
    assert scenario in ("coffee", "weekend_trip", "mild_disagreement", "hot_takes")
    assert await live_jobs(db, "date.turn") == [
        ({"date_id": date_id, "idx": 0}, Priority.PREMIERE_TURN, f"turn:{date_id}:0")
    ]
    # Asking again changes nothing: one premiere per chat.
    async with pool.connection() as conn:
        assert await premiere.start_premiere(conn, result.chat_id) == date_id
    assert len(await all_(db, "SELECT id FROM dates")) == 1


@pytest.mark.parametrize("off_side", [0, 1])
async def test_premiere_not_started_when_off(pool, db, people, off_side):
    a, b = await people(2)
    off = (a, b)[off_side]
    await db.execute(
        "UPDATE users SET ai_mode = 'off', watch_together = false WHERE id = %s", (off,)
    )
    async with pool.connection() as conn:
        await act(conn, a, b, "interested")
    async with pool.connection() as conn:
        result = await act(conn, b, a, "interested")

    assert result.chat_id is not None  # a mutual like still opens chat (spec 5.3)
    assert await all_(db, "SELECT id FROM dates") == []
    assert await live_jobs(db, "date.turn") == []
    async with pool.connection() as conn:
        assert await premiere.start_premiere(conn, result.chat_id) is None


async def test_a_failed_premiere_can_be_retried(pool, db, people):
    """A29: a failed or aborted premiere no longer holds its chat's one place."""
    a, b = await people(2)
    chat_id = await open_chat(db, a, b)
    async with pool.connection() as conn:
        first = await premiere.start_premiere(conn, chat_id)
    await db.execute("UPDATE dates SET status = 'failed' WHERE id = %s", (first,))
    async with pool.connection() as conn:
        second = await premiere.start_premiere(conn, chat_id)
    async with pool.connection() as conn:
        assert await premiere.start_premiere(conn, chat_id) == second
    assert second != first
    with pytest.raises(psycopg.errors.UniqueViolation):  # one live premiere per chat
        await db.execute(
            "INSERT INTO dates (kind, user_a, user_b, scenario_id, spec, chat_id) "
            "SELECT kind, user_a, user_b, scenario_id, spec, chat_id FROM dates WHERE id = %s",
            (second,),
        )


# --- the editor's review, before anyone sees a line ---


async def test_finished_premiere_is_reviewed_then_announced(pool, db, people):
    [a] = await people(1)
    [persona] = await people(1, is_synthetic=True)
    for uid in (a, persona):
        await save_fresh_card(db, uid)
    chat_id = await open_chat(db, a, persona)
    async with pool.connection() as conn:
        date_id = await premiere.start_premiere(conn, chat_id)

    def review(messages):
        # The editor sees the transcript, never an inner thought.
        assert "private thought" not in json.dumps(messages)
        return premiere_review_draft()

    llm = FakeLLM([*(line(i) for i in range(10)), review])
    deps = worker(llm)
    # Turns first: the review job waits behind them, and runs once the date is done.
    while await live_jobs(db, "date.turn"):
        assert await run_once(pool, deps, "test")
    [(status, n)] = await all_(
        db,
        "SELECT status, (SELECT count(*) FROM date_turns WHERE date_id = d.id) "
        "FROM dates d WHERE id = %s",
        (date_id,),
    )
    assert (status, n) == ("done", 10)
    assert await live_jobs(db, "premiere.review") == [
        ({"date_id": date_id}, Priority.PREMIERE_REVIEW, f"review:{date_id}")
    ]
    assert await activity(db, a) == []  # not ready until the editor has read it

    notes = await notes_during(run_all(pool, deps))

    [(moments, ask, signals)] = await all_(
        db,
        "SELECT default_moments, ask_in_person, signals FROM premiere_reviews "
        "WHERE date_id = %s",
        (date_id,),
    )
    assert moments == [1, 5, 8] and ask == "Mountains or the sea?"
    assert signals == {"reciprocity": 4, "shared_ground": 3, "humour_fit": 2, "friction_handled": 5}
    flagged = await all_(
        db, "SELECT idx FROM date_turns WHERE date_id = %s AND flagged_invented", (date_id,)
    )
    assert flagged == [(3,)]
    # Only the real person is told: a persona has no phone.
    assert await activity(db, a) == [("premiere_ready", {"date_id": date_id, "chat_id": chat_id})]
    assert await activity(db, persona) == []
    assert notes == [{"ch": f"premiere:{date_id}", "status": "ready"}]
    assert len(llm.calls) == 11


def premiere_review_draft():
    from pebblin_core.dates.editor import ReviewDraft

    return ReviewDraft(
        flags=[InventedFact(turn=3, speaker="b", claim="ran a marathon")],
        default_moments=[1, 5, 8],
        ask_in_person="Mountains or the sea?",
        signals=Signals(reciprocity=4, shared_ground=3, humour_fit=2, friction_handled=5),
    )


async def test_no_review_once_the_chat_closed(pool, db, people):
    """Final review B minor: a premiere whose chat was closed (a block, an unmatch) before
    its review ran calls no editor and tells nobody."""
    a, b = await people(2)
    chat_id = await open_chat(db, a, b)
    date_id = await insert_premiere(db, a, b, reviewed=False, chat_id=chat_id)
    await with_cards(db, date_id, a, b)
    await db.execute("UPDATE chats SET status = 'closed' WHERE id = %s", (chat_id,))
    llm = FakeLLM([])  # any model call would raise
    async with pool.connection() as conn:
        await premiere.run_review(conn, date_id, llm, worker(llm).turn_guards)
    assert llm.calls == []
    assert await all_(db, "SELECT date_id FROM premiere_reviews") == []
    assert await activity(db, a) == [] and await activity(db, b) == []


class BlockingEditor(FakeLLM):
    """An editor still reading when one of the pair blocks the other: the block closes the
    chat but has not committed when the review saves."""

    def __init__(self, pool, a: int, b: int):
        super().__init__([premiere_review_draft()])
        self.pool, self.a, self.b = pool, a, b
        self.blocker = None

    async def generate_json(self, *args, **kwargs):
        self.blocker = await self.pool.getconn()
        await self.blocker.execute("UPDATE chats SET status = 'closed'")  # not committed
        return await super().generate_json(*args, **kwargs)


async def test_a_review_saved_while_a_block_commits_tells_nobody(pool, db, people):
    """The review reads the chat `FOR SHARE`: it waits for the closing chat's commit and then
    sees it closed, so no `premiere_ready` reaches someone just blocked."""
    a, b = await people(2)
    chat_id = await open_chat(db, a, b)
    date_id = await insert_premiere(db, a, b, reviewed=False, chat_id=chat_id)
    await with_cards(db, date_id, a, b)
    llm = BlockingEditor(pool, a, b)

    try:
        async with pool.connection() as conn:
            review = asyncio.create_task(
                premiere.run_review(conn, date_id, llm, worker(llm).turn_guards)
            )
            while llm.blocker is None:
                await asyncio.sleep(0.01)
            waited = await blocked(db, conn, review)
            await llm.blocker.commit()
            await review
    finally:
        if llm.blocker is not None:
            await llm.blocker.rollback()  # never leave the chat's row locked
            await pool.putconn(llm.blocker)
    assert waited
    assert await activity(db, a) == [] and await activity(db, b) == []


def test_premiere_eta_counts_the_editor_too():
    """Final review B minor: the turns left, then the editor's swap and its review, with the
    first drop's settings."""
    settings = Settings(_env_file=None)
    found = premiere.Premiere(
        id=1, chat_id=1, users=(1, 2), names=("A", "B"), synthetic=(False, False),
        watch_together=(True, True), status="running", chat_open=True, reviewed=False,
        scenario_id="x", max_turns=12, saved_turns=2,
    )
    seconds = 10 * settings.p50_turn_seconds + settings.editor_swap_seconds
    seconds += settings.trailer_seconds
    assert found.eta_minutes(settings) == math.ceil(seconds / 60) + 1
    done = dataclasses.replace(found, saved_turns=12)
    assert done.eta_minutes(settings) == math.ceil(
        (settings.editor_swap_seconds + settings.trailer_seconds) / 60
    ) + 1


async def test_a_review_runs_once(pool, db, people):
    a, b = await people(2)
    date_id = await insert_premiere(db, a, b)
    async with pool.connection() as conn:
        await premiere.run_review(conn, date_id, FakeLLM([]), worker(FakeLLM([])).turn_guards)
    assert await activity(db, a) == []  # reviewed already: no model call, no push


OLLAMA_DOWN = ConnectionError("Ollama refused the connection")


async def test_a_dead_review_job_fails_the_premiere_at_once(pool, db, people):
    """The editor stays unreachable, so the review job dies. Its premiere fails in the same
    transaction, not 10 minutes later when the sweep would find it, so the retry can start
    the next one."""
    a, b = await people(2)
    chat_id = await open_chat(db, a, b)
    date_id = await insert_premiere(db, a, b, reviewed=False, chat_id=chat_id)
    await with_cards(db, date_id, a, b)
    await db.execute("UPDATE dates SET ended_at = now()")
    async with pool.connection() as conn:
        await premiere.on_premiere_done(conn, date_id)  # as saving the last turn queues it
    editor = FakeLLM([OLLAMA_DOWN] * MAX_ATTEMPTS)

    for _ in range(MAX_ATTEMPTS):  # skipping each back-off
        await db.execute("UPDATE jobs SET run_after = now() WHERE status = 'queued'")
        assert await run_once(pool, worker(editor), "test")

    assert len(editor.calls) == MAX_ATTEMPTS
    assert await all_(db, "SELECT status FROM jobs WHERE kind = 'premiere.review'") == [("dead",)]
    assert await all_(db, "SELECT status, end_reason FROM dates") == [("failed", "no_review")]
    assert await all_(db, "SELECT date_id FROM premiere_reviews") == []
    assert await activity(db, a) == [] and await activity(db, b) == []
    await db.execute(
        "UPDATE dates SET ended_at = now() - %s - interval '1 minute'", (premiere.RETRY_AFTER,)
    )
    async with pool.connection() as conn:  # no sweep needed first
        [retry] = await premiere.retry_failed(conn)
    assert await all_(db, "SELECT id, status FROM dates WHERE id <> %s", (date_id,)) == [
        (retry, "queued")
    ]


async def test_a_review_that_lands_after_the_sweep_stores_nothing(pool, db, people):
    """The sweep fails the premiere while the editor is reading it: the review that comes
    back afterwards is not saved, and nobody is told the premiere is ready."""
    a, b = await people(2)
    chat_id = await open_chat(db, a, b)
    date_id = await insert_premiere(db, a, b, reviewed=False, chat_id=chat_id)
    await with_cards(db, date_id, a, b)
    await db.execute("UPDATE dates SET ended_at = now() - interval '601 seconds'")

    class SweptMeanwhile(FakeLLM):
        async def generate_json(self, *args, **kwargs):
            await premiere.fail_unreviewed(db)
            return await super().generate_json(*args, **kwargs)

    llm = SweptMeanwhile([premiere_review_draft()] * 2)

    async def review() -> None:
        async with pool.connection() as conn:
            await premiere.run_review(conn, date_id, llm, worker(llm).turn_guards)

    notes = await notes_during(review())

    assert llm.calls  # the editor did read it
    assert await all_(db, "SELECT status, end_reason FROM dates") == [("failed", "no_review")]
    assert await all_(db, "SELECT date_id FROM premiere_reviews") == []
    assert await all_(db, "SELECT idx FROM date_turns WHERE flagged_invented") == []
    assert await activity(db, a) == [] and await activity(db, b) == []
    assert notes == []


# --- Watch together ---


async def test_double_invite_one_session(pool, db, people):
    a, b = await people(2)
    date_id = await insert_premiere(db, a, b)

    first, second = await asyncio.gather(invite(pool, date_id, a, T0), invite(pool, date_id, b, T0))

    [row] = await sessions(db)
    assert first.id == second.id == row[0]
    assert row[2:4] == ("together", "inviting")
    inviter = row[4]
    invitee = b if inviter == a else a
    assert await activity(db, invitee) == [
        ("watch_invite", {"date_id": date_id, "session_id": row[0]})
    ]
    assert await activity(db, inviter) == []
    # A third tap returns the same session too.
    assert (await invite(pool, date_id, a, dt(5))).id == row[0]


async def test_join_within_the_window_starts_after_the_lead_in(pool, db, people):
    a, b = await people(2)
    date_id = await insert_premiere(db, a, b)
    session = await invite(pool, date_id, a, T0)

    async with pool.connection() as conn:
        with pytest.raises(NotNow):  # the inviter waits for the other person
            await premiere.join(conn, session.id, a, dt(10), invite_seconds=60)
    notes = await notes_during(join_at(pool, session.id, b, dt(60)))

    [(_, _, _, status, _, invited_at, started_at)] = await sessions(db)
    assert (status, invited_at, started_at) == ("playing", T0, dt(62))
    assert notes == [{"ch": f"premiere:{date_id}", "session": session.id, "status": "playing"}]
    # Joining again, from either phone, returns the session as it is.
    again = await join_at(pool, session.id, a, dt(70))
    assert (again.status, again.started_at) == ("playing", dt(62))


async def join_at(pool, session_id: int, user_id: int, now: datetime):
    async with pool.connection() as conn:
        return await premiere.join(conn, session_id, user_id, now, invite_seconds=60)


async def test_invite_lapses_after_60s(pool, db, people):
    a, b = await people(2)
    date_id = await insert_premiere(db, a, b)
    session = await invite(pool, date_id, a, T0)
    deps = worker(FakeLLM([]))

    await scheduler.tick_lapse(pool, deps, dt(60))
    assert [row[3] for row in await sessions(db)] == ["inviting"]
    assert session.shown_status(dt(60), 60) == "inviting"
    assert session.shown_status(dt(61), 60) == "lapsed"  # as the app sees it at once
    with pytest.raises(Gone):
        await join_at(pool, session.id, b, dt(61))

    assert scheduler.tick_lapse in scheduler.TICKS
    notes = await notes_during(scheduler.tick_lapse(pool, deps, dt(61)))

    assert [row[3] for row in await sessions(db)] == ["lapsed"]
    assert notes == [{"ch": f"premiere:{date_id}", "session": session.id, "status": "lapsed"}]
    # The other person gets a missed-invite entry; the inviter's stream hears the lapse.
    assert await activity(db, b) == [
        ("watch_invite", {"date_id": date_id, "session_id": session.id}),
        ("watch_missed", {"date_id": date_id, "session_id": session.id}),
    ]
    assert await activity(db, a) == []
    # A new tap starts a new invite.
    assert (await invite(pool, date_id, a, dt(90))).id != session.id


async def test_finished_playback_frees_the_session(pool, db, people):
    a, b = await people(2)
    date_id = await insert_premiere(db, a, b)  # 12 lines, 3.5 s each: 42 s
    session = await invite(pool, date_id, a, T0)
    await join_at(pool, session.id, b, dt(1))  # the first line at 3 s
    deps = worker(FakeLLM([]))

    await scheduler.tick_lapse(pool, deps, dt(44.9))
    assert [row[3] for row in await sessions(db)] == ["playing"]
    await scheduler.tick_lapse(pool, deps, dt(45))
    assert [row[3] for row in await sessions(db)] == ["done"]
    assert (await invite(pool, date_id, b, dt(50))).id != session.id


async def test_watch_together_needs_both_and_a_ready_premiere(pool, db, people):
    a, b = await people(2)
    await db.execute("UPDATE users SET watch_together = false WHERE id = %s", (b,))
    date_id = await insert_premiere(db, a, b)
    with pytest.raises(NotNow, match="Watch together isn't available for this chat"):
        await invite(pool, date_id, a, T0)

    c, d = await people(2)
    generating = await insert_premiere(db, c, d, status="running", reviewed=False)
    with pytest.raises(NotNow):
        await invite(pool, generating, c, T0)
    with pytest.raises(LookupError):  # not theirs
        await invite(pool, generating, a, T0)
    assert await sessions(db) == []


async def test_synthetic_auto_joins_with_rule_reactions(pool, db, people):
    [a] = await people(1)
    [persona] = await people(1, is_synthetic=True)
    # The persona is side b, so it speaks at odd turns. Its interest per line:
    # 1: 0, 3: 2 (but flagged as invented), 5: 1, 7: 2, 9: -1, 11: 1.
    deltas = [0, 0, 0, 2, 0, 1, 0, 2, 0, -1, 0, 1]
    date_id = await insert_premiere(db, a, persona, deltas=deltas)
    await db.execute(
        "UPDATE date_turns SET flagged_invented = true WHERE date_id = %s AND idx = 3", (date_id,)
    )

    session = await invite(pool, date_id, a, T0)

    assert (session.status, session.started_at, session.invited_by) == ("playing", dt(2), a)
    reactions = await all_(
        db, "SELECT turn_idx, kind, user_id FROM reactions WHERE date_id = %s ORDER BY turn_idx",
        (date_id,),
    )
    assert reactions == [(1, "so_me", persona), (5, "laugh", persona), (7, "love", persona)]
    assert await activity(db, persona) == [] and await activity(db, a) == []
    # Watching together again adds no second set.
    await db.execute("UPDATE premiere_sessions SET status = 'done'")
    await invite(pool, date_id, a, dt(100))
    assert len(await all_(db, "SELECT id FROM reactions")) == 3


async def test_persona_saves_its_emoji_for_lines_its_interest_rose(pool, db, people):
    [a] = await people(1)
    [persona] = await people(1, is_synthetic=True)
    date_id = await insert_premiere(db, a, persona, deltas=[1, 0, 1, -1, 1, 0])

    await invite(pool, date_id, a, T0)

    reactions = await all_(db, "SELECT turn_idx, kind FROM reactions")
    assert reactions == [(1, "so_me")]  # its interest never rose: no 🥰 or 😂


async def test_watch_together_off_cancels_invite(pool, db, people):
    a, b = await people(2)
    date_id = await insert_premiere(db, a, b)
    session = await invite(pool, date_id, a, T0)
    assert premiere.on_watch_together_change in CONSENT_HANDLERS

    async def switch_off():
        async with pool.connection() as conn:
            await on_consent_change(conn, b, consents(True), consents(False))

    notes = await notes_during(switch_off())

    assert [row[3] for row in await sessions(db)] == ["lapsed"]
    assert notes == [{"ch": f"premiere:{date_id}", "session": session.id, "status": "lapsed"}]
    # Another change leaves sessions alone.
    await invite(pool, date_id, a, dt(5))
    async with pool.connection() as conn:
        await on_consent_change(conn, a, consents(True), consents(True, ai_mode="ask"))
    assert [row[3] for row in await sessions(db)] == ["lapsed", "inviting"]


# --- blocks and closed chats ---


async def test_block_aborts_a_running_premiere(pool, db, people):
    a, b = await people(2)
    running = await insert_premiere(db, a, b, status="running", reviewed=False)
    async with pool.connection() as conn:
        await block(conn, a, b)
    [(status,)] = await all_(db, "SELECT status FROM dates WHERE id = %s", (running,))
    assert status == "aborted"


@pytest.mark.parametrize(("joined", "ended"), [(False, "lapsed"), (True, "done")])
async def test_block_ends_watch_together_and_tells_nobody(pool, db, people, joined, ended):
    a, b = await people(2)
    date_id = await insert_premiere(db, a, b)
    session = await invite(pool, date_id, a, T0)
    if joined:
        await join_at(pool, session.id, b, dt(5))

    async def block_them():
        async with pool.connection() as conn:
            await block(conn, a, b)

    notes = await notes_during(block_them())

    assert [row[3] for row in await sessions(db)] == [ended]
    assert notes == [{"ch": f"premiere:{date_id}", "session": session.id, "status": ended}]
    await scheduler.tick_lapse(pool, worker(FakeLLM([])), dt(120))
    assert await activity(db, b) == [  # no "you missed it" from someone who blocked them
        ("watch_invite", {"date_id": date_id, "session_id": session.id})
    ]
    assert await activity(db, a) == []


async def test_unmatch_aborts_a_premiere_being_made(pool, db, people):
    """Unmatching is final (spec 5.7): the premiere stops, and its date stream hears so."""
    a, b = await people(2)
    chat_id = await open_chat(db, a, b)
    running = await insert_premiere(db, a, b, status="running", reviewed=False, chat_id=chat_id)

    notes = await notes_during(unmatch_chat(pool, chat_id, b), prefix="date:")

    assert await all_(db, "SELECT id, status FROM dates") == [(running, "aborted")]
    assert notes == [{"ch": f"date:{running}", "status": "aborted"}]


@pytest.mark.parametrize(("joined", "ended"), [(False, "lapsed"), (True, "done")])
async def test_unmatch_ends_watch_together_and_tells_nobody(pool, db, people, joined, ended):
    a, b = await people(2)
    chat_id = await open_chat(db, a, b)
    date_id = await insert_premiere(db, a, b, chat_id=chat_id)
    session = await invite(pool, date_id, a, T0)
    if joined:
        await join_at(pool, session.id, b, dt(5))

    notes = await notes_during(unmatch_chat(pool, chat_id, a))

    assert [row[3] for row in await sessions(db)] == [ended]
    assert notes == [{"ch": f"premiere:{date_id}", "session": session.id, "status": ended}]
    await scheduler.tick_lapse(pool, worker(FakeLLM([])), dt(120))
    assert await activity(db, b) == [  # no "you missed it" from someone who unmatched them
        ("watch_invite", {"date_id": date_id, "session_id": session.id})
    ]
    assert await activity(db, a) == []


async def test_unmatch_takes_turns_with_a_premiere_start(pool, db, people):
    """A premiere started under the pair lock, as a chat's opening and the retry start it,
    is not missed by an unmatch that came in meanwhile and left live in a closed chat."""
    a, b = await people(2)
    chat_id = await open_chat(db, a, b)

    async with pool.connection() as starter:
        async with starter.transaction():
            await lock_pair(starter, a, b)
            date_id = await premiere.start_premiere(starter, chat_id)
            unmatching = asyncio.create_task(unmatch_chat(pool, chat_id, a))
            await asyncio.sleep(0.5)
            assert not unmatching.done()  # it waits for the pair
        await unmatching

    assert await all_(db, "SELECT id, status FROM dates") == [(date_id, "aborted")]
    assert await all_(db, "SELECT status FROM chats") == [("closed",)]


async def test_an_invite_in_a_closed_chat_lapses_quietly(pool, db, people):
    """Block and unmatch close the sessions themselves; any invite left in a closed chat
    still lapses without a push."""
    a, b = await people(2)
    date_id = await insert_premiere(db, a, b)
    session = await invite(pool, date_id, a, T0)
    await db.execute("UPDATE chats SET status = 'closed'")

    await scheduler.tick_lapse(pool, worker(FakeLLM([])), dt(61))

    assert [row[3] for row in await sessions(db)] == ["lapsed"]
    assert await activity(db, b) == [
        ("watch_invite", {"date_id": date_id, "session_id": session.id})
    ]


@pytest.mark.parametrize("how", ["closed_chat", "aborted"])
async def test_a_gone_premiere_refuses_invites_and_reactions(pool, db, people, how):
    a, b = await people(2)
    date_id = await insert_premiere(db, a, b)
    session = await invite(pool, date_id, a, T0)
    if how == "closed_chat":  # as a block or an unmatch leaves it
        await db.execute("UPDATE chats SET status = 'closed'")
    else:
        await db.execute("UPDATE dates SET status = 'running' WHERE id = %s", (date_id,))
        async with pool.connection() as conn:
            await abort_date(conn, date_id)

    with pytest.raises(Gone):
        await invite(pool, date_id, b, dt(1))
    with pytest.raises(Gone):
        await join_at(pool, session.id, b, dt(1))
    async with pool.connection() as conn:
        with pytest.raises(Gone):
            await premiere.add_reaction(conn, date_id, a, 0, "laugh")
    assert await all_(db, "SELECT id FROM reactions") == []


# --- a premiere that fails, and the next try ---


async def premiere_rows(db, chat_id: int) -> list[tuple]:
    return await all_(
        db, "SELECT status FROM dates WHERE chat_id = %s AND kind = 'premiere' ORDER BY id",
        (chat_id,),
    )


async def test_a_review_that_never_finishes_fails_the_premiere(pool, db, people):
    users = await people(8)
    pairs = iter(zip(users[::2], users[1::2]))
    deps = worker(FakeLLM([]))
    stuck = await insert_premiere(db, *next(pairs), reviewed=False)  # its review job died
    waiting = await insert_premiere(db, *next(pairs), reviewed=False)  # its job is queued
    never = await insert_premiere(db, *next(pairs), reviewed=False)  # no review job saved
    reviewed = await insert_premiere(db, *next(pairs))
    for date_id, status in [(stuck, "dead"), (waiting, "queued")]:
        await db.execute(
            "INSERT INTO jobs (kind, payload, priority, status) "
            "VALUES ('premiere.review', %s, %s, %s)",
            (Jsonb({"date_id": date_id}), Priority.PREMIERE_REVIEW, status),
        )

    async def since_the_end(seconds: int) -> None:
        """Move the dates' end `seconds` back on the database's clock, and the end of the
        stuck review job 300 s after it (final review B minor: no laptop clock)."""
        await db.execute(
            "UPDATE dates SET ended_at = now() - make_interval(secs => %s)", (seconds,)
        )
        await db.execute(
            "UPDATE jobs SET updated_at = now() - make_interval(secs => %s) "
            "WHERE status = 'dead'",
            (seconds - 300,),
        )

    await since_the_end(599)
    await scheduler.tick_premiere_retry(pool, deps, datetime.now(UTC))
    assert await all_(db, "SELECT status FROM dates ORDER BY id") == [("done",)] * 4

    await since_the_end(601)  # 10 min after it ended
    await scheduler.tick_premiere_retry(pool, deps, datetime.now(UTC))
    assert await all_(db, "SELECT id, status FROM dates ORDER BY id") == [
        (stuck, "done"), (waiting, "done"), (never, "failed"), (reviewed, "done")
    ]
    assert scheduler.tick_premiere_retry in scheduler.TICKS
    await since_the_end(901)  # 10 min after its job died
    await scheduler.tick_premiere_retry(pool, deps, T0)  # the laptop's clock plays no part
    [(status, ended)] = await all_(
        db,
        "SELECT status, ended_at BETWEEN now() - interval '5 seconds' AND now() "
        "FROM dates WHERE id = %s",
        (stuck,),
    )
    assert (status, ended) == ("failed", True)
    assert [s for (s,) in await all_(db, "SELECT status FROM dates WHERE id = %s", (waiting,))] == [
        "done"
    ]


async def test_a_failed_premiere_is_tried_again_up_to_three_times(pool, db, people):
    a, b = await people(2)
    chat_id = await open_chat(db, a, b)
    deps = worker(FakeLLM([]))
    async with pool.connection() as conn:
        await premiere.start_premiere(conn, chat_id)

    async def fail_newest(seconds_ago: int) -> None:
        await db.execute(
            "UPDATE dates SET status = 'failed', ended_at = now() - make_interval(secs => %s) "
            "WHERE id = (SELECT max(id) FROM dates WHERE chat_id = %s)",
            (seconds_ago, chat_id),
        )

    now = datetime.now(UTC)
    await fail_newest(599)
    await scheduler.tick_premiere_retry(pool, deps, now)
    assert await premiere_rows(db, chat_id) == [("failed",)]
    await fail_newest(601)
    await scheduler.tick_premiere_retry(pool, deps, now)
    assert await premiere_rows(db, chat_id) == [("failed",), ("queued",)]
    [(payload,)] = await all_(
        db, "SELECT payload FROM jobs WHERE kind = 'date.turn' AND status = 'queued' "
        "ORDER BY id DESC LIMIT 1"
    )
    assert payload["date_id"] == (await all_(db, "SELECT max(id) FROM dates"))[0][0]

    await fail_newest(601)
    await scheduler.tick_premiere_retry(pool, deps, now)
    assert await premiere_rows(db, chat_id) == [("failed",), ("failed",), ("queued",)]
    await fail_newest(7000)
    await scheduler.tick_premiere_retry(pool, deps, now)
    assert await premiere_rows(db, chat_id) == [("failed",)] * 3  # no fourth try


@pytest.mark.parametrize("how", ["closed_chat", "aborted"])
async def test_no_retry_after_a_closed_chat_or_an_abort(pool, db, people, how):
    a, b = await people(2)
    chat_id = await open_chat(db, a, b)
    status = "aborted" if how == "aborted" else "failed"
    await insert_premiere(db, a, b, status=status, reviewed=False, chat_id=chat_id)
    await db.execute("UPDATE dates SET ended_at = now() - interval '1 hour'")
    if how == "closed_chat":
        await db.execute("UPDATE chats SET status = 'closed'")

    await scheduler.tick_premiere_retry(pool, worker(FakeLLM([])), datetime.now(UTC))

    assert await premiere_rows(db, chat_id) == [(status,)]


async def failed_premiere_chats(db, users: list[int]) -> list[int]:
    """An open chat for each two of `users`, whose premiere failed an hour ago."""
    chats = []
    for a, b in zip(users[::2], users[1::2]):
        chats.append(chat_id := await open_chat(db, a, b))
        await insert_premiere(db, a, b, status="failed", reviewed=False, chat_id=chat_id)
    await db.execute("UPDATE dates SET ended_at = now() - interval '1 hour'")
    return chats


async def test_a_retry_takes_turns_with_a_block(pool, db, people):
    """A block holds the pair lock while it reads the pair's live dates and closes their
    chat. The retry waits for it, then finds the chat closed: no premiere slips past."""
    a, b = await people(2)
    [chat_id] = await failed_premiere_chats(db, [a, b])

    async def retry() -> list[int]:
        async with pool.connection() as conn:
            return await premiere.retry_failed(conn)

    async with pool.connection() as blocker:
        async with blocker.transaction():
            await lock_pair(blocker, a, b)  # first, as `block` takes it
            retrying = asyncio.create_task(retry())
            await asyncio.sleep(0.5)
            assert not retrying.done()  # it waits for the pair
            await block(blocker, a, b)
        assert await retrying == []

    assert await premiere_rows(db, chat_id) == [("failed",)]


async def test_one_failing_retry_does_not_stall_the_rest(pool, db, people, monkeypatch, caplog):
    broken, fine = await failed_premiere_chats(db, await people(4))
    start = premiere.start_premiere

    async def start_or_raise(conn, chat_id: int) -> int | None:
        if chat_id == broken:
            raise RuntimeError("a turn's text")
        return await start(conn, chat_id)

    monkeypatch.setattr(premiere, "start_premiere", start_or_raise)
    with caplog.at_level(logging.WARNING, logger="pebblin_core.premiere"):
        async with pool.connection() as conn:
            started = await premiere.retry_failed(conn)

    assert await premiere_rows(db, broken) == [("failed",)]
    assert await premiere_rows(db, fine) == [("failed",), ("queued",)]
    assert len(started) == 1
    assert f"chat {broken}" in caplog.text and "RuntimeError" in caplog.text
    assert "a turn's text" not in caplog.text  # the class name only


# --- reactions ---


async def test_not_me_feeds_the_style_notes(pool, db, people):
    a, b = await people(2)
    date_id = await insert_premiere(db, a, b)

    async def react(turn_idx, kind):
        async with pool.connection() as conn:
            return await premiere.add_reaction(conn, date_id, a, turn_idx, kind)

    notes = await notes_during(react(2, "not_me"))
    again = await react(2, "not_me")
    await react(2, "laugh")

    [(reaction_id,)] = await all_(
        db, "SELECT id FROM reactions WHERE kind = 'not_me'"
    )
    assert again == reaction_id
    assert notes == [{"ch": f"premiere:{date_id}", "reaction": reaction_id}]
    assert await all_(db, "SELECT user_id, date_id, turn_idx, reason FROM agent_corrections") == [
        (a, date_id, 2, "not_me")
    ]
    assert await live_jobs(db, "style.notes") == [
        ({"user_id": a}, Priority.STYLE_NOTES, f"style:{a}")
    ]


async def test_reactions_need_a_reviewed_premiere(pool, db, people):
    a, b, stranger = await people(3)
    date_id = await insert_premiere(db, a, b, reviewed=False)
    async with pool.connection() as conn:
        with pytest.raises(NotNow):
            await premiere.add_reaction(conn, date_id, a, 0, "laugh")
        with pytest.raises(LookupError):
            await premiere.add_reaction(conn, date_id, stranger, 0, "laugh")
    assert await all_(db, "SELECT id FROM reactions") == []


# --- the recap ---


def test_recap_no_llm_and_no_private():
    turns = [MomentTurn(i, "Asha" if i % 2 == 0 else "Ravi", f"Line {i}") for i in range(12)
             if i != 4]  # 4 is flagged or withheld: never a moment
    picks = ReviewPicks(default_moments=[9, 2, 5], ask_in_person="Mountains or the sea?")

    # No reactions yet: the editor's picks, in its order.
    recap = compute_recap([], picks, turns)
    assert [m.turn_idx for m in recap.moments] == [9, 2, 5]
    assert recap.ask_in_person == "Mountains or the sea?"
    assert recap.moments[0].model_dump() == {
        "turn_idx": 9, "speaker_name": "Ravi", "text": "Line 9", "reactions": {}
    }

    # Most reacted first; a tie goes to the editor's order; picks fill the rest.
    reactions = [(7, "laugh"), (7, "love"), (7, "so_me"), (2, "laugh"), (5, "love"),
                 (4, "love"), (4, "love"), (4, "love"), (4, "love")]
    recap = compute_recap(reactions, picks, turns)
    assert [m.turn_idx for m in recap.moments] == [7, 2, 5]
    assert recap.moments[0].reactions == {"laugh": 1, "love": 1, "so_me": 1}
    recap = compute_recap([(1, "cringe"), (3, "laugh")], picks, turns)
    assert [m.turn_idx for m in recap.moments] == [1, 3, 9]

    payload = recap.model_dump()
    assert_no_private(payload)
    assert set(payload) == {"moments", "ask_in_person"}  # no score, no verdict

    # Computed in code: the module the API imports pulls in no model code.
    code = (
        "import pebblin_core.premiere, sys; "
        "assert 'pebblin_core.llm' not in sys.modules and 'spacy' not in sys.modules"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
