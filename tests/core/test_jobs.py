import asyncio
import inspect
import logging
from datetime import UTC, datetime, timedelta

import pytest

from helpers import all_
from pebblin_core import jobs
from pebblin_core.config import Settings
from pebblin_core.jobs import (
    Priority,
    claim_next,
    complete,
    enqueue,
    fail,
    recover_at_start,
    recover_stale,
)
from pebblin_worker import handlers, scheduler
from pebblin_worker.handlers import Deps
from pebblin_worker.main import run_once


def _now() -> datetime:
    return datetime.now(UTC)


@pytest.fixture
def deps():
    return Deps(settings=Settings(_env_file=None))


async def _job(conn, job_id):
    [row] = await all_(
        conn,
        "SELECT status, attempts, last_error, run_after, locked_by FROM jobs WHERE id = %s",
        (job_id,),
    )
    return row


def test_priority_values():
    assert {p.name: p.value for p in Priority} == {
        "PREMIERE_TURN": 0,
        "PREMIERE_REVIEW": 5,
        "PERSONA_REPLY": 10,
        "PRACTICE_TURN": 12,
        "STYLE_NOTES": 13,
        "SYNTH_DECIDE": 15,
        "PHOTO": 20,
        "CARD_BUILD": 22,
        "VECTORS_REFRESH": 23,
        "DROP_PREP": 25,
        "SHORT_TURN": 30,
        "TRAILER": 35,
    }


async def test_priority_then_age(db):
    past = _now() - timedelta(minutes=1)
    trailer = await enqueue(db, "t", {}, Priority.TRAILER, run_after=past - timedelta(hours=1))
    newer = await enqueue(db, "p", {}, Priority.PREMIERE_TURN, run_after=past)
    older = await enqueue(db, "p", {}, Priority.PREMIERE_TURN, run_after=past - timedelta(minutes=5))
    claimed = [(await claim_next(db, "w")).id for _ in range(3)]
    assert claimed == [older, newer, trailer]
    assert await claim_next(db, "w") is None


async def test_claim_returns_job_and_marks_it_running(db):
    job_id = await enqueue(db, "photo.tag", {"photo_id": 7}, Priority.PHOTO)
    job = await claim_next(db, "worker-1")
    assert (job.id, job.kind, job.payload, job.priority, job.attempts) == (
        job_id, "photo.tag", {"photo_id": 7}, Priority.PHOTO, 1,
    )
    status, attempts, _, _, locked_by = await _job(db, job_id)
    assert (status, attempts, locked_by) == ("running", 1, "worker-1")


async def test_run_after_respected(db):
    later = _now() + timedelta(minutes=10)
    job_id = await enqueue(db, "x", {}, Priority.PHOTO, run_after=later)
    assert await claim_next(db, "w") is None
    assert (await claim_next(db, "w", now=later + timedelta(seconds=1))).id == job_id


async def test_skip_locked_two_workers(pool):
    async with pool.connection() as conn:
        job_id = await enqueue(conn, "x", {}, Priority.PHOTO)
    async with pool.connection() as first, pool.connection() as second:
        # The first claim is still uncommitted, so only SKIP LOCKED lets the second return.
        async with first.transaction():
            assert (await claim_next(first, "a")).id == job_id
            assert await asyncio.wait_for(claim_next(second, "b"), timeout=5) is None


async def test_dedupe_key(db):
    assert await enqueue(db, "x", {}, Priority.PHOTO, dedupe_key="k")
    assert await enqueue(db, "x", {}, Priority.PHOTO, dedupe_key="k") is None
    job = await claim_next(db, "w")
    assert await enqueue(db, "x", {}, Priority.PHOTO, dedupe_key="k") is None  # still running
    await complete(db, job.id)
    assert await enqueue(db, "x", {}, Priority.PHOTO, dedupe_key="k")
    assert await enqueue(db, "x", {}, Priority.PHOTO)
    assert await enqueue(db, "x", {}, Priority.PHOTO)


async def test_dead_after_three(db, caplog):
    job_id = await enqueue(db, "drop.prepare", {}, Priority.DROP_PREP)
    at = _now()
    for attempt in (1, 2):
        assert (await claim_next(db, "w", now=at)).attempts == attempt
        before = _now()
        await fail(db, job_id, "TimeoutError")
        status, _, last_error, run_after, locked_by = await _job(db, job_id)
        assert (status, last_error, locked_by) == ("queued", "TimeoutError", None)
        backoff = timedelta(seconds=5 * attempt)
        assert backoff - timedelta(seconds=1) < run_after - before < backoff + timedelta(seconds=1)
        at = run_after + timedelta(seconds=1)
    await claim_next(db, "w", now=at)
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        await fail(db, job_id, "TimeoutError")
    assert (await _job(db, job_id))[:2] == ("dead", 3)
    [record] = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert "drop.prepare" in record.getMessage() and "TimeoutError" in record.getMessage()


@pytest.mark.parametrize(
    "kind",
    ["date.turn", "trailer.write", "premiere.review", "persona.reply", "photo.tag",
     "card.build", "style.notes"],
)
async def test_llm_jobs_back_off_longer(db, kind):
    """A model that is loading or swapping needs longer than 5 s: 15 s, then 45 s. Spent
    queued, not running, so it never counts towards a stale job's 5 minutes."""
    job_id = await enqueue(db, kind, {"date_id": 0, "chat_id": 0}, Priority.PHOTO)
    at = _now()
    for attempt, seconds in ((1, 15), (2, 45)):
        assert (await claim_next(db, "w", now=at)).attempts == attempt
        before = _now()
        await fail(db, job_id, "HTTPStatusError")
        status, _, _, run_after, _ = await _job(db, job_id)
        assert status == "queued"
        backoff = timedelta(seconds=seconds)
        assert backoff - timedelta(seconds=1) < run_after - before < backoff + timedelta(seconds=1)
        at = run_after + timedelta(seconds=1)
    assert sum(jobs.LLM_BACKOFF_SECONDS) < jobs.STALE_AFTER.total_seconds()


async def _running_date(db, make_users) -> int:
    a, b = await make_users(2)
    [(date_id,)] = await all_(
        db,
        "INSERT INTO dates (kind, user_a, user_b, scenario_id, spec, status) "
        "VALUES ('short', %s, %s, 'first_hello', '{}', 'running') RETURNING id",
        (a, b),
    )
    return date_id


async def test_dead_date_turn_fails_its_date(db, make_users):
    date_id = await _running_date(db, make_users)
    job_id = await enqueue(db, "date.turn", {"date_id": date_id, "idx": 0}, Priority.SHORT_TURN)
    await claim_next(db, "w")
    await fail(db, job_id, "TimeoutError")  # will be retried: the date is still alive
    assert await all_(db, "SELECT status, ended_at FROM dates") == [("running", None)]
    await claim_next(db, "w", now=_now() + timedelta(minutes=1))
    await fail(db, job_id, "TimeoutError", max_attempts=2)
    [(status, ended_at)] = await all_(db, "SELECT status, ended_at FROM dates")
    assert status == "failed" and ended_at is not None


async def test_dead_date_turn_leaves_an_aborted_date_alone(db, make_users):
    date_id = await _running_date(db, make_users)
    await db.execute("UPDATE dates SET status = 'aborted'")
    job_id = await enqueue(db, "date.turn", {"date_id": date_id, "idx": 0}, Priority.SHORT_TURN)
    await claim_next(db, "w")
    await fail(db, job_id, "TimeoutError", max_attempts=1)
    assert await all_(db, "SELECT status FROM dates") == [("aborted",)]


async def running_for(db, minutes: int) -> None:
    """Every running job started `minutes` ago, on the database's clock."""
    await db.execute(
        "UPDATE jobs SET updated_at = now() - make_interval(mins => %s) "
        "WHERE status = 'running'",
        (minutes,),
    )


async def test_recover_stale(db):
    """After 5 minutes without a heartbeat, on the database's clock (final review B minor):
    the worker's may differ."""
    assert jobs.STALE_AFTER == timedelta(minutes=5)
    job_id = await enqueue(db, "x", {}, Priority.PHOTO)
    await claim_next(db, "w")
    await running_for(db, 4)
    await recover_stale(db)
    assert (await _job(db, job_id))[0] == "running"
    await running_for(db, 6)
    await recover_stale(db)
    status, _, _, _, locked_by = await _job(db, job_id)
    assert (status, locked_by) == ("queued", None)


def test_the_heartbeat_beats_well_inside_the_stale_window():
    """C8: a live job's heartbeat refreshes it every 60 s, so a job of any length stays
    fresh; only a dead worker's job goes 5 minutes without one."""
    from pebblin_worker import main

    assert main.HEARTBEAT_SECONDS == 60
    assert 3 * main.HEARTBEAT_SECONDS < jobs.STALE_AFTER.total_seconds()
    # STALE_AFTER's docstring says why 5 minutes is enough.
    doc = inspect.getsource(jobs).split("STALE_AFTER = ")[1].split('"""')[1]
    assert "heartbeat" in doc and "dead worker" in doc


# --- C8: a heartbeat while a handler runs ---


async def test_a_long_job_with_its_heartbeat_is_not_recovered(pool, db, deps, monkeypatch):
    """A job that has run longer than STALE_AFTER, with the heartbeat beating, stays
    running through the stale sweep and then completes."""
    from pebblin_worker import main

    monkeypatch.setattr(main, "HEARTBEAT_SECONDS", 0.05)
    seen = []

    async def handler(conn, job, got_deps):
        # Claimed longer ago than STALE_AFTER, as a slow editor job would have been.
        await db.execute(
            "UPDATE jobs SET updated_at = now() - %s::interval WHERE id = %s",
            (jobs.STALE_AFTER + timedelta(minutes=1), job.id),
        )
        # Beats meanwhile: wait for one, however busy the machine.
        for _ in range(250):
            [(fresh,)] = await all_(
                db, "SELECT now() - updated_at < interval '1 minute' FROM jobs WHERE id = %s",
                (job.id,),
            )
            if fresh:
                break
            await asyncio.sleep(0.02)
        await recover_stale(db)
        seen.append((await _job(db, job.id))[0])

    monkeypatch.setitem(handlers.HANDLERS, "test.long", handler)
    job_id = await enqueue(db, "test.long", {}, Priority.PHOTO)
    assert await run_once(pool, deps, "w")
    assert seen == ["running"]
    assert (await _job(db, job_id))[:2] == ("done", 1)


async def test_a_job_whose_heartbeat_stopped_is_recovered(pool, db):
    """The worker died: its heartbeat stopped with it, and the sweep takes the job back."""
    from pebblin_worker import main

    job_id = await enqueue(db, "x", {}, Priority.PHOTO)
    await claim_next(db, "w")
    stop = asyncio.Event()
    beat = asyncio.create_task(main.beat(pool, job_id, stop, every=0.05))
    await running_for(db, 6)
    for _ in range(250):  # until a beat lands, however busy the machine
        [(fresh,)] = await all_(
            db, "SELECT now() - updated_at < interval '1 minute' FROM jobs WHERE id = %s",
            (job_id,),
        )
        if fresh:
            break
        await asyncio.sleep(0.02)
    await recover_stale(db)
    assert (await _job(db, job_id))[0] == "running"  # beaten fresh

    stop.set()
    await asyncio.wait_for(beat, 5)  # no beat after this
    await running_for(db, 6)
    await asyncio.sleep(0.2)
    await recover_stale(db)
    assert (await _job(db, job_id))[0::4] == ("queued", None)


async def test_a_beat_only_touches_a_running_job(db):
    job_id = await enqueue(db, "x", {}, Priority.PHOTO)
    await claim_next(db, "w")
    await complete(db, job_id)
    await db.execute("UPDATE jobs SET updated_at = now() - interval '1 hour'")
    await jobs.heartbeat(db, job_id)
    [(age,)] = await all_(db, "SELECT now() - updated_at FROM jobs")
    assert age > timedelta(minutes=59)


@pytest.mark.parametrize("outcome", ["complete", "fail"])
async def test_the_heartbeat_stops_before_complete_or_fail(pool, db, deps, monkeypatch, outcome):
    from pebblin_worker import main

    monkeypatch.setattr(main, "HEARTBEAT_SECONDS", 0.02)
    events: list[str] = []
    real_beat, real_complete, real_fail = jobs.heartbeat, main.complete, main.fail

    async def logged_beat(conn, job_id):
        events.append("beat")
        await real_beat(conn, job_id)

    async def logged_complete(conn, job_id):
        events.append("complete")
        await real_complete(conn, job_id)

    async def logged_fail(conn, job_id, error):
        events.append("fail")
        await real_fail(conn, job_id, error)

    async def handler(conn, job, got_deps):
        for _ in range(250):  # until it has beaten twice, however busy the machine
            if events.count("beat") >= 2:
                break
            await asyncio.sleep(0.02)
        if outcome == "fail":
            raise RuntimeError("boom")

    monkeypatch.setattr(main, "heartbeat", logged_beat)
    monkeypatch.setattr(main, "complete", logged_complete)
    monkeypatch.setattr(main, "fail", logged_fail)
    monkeypatch.setitem(handlers.HANDLERS, "test.beat", handler)
    await enqueue(db, "test.beat", {}, Priority.PHOTO)

    assert await run_once(pool, deps, "w")
    await asyncio.sleep(0.1)  # a beat left running would show up here

    assert events.count("beat") >= 2
    assert events[-1] == outcome and outcome not in events[:-1]


async def test_recover_at_start_takes_back_every_job_another_worker_left_running(
    db, make_users
):
    """At worker start, a job another worker id left running comes back whatever its age;
    one at its last attempt ends dead, as a stale job does. A job the starting worker
    itself holds is left alone. The POC runs one worker, so another id is a stopped one."""
    date_id = await _running_date(db, make_users)
    young = await enqueue(db, "x", {}, Priority.PHOTO)
    await claim_next(db, "host:1")  # a minute ago, say: far from stale
    spent = await enqueue(db, "date.turn", {"date_id": date_id, "idx": 0}, Priority.SHORT_TURN)
    await _claim_times(db, spent, 3)  # by worker "w"
    mine = await enqueue(db, "y", {}, Priority.PHOTO)
    await claim_next(db, "host:2")

    await recover_at_start(db, "host:2")

    assert (await _job(db, young))[0::4] == ("queued", None)
    assert (await _job(db, spent))[:3] == ("dead", 3, "LostJob")
    assert await all_(db, "SELECT status FROM dates") == [("failed",)]
    assert (await _job(db, mine))[0::4] == ("running", "host:2")


async def test_a_delay_counts_on_the_database_clock(db):
    job_id = await enqueue(db, "x", {}, Priority.PHOTO, delay=timedelta(minutes=2))
    [(waits,)] = await all_(db, "SELECT run_after - now() FROM jobs WHERE id = %s", (job_id,))
    assert timedelta(minutes=2) - timedelta(seconds=1) < waits <= timedelta(minutes=2)
    assert await claim_next(db, "w") is None


async def _claim_times(conn, job_id, times):
    """Claim the job `times` times, requeueing it in between as a crash recovery would."""
    for attempt in range(times):
        if attempt:
            await conn.execute("UPDATE jobs SET status = 'queued' WHERE id = %s", (job_id,))
        assert (await claim_next(conn, "w")).attempts == attempt + 1


async def test_stale_job_under_the_limit_is_requeued(db, make_users):
    date_id = await _running_date(db, make_users)
    job_id = await enqueue(db, "date.turn", {"date_id": date_id, "idx": 0}, Priority.SHORT_TURN)
    await _claim_times(db, job_id, 2)
    await running_for(db, 6)
    await recover_stale(db)
    status, attempts, _, _, locked_by = await _job(db, job_id)
    assert (status, attempts, locked_by) == ("queued", 2, None)
    assert await all_(db, "SELECT status FROM dates") == [("running",)]
    assert (await claim_next(db, "w", now=_now() + timedelta(minutes=7))).id == job_id  # no back-off


async def test_stale_job_at_the_limit_is_dead_and_fails_its_date(db, make_users, caplog):
    date_id = await _running_date(db, make_users)
    job_id = await enqueue(db, "date.turn", {"date_id": date_id, "idx": 0}, Priority.SHORT_TURN)
    await _claim_times(db, job_id, 3)
    await running_for(db, 4)
    await recover_stale(db)  # not stale yet
    assert (await _job(db, job_id))[0] == "running"
    await running_for(db, 6)
    with caplog.at_level(logging.WARNING):
        await recover_stale(db)
    status, attempts, last_error, _, locked_by = await _job(db, job_id)
    assert (status, attempts, last_error, locked_by) == ("dead", 3, "StaleJob", None)
    [(date_status, ended_at)] = await all_(db, "SELECT status, ended_at FROM dates")
    assert date_status == "failed" and ended_at is not None
    [record] = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert "date.turn" in record.getMessage() and "StaleJob" in record.getMessage()


async def test_run_once_dispatches_and_completes(pool, deps, monkeypatch):
    seen = []

    async def handler(conn, job, got_deps):
        # A second connection must already see the claim as committed.
        async with pool.connection() as other:
            seen.append((job.payload, got_deps, (await _job(other, job.id))[0]))
        await conn.execute("UPDATE jobs SET last_error = 'handler wrote' WHERE id = %s", (job.id,))

    monkeypatch.setitem(handlers.HANDLERS, "test.ok", handler)
    async with pool.connection() as conn:
        job_id = await enqueue(conn, "test.ok", {"n": 1}, Priority.PHOTO)
    assert await run_once(pool, deps, "w") is True
    assert seen == [({"n": 1}, deps, "running")]
    async with pool.connection() as conn:
        status, _, last_error, _, _ = await _job(conn, job_id)
    assert (status, last_error) == ("done", "handler wrote")
    assert await run_once(pool, deps, "w") is False


async def test_run_once_failure_rolls_back_and_requeues(pool, deps, monkeypatch, caplog):
    async def handler(conn, job, got_deps):
        await conn.execute("UPDATE jobs SET payload = '{}' WHERE id = %s", (job.id,))
        raise ValueError("secret turn text")

    monkeypatch.setitem(handlers.HANDLERS, "test.boom", handler)
    async with pool.connection() as conn:
        job_id = await enqueue(conn, "test.boom", {"n": 1}, Priority.PHOTO)
    with caplog.at_level(logging.WARNING):
        assert await run_once(pool, deps, "w") is True
    async with pool.connection() as conn:
        status, attempts, last_error, _, _ = await _job(conn, job_id)
        [(payload,)] = await all_(conn, "SELECT payload FROM jobs")
    assert (status, attempts, last_error, payload) == ("queued", 1, "ValueError", {"n": 1})
    assert "test.boom" in caplog.text and "secret" not in caplog.text


async def test_run_once_unknown_kind_fails_the_job(pool, deps, caplog):
    async with pool.connection() as conn:
        job_id = await enqueue(conn, "no.such", {}, Priority.PHOTO)
    with caplog.at_level(logging.WARNING):
        assert await run_once(pool, deps, "w") is True
    async with pool.connection() as conn:
        assert (await _job(conn, job_id))[:3] == ("queued", 1, "KeyError")
    assert "no.such" in caplog.text


async def test_tick_runs_registered(pool, deps, monkeypatch, caplog):
    calls = []

    async def broken(*args):
        raise RuntimeError("nope")

    async def record(got_pool, got_deps, now):
        calls.append((got_pool, got_deps, now))

    monkeypatch.setattr(scheduler, "TICKS", [broken, record])
    now = _now()
    with caplog.at_level(logging.ERROR):
        await scheduler.tick(pool, deps, now)
    assert calls == [(pool, deps, now)]  # one failing tick does not stop the rest
    assert "broken" in caplog.text and "RuntimeError" in caplog.text


async def test_tick_recovers_stale_jobs(pool, deps):
    async with pool.connection() as conn:
        job_id = await enqueue(conn, "x", {}, Priority.PHOTO)
        await claim_next(conn, "dead-worker")
        await running_for(conn, 16)
    await scheduler.tick(pool, deps, _now())
    async with pool.connection() as conn:
        assert (await _job(conn, job_id))[0] == "queued"
