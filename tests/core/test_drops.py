"""The daily Date Drop: preparation, mirror items, batch trailers, delivery, first drop,
expiry, acting on cards and "Likes you" (spec 5.5, A20, A21)."""

import asyncio
import logging
import math
from datetime import UTC, date, datetime, timedelta

import pytest
from psycopg.types.json import Jsonb

from drops_helpers import (
    activity,
    at,
    drop_row,
    insert_date,
    insert_drop,
    insert_item,
    insert_trailer,
    item,
    items_of,
    jobs_of,
    make_person,
    open_chat,
    run_due,
    set_intent,
    worker,
)
from helpers import all_, save_fresh_card
from pebblin_core import drops
from pebblin_core.dates.trailers import enqueue_trailer, on_short_done
from pebblin_core.jobs import MAX_ATTEMPTS, Priority, enqueue, fail
from pebblin_core.llm.fake import FakeLLM
from pebblin_worker import scheduler
from pebblin_worker.handlers import HANDLERS
from pebblin_worker.main import run_once

NOW = datetime.now(UTC)


@pytest.fixture
def person(make_users, db):
    """`await person("Ravi", ai_mode="ask")`: a man of 29 in Mumbai, seeking women."""

    async def make(first_name: str, **columns) -> int:
        return await make_person(make_users, db, first_name, **columns)

    return make


@pytest.fixture
async def tess(person) -> int:
    """A real tester: a woman of 29 in Mumbai, seeking men, scouting."""
    return await person("Tess", gender="woman", interested_in=("man",))


async def persona(person, name: str = "Arun") -> int:
    return await person(name, is_synthetic=True)


async def prepare(db, user_id: int, day: date | None = None, now: datetime = NOW) -> int:
    return await drops.prepare_drop(db, user_id, day or date.today(), now)


async def todays_drop(db, user_id: int) -> int:
    [(drop_id,)] = await all_(
        db, "SELECT id FROM drops WHERE user_id = %s AND day = %s", (user_id, date.today())
    )
    return drop_id


async def tick(db, fn, now: datetime) -> None:
    await fn(db, drops.Settings(_env_file=None), now)


async def blocked(db, conn, task: asyncio.Task) -> bool:
    """Whether `task`, running on `conn`, comes to wait on a lock (True) or ends first."""
    for _ in range(200):
        if task.done():
            return False
        [(waiting,)] = await all_(
            db, "SELECT wait_event_type = 'Lock' FROM pg_stat_activity WHERE pid = %s",
            (conn.info.backend_pid,),
        )
        if waiting:
            return True
        await asyncio.sleep(0.02)
    raise AssertionError("the task neither ended nor waited on a lock")


# --- preparing ---


async def test_top_up_to_five(db, person, tess):
    old = [await person(f"Old {i}") for i in range(2)]
    yesterday = await insert_drop(db, tess, day=date.today() - timedelta(days=1))
    for target in old:
        await insert_item(db, tess, target, drop_id=yesterday)
    new = {await persona(person, f"Persona {i}") for i in range(6)}

    assert await prepare(db, tess) == 3

    items = await items_of(db, tess)
    drop_id = await todays_drop(db, tess)
    assert len(items) == 5
    assert {t for t, (_, d, _) in items.items() if d == drop_id} <= new  # nobody twice
    [(expires,)] = await all_(
        db, "SELECT DISTINCT expires_at FROM drop_items WHERE drop_id = %s", (drop_id,)
    )
    assert expires == NOW + timedelta(days=7)


async def test_a_full_list_gets_an_empty_drop(db, person, tess):
    yesterday = await insert_drop(db, tess, day=date.today() - timedelta(days=1))
    for i in range(5):
        await insert_item(db, tess, await persona(person, f"Old {i}"), drop_id=yesterday)
    await persona(person, "New")

    assert await prepare(db, tess) == 0

    drop_id = await todays_drop(db, tess)
    assert await drop_row(db, drop_id) == (False, False)
    await tick(db, drops.tick_deliver, at(21, 0))
    assert await drop_row(db, drop_id) == (True, True)
    assert await activity(db, tess) == []  # nothing new to show: no drop_ready


async def test_dates_start_only_where_the_pair_rule_allows(db, person, tess):
    arun = await persona(person, "Arun")
    off = await person("Omar", ai_mode="off")
    ask = await person("Ajay", ai_mode="ask")
    ask_liked = await person("Ashok", ai_mode="ask")
    await set_intent(db, ask_liked, tess, "sent_agent")

    assert await prepare(db, tess) == 4

    items = await items_of(db, tess)
    for target in (arun, ask_liked):
        status, _, date_id = items[target]
        assert status == "preparing" and date_id is not None
    assert items[off][0::2] == ("plain", None)
    assert items[ask][0::2] == ("plain", None)
    dates = await all_(db, "SELECT kind, status FROM dates ORDER BY id")
    assert dates == [("short", "queued")] * 2
    assert len(await jobs_of(db, "date.turn")) == 2


async def test_a_pair_with_a_trailer_shows_it_again(db, person, tess):
    """Someone suggested again after their card expired: their date has its trailer."""
    arun = await persona(person)
    d = await insert_date(db, tess, arun)
    await insert_trailer(db, d)

    assert await prepare(db, tess) == 1

    assert (await items_of(db, tess))[arun][0::2] == ("trailer", d)
    assert await all_(db, "SELECT count(*) FROM dates") == [(1,)]


async def test_a_pick_already_in_the_list_starts_no_date(db, person, tess):
    """Someone added to the list meanwhile (by another tester's pick): no item, no date."""
    arun = await persona(person)
    await insert_item(db, tess, arun)
    drop_id = await insert_drop(db, tess, delivered=False, prepared=False)

    added = await drops._add_pick(db, drop_id, tess, "scout", arun, NOW + timedelta(days=7))

    assert added is False
    assert await all_(db, "SELECT count(*) FROM dates") == [(0,)]
    assert await jobs_of(db, "date.turn") == []


async def test_a_liked_person_is_not_picked_again(db, person, tess):
    liked = await persona(person, "Liked")
    other = await persona(person, "Other")
    await set_intent(db, tess, liked, "interested")

    assert await prepare(db, tess) == 1

    assert set(await items_of(db, tess)) == {other}


async def test_one_drop_a_day_for_real_onboarded_users_only(db, person, tess):
    synthetic = await persona(person, "Synth")
    newcomer = await person("Nina", gender="woman", interested_in=("man",),
                            onboarding_complete=False)

    assert await prepare(db, tess) == 1  # Synth
    assert await prepare(db, tess) == 0  # today's drop is made

    assert await prepare(db, synthetic) == 0
    assert await prepare(db, newcomer) == 0
    assert await all_(db, "SELECT user_id FROM drops") == [(tess,)]


async def test_items_expire_after_7_days(db, person, tess):
    await persona(person)
    await prepare(db, tess, now=NOW)

    await tick(db, drops.tick_expire, NOW + timedelta(days=7) - timedelta(minutes=1))
    assert [s for s, _, _ in (await items_of(db, tess)).values()] == ["preparing"]

    await tick(db, drops.tick_expire, NOW + timedelta(days=7))
    assert [s for s, _, _ in (await items_of(db, tess)).values()] == ["expired"]


# --- mirror items for real testers (A20) ---


async def test_mirror_item_for_real_tester(db, person, tess):
    ravi = await person("Ravi")
    full = await person("Kiran")
    for i in range(5):
        other = await person(f"Woman {i}", gender="woman", interested_in=("man",))
        await insert_item(db, full, other)
    passer = await person("Vikram")
    await set_intent(db, passer, tess, "passed", days_ago=40)  # outside the picks' window
    has_card = await person("Arjun")
    old_card = await insert_item(db, has_card, tess)
    arun = await persona(person)

    assert await prepare(db, tess) == 5

    mine = await items_of(db, tess)
    status, _, date_id = mine[ravi]
    assert status == "preparing"
    assert (await items_of(db, ravi))[tess] == ("preparing", None, date_id)  # same date
    assert tess not in await items_of(db, full)  # no free slot
    assert await items_of(db, passer) == {}  # passed on Tess, even long ago
    assert await item(db, old_card) == ("plain", mine[has_card][2])  # waits on the date
    assert await all_(db, "SELECT count(*) FROM drop_items WHERE user_id = %s", (arun,)) == [(0,)]


async def test_no_mirror_item_for_a_blocked_pair(db, person, tess):
    """The picks leave out blocked pairs; the mirror check stands alone as well."""
    ravi = await person("Ravi")
    await db.execute("INSERT INTO blocks (blocker_id, blocked_id) VALUES (%s, %s)", (ravi, tess))
    await drops._add_mirror(db, ravi, tess, "plain", None, NOW)
    await drops._add_mirror(db, tess, ravi, "plain", None, NOW)
    assert await all_(db, "SELECT count(*) FROM drop_items") == [(0,)]


async def test_a_relinked_plain_card_shows_the_trailer_already_written(db, person, tess):
    """Final review B minor: a plain card re-linked to a date whose trailer is written
    already becomes a trailer card, as `save_trailer` would have made it."""
    ravi, kiran = await person("Ravi"), await person("Kiran")
    with_trailer, without = await insert_date(db, tess, ravi), await insert_date(db, tess, kiran)
    await insert_trailer(db, with_trailer)
    card = await insert_item(db, tess, ravi)
    other_card = await insert_item(db, tess, kiran)

    await drops._add_mirror(db, tess, ravi, "preparing", with_trailer, NOW)
    await drops._add_mirror(db, tess, kiran, "preparing", without, NOW)

    assert await item(db, card) == ("trailer", with_trailer)
    assert await item(db, other_card) == ("plain", without)


# --- the batch, and delivery (A21) ---


async def test_batch_trailers_wait_for_whole_batch(db, person, tess):
    first, second = await persona(person, "One"), await persona(person, "Two")
    await insert_drop(db, tess, day=date.today() - timedelta(days=1))  # not her first
    await prepare(db, tess)
    drop_id = await todays_drop(db, tess)
    dates = {t: d for t, (_, _, d) in (await items_of(db, tess)).items()}
    await db.execute("UPDATE dates SET status = 'done' WHERE id = %s", (dates[first],))
    await on_short_done(db, dates[first])  # its trailer waits for the batch

    await tick(db, drops.tick_batch_trailers, at(19, 30))
    assert await drop_row(db, drop_id) == (False, False)
    assert await jobs_of(db, "trailer.write") == []

    await db.execute("UPDATE dates SET status = 'failed' WHERE id = %s", (dates[second],))
    await tick(db, drops.tick_batch_trailers, at(19, 45))

    assert await drop_row(db, drop_id) == (True, False)
    d = dates[first]
    assert await jobs_of(db, "trailer.write") == [
        ({"date_id": d}, Priority.TRAILER, f"trailer:{d}")
    ]


async def test_trailer_not_lost_when_a_date_ends_at_the_drop_hour(pool, db, person, tess):
    """Review I1: the date's final turn and the drop's delivery commit at the same moment.
    The turn's done handler reads the drop as not prepared yet, so it leaves the trailer to
    the batch; the delivery must then see the date done and queue the trailer."""
    slow = await persona(person, "Slow")
    await insert_drop(db, tess, day=date.today() - timedelta(days=1))
    await prepare(db, tess)
    drop_id = await todays_drop(db, tess)
    d = (await items_of(db, tess))[slow][2]
    await db.execute("UPDATE dates SET status = 'running' WHERE id = %s", (d,))

    async with pool.connection() as runner, pool.connection() as deliverer:
        async with runner.transaction():  # as the runner saves the final turn
            await runner.execute("SELECT status FROM dates WHERE id = %s FOR NO KEY UPDATE", (d,))
            await runner.execute("UPDATE dates SET status = 'done' WHERE id = %s", (d,))
            await on_short_done(runner, d)  # the drop is not prepared: the batch's job
            delivery = asyncio.create_task(
                drops.tick_deliver(deliverer, drops.Settings(_env_file=None), at(21, 0))
            )
            waited = await blocked(db, deliverer, delivery)
        await delivery

    assert await drop_row(db, drop_id) == (True, True)
    assert await jobs_of(db, "trailer.write") == [
        ({"date_id": d}, Priority.TRAILER, f"trailer:{d}")
    ]
    assert waited  # the delivery waited on the date the final turn held


@pytest.mark.parametrize("fn", ["tick_batch_trailers", "tick_deliver"])
async def test_one_failing_drop_does_not_stall_the_tick(
    db, person, tess, monkeypatch, caplog, fn
):
    """Final review B minor: each drop in its own try, so one that raises is logged (its
    class name only) and the next drop goes ahead."""
    ravi = await person("Ravi")
    yesterday = date.today() - timedelta(days=1)
    broken, fine = await insert_drop(db, tess, day=yesterday), await insert_drop(db, ravi)
    await insert_drop(db, tess, day=yesterday - timedelta(days=1))  # neither is a first drop
    await insert_drop(db, ravi, day=yesterday - timedelta(days=1))
    await db.execute(
        "UPDATE drops SET prepared_at = NULL, delivered_at = NULL WHERE id IN (%s, %s)",
        (broken, fine),
    )
    target = "close_batch_if_done" if fn == "tick_batch_trailers" else "deliver"
    real = getattr(drops, target)

    async def raise_for_broken(conn, drop_id, now):
        if drop_id == broken:
            raise RuntimeError("a turn's text")
        return await real(conn, drop_id, now)

    monkeypatch.setattr(drops, target, raise_for_broken)
    with caplog.at_level(logging.ERROR, logger="pebblin_core.drops"):
        await tick(db, getattr(drops, fn), at(21, 0))

    prepared, delivered = await drop_row(db, fine)
    assert prepared and (delivered or fn == "tick_batch_trailers")
    assert await drop_row(db, broken) == (False, False)
    assert f"drop {broken}" in caplog.text and "RuntimeError" in caplog.text
    assert "a turn's text" not in caplog.text


async def test_lost_trailers_are_queued_by_the_tick(db, person, tess):
    """The safety net: a done date a card waits on, with no trailer and no trailer job ever,
    gets its trailer queued. Nothing else does."""
    statuses = {"Lost": "done", "Waiting": "done", "Written": "done", "Dead": "done",
                "Gone": "done", "Running": "running"}
    who, dates = {}, {}
    for name, status in statuses.items():
        who[name] = await persona(person, name)
        dates[name] = await insert_date(db, tess, who[name], status=status)
    delivered = await insert_drop(db, tess, day=date.today() - timedelta(days=1))
    unprepared = await insert_drop(db, tess, prepared=False, delivered=False)
    await insert_item(db, tess, who["Lost"], drop_id=delivered, date_id=dates["Lost"])
    await insert_item(db, tess, who["Waiting"], "preparing", drop_id=unprepared,
                      date_id=dates["Waiting"])  # its batch will queue it
    await insert_item(db, tess, who["Written"], "trailer", date_id=dates["Written"])
    await insert_trailer(db, dates["Written"])
    await insert_item(db, tess, who["Dead"], date_id=dates["Dead"])  # released when it died
    await db.execute(
        "INSERT INTO jobs (kind, payload, priority, status) "
        "VALUES ('trailer.write', %s, %s, 'dead')",
        (Jsonb({"date_id": dates["Dead"]}), Priority.TRAILER),
    )
    await insert_item(db, tess, who["Gone"], "acted", date_id=dates["Gone"])
    await insert_item(db, tess, who["Running"], "preparing", date_id=dates["Running"])

    await tick(db, drops.tick_lost_trailers, at(21, 5))
    await tick(db, drops.tick_lost_trailers, at(21, 6))  # queued once

    d = dates["Lost"]
    assert await jobs_of(db, "trailer.write") == [
        ({"date_id": d}, Priority.TRAILER, f"trailer:{d}")
    ]


async def trailer_job(db, date_id: int, status: str) -> None:
    await db.execute(
        "INSERT INTO jobs (kind, payload, priority, status) VALUES ('trailer.write', %s, %s, %s)",
        (Jsonb({"date_id": date_id}), Priority.TRAILER, status),
    )


async def test_a_card_whose_trailer_job_ended_without_one_becomes_plain(db, person, tess):
    """A card linked to the date after its job died was missed by the job's own release, and
    said "agents are on a date" until it expired. Only a live job is worth waiting for."""
    who, dates, cards = {}, {}, {}
    for name in ("dead", "done", "queued", "running", "retried", "written"):
        who[name] = await persona(person, name)
        dates[name] = await insert_date(db, tess, who[name])
        cards[name] = await insert_item(
            db, tess, who[name], "preparing", date_id=dates[name]
        )
        await trailer_job(db, dates[name], "dead" if name == "retried" else
                          "done" if name == "written" else name)
    await trailer_job(db, dates["retried"], "queued")
    await insert_trailer(db, dates["written"])

    assert {n: await drops._date_item_status(db, d) for n, d in dates.items()} == {
        "dead": "plain", "done": "plain", "queued": "preparing", "running": "preparing",
        "retried": "preparing", "written": "trailer",
    }
    await tick(db, drops.tick_lost_trailers, at(21, 5))

    assert {n: (await item(db, c))[0] for n, c in cards.items()} == {
        "dead": "plain", "done": "plain", "queued": "preparing", "running": "preparing",
        "retried": "preparing", "written": "preparing",
    }
    assert await item(db, cards["dead"]) == ("plain", dates["dead"])  # still linked
    assert len(await jobs_of(db, "trailer.write")) == 3  # a dead one is not tried for ever


async def test_a_pair_picked_again_after_a_dead_trailer_gets_plain_cards(db, person, tess):
    ravi = await person("Ravi")
    d = await insert_date(db, tess, ravi)
    await trailer_job(db, d, "dead")

    await prepare(db, tess)

    assert (await items_of(db, tess))[ravi][0::2] == ("plain", d)
    assert (await items_of(db, ravi))[tess][0::2] == ("plain", d)  # the mirror item


async def test_a_batch_does_not_try_an_ended_trailer_again(db, person, tess):
    """A pair whose trailer job ended without one is told so by their cards, and an
    Ask-me-first Like then counts as interest: a trailer must not turn up after all. A job
    still queued, retries included, and a date that never had one, keep their trailer."""
    drop_id = await insert_drop(db, tess, prepared=False, delivered=False)
    dates = {}
    for name in ("dead", "done", "queued", "never"):
        who = await persona(person, name)
        dates[name] = await insert_date(db, tess, who)
        await insert_item(db, tess, who, "preparing", drop_id=drop_id, date_id=dates[name])
        if name == "queued":  # as `on_short_done` queues it, waiting to retry
            await enqueue_trailer(db, dates[name])
            await db.execute("UPDATE jobs SET attempts = 2")
        elif name != "never":
            await trailer_job(db, dates[name], name)
    settings = drops.Settings(_env_file=None)
    assert await drops.first_drop_eta(db, tess, settings) == drops.eta_minutes(settings, 0, 2)

    await tick(db, drops.tick_batch_trailers, at(19, 30))
    await tick(db, drops.tick_lost_trailers, at(19, 31))

    assert await drop_row(db, drop_id) == (True, False)
    assert sorted(await all_(
        db, "SELECT payload->>'date_id', status FROM jobs WHERE kind = 'trailer.write'"
    )) == sorted([
        (str(dates["dead"]), "dead"), (str(dates["done"]), "done"),
        (str(dates["queued"]), "queued"), (str(dates["never"]), "queued"),
    ])
    assert await drops.first_drop_eta(db, tess, settings) == drops.eta_minutes(settings, 0, 2)


async def test_drop_waits_for_the_drop_hour(db, person, tess):
    await persona(person)
    await insert_drop(db, tess, day=date.today() - timedelta(days=2))  # not her first
    late = await insert_drop(db, tess, day=date.today() - timedelta(days=1), delivered=False)
    await prepare(db, tess)
    today = await todays_drop(db, tess)

    await tick(db, drops.tick_deliver, at(20, 59))
    assert await drop_row(db, today) == (False, False)
    assert await drop_row(db, late) == (True, True)  # left from yesterday: at any hour

    await tick(db, drops.tick_deliver, at(21, 0))
    assert await drop_row(db, today) == (True, True)
    # Yesterday's drop had no card: delivered without a word.
    assert await activity(db, tess) == [("drop_ready", {"drop_id": today})]


async def test_delivery_keeps_dates_and_spares_ask_sends(db, person, tess):
    """At the drop hour a slow date's items become plain, still linked to the date, so its
    trailer is shown when written (spec 5.3). An Ask-me-first send keeps waiting (A21)."""
    slow, done = await persona(person, "Slow"), await persona(person, "Done")
    sender = await person("Sanjay", ai_mode="ask")
    await set_intent(db, sender, tess, "sent_agent")
    await insert_drop(db, tess, day=date.today() - timedelta(days=1))
    await prepare(db, tess)
    drop_id = await todays_drop(db, tess)
    mine = await items_of(db, tess)
    await db.execute("UPDATE dates SET status = 'running' WHERE id = %s", (mine[slow][2],))
    await db.execute("UPDATE dates SET status = 'done' WHERE id = %s", (mine[done][2],))
    sent_date = mine[sender][2]
    # Sanjay sent his agent to Tess: his own card for her waits on the same date.
    [(sent_card,)] = await all_(
        db, "SELECT id FROM drop_items WHERE user_id = %s AND target_id = %s", (sender, tess)
    )
    elsewhere = await insert_date(db, sender, await persona(person, "Elsewhere"), status="running")
    other_send = await insert_item(db, sender, elsewhere, "preparing", date_id=elsewhere)

    await tick(db, drops.tick_deliver, at(21, 0))

    after = await items_of(db, tess)
    assert after[slow] == ("plain", drop_id, mine[slow][2])
    assert after[done] == ("plain", drop_id, mine[done][2])
    assert after[sender] == ("plain", drop_id, sent_date)  # Tess has not liked Sanjay
    assert await item(db, sent_card) == ("preparing", sent_date)  # his send waits
    assert await item(db, other_send) == ("preparing", elsewhere)  # not in the batch
    assert await drop_row(db, drop_id) == (True, True)
    d = mine[done][2]
    assert await jobs_of(db, "trailer.write") == [
        ({"date_id": d}, Priority.TRAILER, f"trailer:{d}")
    ]
    # The slow date ends after its batch: its trailer is queued at once.
    await db.execute("UPDATE dates SET status = 'done' WHERE id = %s", (mine[slow][2],))
    await on_short_done(db, mine[slow][2])
    assert len(await jobs_of(db, "trailer.write")) == 2


async def test_drop_delivered_with_failed_dates_as_plain(pool, db, person, tess):
    """Review Focus 3: Ollama is down all evening. At 21:00 the drop is still delivered;
    every pair whose date failed is a plain card; no item stays preparing; the failed jobs
    end dead."""
    for name in ("Arun", "Bala", "Chetan"):
        await save_fresh_card(db, await persona(person, name))
    await save_fresh_card(db, tess)
    await insert_drop(db, tess, day=date.today() - timedelta(days=1))  # not her first
    failing_llm = FakeLLM([ConnectionError("Ollama refused the connection")] * 40)
    deps = worker(failing_llm)

    moment = at(19, 0)
    while moment <= at(21, 0):
        await scheduler.tick(pool, deps, moment)
        await run_due(pool, db, deps)
        moment += timedelta(minutes=15)

    items = await items_of(db, tess)
    assert len(items) == 3
    assert all(status in ("trailer", "plain") for status, _, _ in items.values())
    assert {status for status, _, _ in items.values()} == {"plain"}
    assert await drop_row(db, await todays_drop(db, tess)) == (True, True)
    dead = await all_(db, "SELECT count(*) FROM jobs WHERE kind = 'date.turn' AND status = 'dead'")
    assert dead == [(3,)]
    assert await all_(db, "SELECT DISTINCT status FROM dates") == [("failed",)]
    assert len(failing_llm.calls) == 3 * MAX_ATTEMPTS
    assert await activity(db, tess) == [("drop_ready", {"drop_id": await todays_drop(db, tess)})]


# --- the first drop ---


async def test_first_drop_delivered_when_trailers_finish(db, person, tess):
    one, two = await persona(person, "One"), await persona(person, "Two")
    await drops.run_first_drop(db, {"user_id": tess}, at(10, 0))
    drop_id = await todays_drop(db, tess)
    dates = {t: d for t, (_, _, d) in (await items_of(db, tess)).items()}
    assert await drop_row(db, drop_id) == (False, False)

    await db.execute("UPDATE dates SET status = 'done' WHERE id = ANY(%s)", (list(dates.values()),))
    await tick(db, drops.tick_batch_trailers, at(10, 10))
    await tick(db, drops.tick_deliver, at(10, 10))
    assert await drop_row(db, drop_id) == (True, False)  # two trailers to write
    assert len(await jobs_of(db, "trailer.write")) == 2

    await insert_trailer(db, dates[one])
    await db.execute(
        "UPDATE jobs SET status = 'done' WHERE kind = 'trailer.write' "
        "AND payload->>'date_id' = %s",
        (str(dates[one]),),
    )
    await tick(db, drops.tick_deliver, at(10, 12))
    assert await drop_row(db, drop_id) == (True, False)

    # The editor keeps failing on the second trailer: its job dies, and its dead hook makes
    # the item plain.
    [(job_id,)] = await all_(
        db, "SELECT id FROM jobs WHERE kind = 'trailer.write' AND status = 'queued'"
    )
    await db.execute(
        "UPDATE jobs SET status = 'running', attempts = %s WHERE id = %s", (MAX_ATTEMPTS, job_id)
    )
    await fail(db, job_id, "ConnectionError")
    assert (await items_of(db, tess))[two] == ("plain", drop_id, dates[two])
    await tick(db, drops.tick_deliver, at(10, 14))
    assert await drop_row(db, drop_id) == (True, True)  # long before the drop hour
    assert await activity(db, tess) == [("drop_ready", {"drop_id": drop_id})]


async def test_first_drop_without_dates_is_delivered_at_once(db, person, tess):
    await db.execute("UPDATE users SET ai_mode = 'off' WHERE id = %s", (tess,))
    arun = await persona(person)

    await drops.run_first_drop(db, {"user_id": tess}, at(10, 0))

    assert (await items_of(db, tess))[arun][0::2] == ("plain", None)
    assert await drop_row(db, await todays_drop(db, tess)) == (True, True)


async def test_first_drop_not_cut_at_the_drop_hour(db, person, tess):
    """Onboarded at 20:50: the first drop is delivered with its trailers, not at 21:00 as
    plain cards."""
    await persona(person)
    await drops.run_first_drop(db, {"user_id": tess}, at(20, 50))
    await tick(db, drops.tick_deliver, at(21, 0))
    assert await drop_row(db, await todays_drop(db, tess)) == (False, False)
    assert [s for s, _, _ in (await items_of(db, tess)).values()] == ["preparing"]


async def test_dead_first_drop_is_queued_again(pool, db, person, tess, monkeypatch):
    """The `drop.first` queued at onboarding dies: the tick queues it again, after a pause,
    so the new tester still gets a first drop."""
    await persona(person)
    await enqueue(db, "drop.first", {"user_id": tess}, Priority.DROP_PREP,
                  dedupe_key=f"first-drop:{tess}")

    async def broken(conn, payload, now):
        raise RuntimeError("the database blinked")

    monkeypatch.setattr(drops, "run_first_drop", broken)
    for _ in range(MAX_ATTEMPTS):
        await db.execute("UPDATE jobs SET run_after = now() WHERE status = 'queued'")
        assert await run_once(pool, worker(FakeLLM([])), "test")
    assert await jobs_of(db, "drop.first", ("dead",)) != []
    assert await all_(db, "SELECT count(*) FROM drops") == [(0,)]
    monkeypatch.undo()

    now = datetime.now(UTC)
    await tick(db, drops.tick_prepare, now)

    [(payload, priority, key, waits)] = await all_(
        db,
        "SELECT payload, priority, dedupe_key, run_after - now() FROM jobs "
        "WHERE kind = 'drop.first' AND status = 'queued'",
    )
    assert (payload, priority, key) == ({"user_id": tess}, Priority.DROP_PREP, f"first-drop:{tess}")
    # On the database's clock (final review B minor).
    assert drops.RETRY_AFTER - timedelta(seconds=2) < waits <= drops.RETRY_AFTER
    await tick(db, drops.tick_prepare, now)  # never twice
    assert len(await jobs_of(db, "drop.first")) == 1

    assert await run_due(pool, db, worker(FakeLLM([]))) >= 1
    assert len(await items_of(db, tess)) == 1  # her first drop


async def test_tick_prepare_from_the_prep_hour(db, person, tess):
    synthetic = await persona(person)
    regular = await person("Ravi")
    await insert_drop(db, regular, day=date.today() - timedelta(days=1))
    done = await person("Dev")
    await insert_drop(db, done, day=date.today() - timedelta(days=1))
    await insert_drop(db, done)  # today's is made already
    newcomer = await person("Nina", onboarding_complete=False)

    await tick(db, drops.tick_prepare, at(18, 59))
    assert await jobs_of(db, "drop.prepare") == []
    # Tess has had no drop at all: her first is queued at any hour.
    first = await jobs_of(db, "drop.first")
    assert first == [({"user_id": tess}, Priority.DROP_PREP, f"first-drop:{tess}")]

    await tick(db, drops.tick_prepare, at(19, 0))
    day = date.today().isoformat()
    assert await jobs_of(db, "drop.prepare") == [
        ({"user_id": regular, "day": day}, Priority.DROP_PREP, f"drop:{regular}:{day}")
    ]
    await tick(db, drops.tick_prepare, at(19, 1))
    assert len(await jobs_of(db, "drop.prepare")) == 1
    queued = {p["user_id"] for p, _, _ in await jobs_of(db, "drop.prepare")}
    queued |= {p["user_id"] for p, _, _ in await jobs_of(db, "drop.first")}
    assert not queued & {synthetic, done, newcomer}


def test_worker_registers_drop_jobs_and_ticks():
    assert {"drop.prepare", "drop.first"} <= HANDLERS.keys()
    names = [run.__name__ for run in scheduler.TICKS]
    assert names[-5:] == [
        "tick_expire", "tick_prepare", "tick_batch_trailers", "tick_lost_trailers", "tick_deliver"
    ]


# --- the estimate ---


def test_eta_is_the_ruling_formula():
    settings = drops.Settings(_env_file=None)
    for dates in (1, 2, 5):
        expected = math.ceil(
            (dates * 7 * settings.p50_turn_seconds + settings.editor_swap_seconds
             + dates * settings.trailer_seconds) / 60
        ) + 1
        assert drops.eta_minutes(settings, dates, dates) == expected
    assert drops.eta_minutes(settings, 5, 5) == 14  # 5.6 s turns, 115 s swap, 90 s trailers
    assert drops.eta_minutes(settings, 0, 0) == 1  # nothing left to wait for


async def test_first_drop_eta_counts_what_is_left(db, person, tess):
    settings = drops.Settings(_env_file=None)
    assert await drops.first_drop_eta(db, tess, settings) is None
    await enqueue(db, "drop.first", {"user_id": tess}, Priority.DROP_PREP,
                  dedupe_key=f"first-drop:{tess}")
    assert await drops.first_drop_eta(db, tess, settings) == 14  # five slots to fill

    names = ("One", "Two", "Three")
    personas = [await persona(person, name) for name in names]
    await db.execute("DELETE FROM jobs WHERE kind = 'drop.first'")
    await drops.run_first_drop(db, {"user_id": tess}, at(10, 0))
    assert await drops.first_drop_eta(db, tess, settings) == drops.eta_minutes(settings, 3, 3)

    dates = [d for _, _, d in (await items_of(db, tess)).values()]
    await db.execute("UPDATE dates SET status = 'done' WHERE id = ANY(%s)", (dates,))
    await tick(db, drops.tick_batch_trailers, at(10, 5))
    await insert_trailer(db, dates[0])
    await db.execute(
        "UPDATE jobs SET status = 'done' WHERE payload->>'date_id' = %s", (str(dates[0]),)
    )
    assert await drops.first_drop_eta(db, tess, settings) == drops.eta_minutes(settings, 0, 2)
    assert len(personas) == 3


# --- acting on cards ---


SETTINGS = drops.Settings(_env_file=None)


async def test_like_starts_the_date_and_keeps_the_card_preparing(db, person, tess):
    await db.execute("UPDATE users SET ai_mode = 'ask' WHERE id = %s", (tess,))
    ravi = await person("Ravi")
    card = await insert_item(db, tess, ravi)
    his = await insert_item(db, ravi, tess)

    acted = await drops.act_on_item(db, tess, card, "like", SETTINGS)

    assert acted.status == "preparing" and acted.chat_id is None
    status, date_id = await item(db, card)
    assert status == "preparing" and date_id is not None
    assert await item(db, his) == ("plain", date_id)  # his card shows the trailer too
    assert await all_(db, "SELECT intent FROM pair_intents WHERE actor_id = %s", (tess,)) == [
        ("sent_agent",)
    ]
    assert await activity(db, ravi) == []  # a Scout user needs no telling: the date runs


async def test_liking_an_ask_user_tells_them_their_agent_is_wanted(db, person, tess):
    kiran = await person("Kiran", ai_mode="ask")
    card = await insert_item(db, tess, kiran)

    acted = await drops.act_on_item(db, tess, card, "like", SETTINGS)

    assert acted.status == "plain"  # no date until Kiran likes Tess too
    assert await all_(db, "SELECT count(*) FROM dates") == [(0,)]
    kinds = [kind for kind, _ in await activity(db, kiran)]
    assert kinds == ["liked_you", "agent_wants_to_meet"]
    assert (await activity(db, kiran))[1][1] == {"user_id": tess}
    await drops.act_on_item(db, tess, card, "like", SETTINGS)  # a repeated like
    assert len(await activity(db, kiran)) == 2


async def test_interested_on_both_sides_opens_one_chat(db, person, tess):
    ravi = await person("Ravi")
    d = await insert_date(db, tess, ravi)
    await insert_trailer(db, d)
    mine = await insert_item(db, tess, ravi, "trailer", date_id=d)
    his = await insert_item(db, ravi, tess, "trailer", date_id=d)

    first = await drops.act_on_item(db, ravi, his, "interested", SETTINGS)
    assert (first.status, first.chat_id) == ("acted", None)
    second = await drops.act_on_item(db, tess, mine, "interested", SETTINGS)

    assert second.status == "acted" and second.chat_id is not None
    assert await all_(db, "SELECT id FROM chats") == [(second.chat_id,)]
    assert (await item(db, mine))[0] == (await item(db, his))[0] == "acted"


async def test_pass_is_private_and_unlinks(db, person, tess):
    ravi = await person("Ravi")
    d = await insert_date(db, tess, ravi, status="running")
    card = await insert_item(db, tess, ravi, "plain", date_id=d)

    acted = await drops.act_on_item(db, tess, card, "pass", SETTINGS)

    assert acted.status == "acted"
    assert await item(db, card) == ("acted", None)
    assert await activity(db, ravi) == []


async def test_an_action_must_fit_the_card(db, person, tess):
    ravi = await person("Ravi")
    d = await insert_date(db, tess, ravi)
    await insert_trailer(db, d)
    trailer_card = await insert_item(db, tess, ravi, "trailer", date_id=d)
    with pytest.raises(drops.CardChanged):
        await drops.act_on_item(db, tess, trailer_card, "like", SETTINGS)
    plain_card = await insert_item(db, tess, await person("Kiran"))
    with pytest.raises(drops.CardChanged):
        await drops.act_on_item(db, tess, plain_card, "interested", SETTINGS)
    assert await all_(db, "SELECT count(*) FROM pair_intents") == [(0,)]


async def test_only_cards_shown_can_be_acted_on(db, person, tess):
    ravi, kiran, dev = await person("Ravi"), await person("Kiran"), await person("Dev")
    undelivered = await insert_drop(db, tess, delivered=False)
    hidden = await insert_item(db, tess, ravi, drop_id=undelivered)
    waiting = await insert_item(db, tess, kiran, "preparing")  # she has not liked Kiran
    others = await insert_item(db, dev, tess)
    await db.execute("INSERT INTO blocks (blocker_id, blocked_id) VALUES (%s, %s)", (dev, tess))
    blocked = await insert_item(db, tess, dev)

    for card in (hidden, waiting, others, blocked):
        assert await drops.act_on_item(db, tess, card, "pass", SETTINGS) is None
    assert await all_(db, "SELECT count(*) FROM pair_intents") == [(0,)]


# --- "Likes you" ---


async def test_likes_you_lists_likers_not_in_the_list(db, person, tess):
    sent = await person("Sanjay", ai_mode="ask")
    keen = await person("Kunal")
    in_list = await person("Imran")
    passed = await person("Pavan")
    blocked_by = await person("Bharat")
    blocking = await person("Bilal")
    chatting = await person("Chirag")
    for liker, intent in ((sent, "sent_agent"), (keen, "interested"), (in_list, "interested"),
                          (passed, "interested"), (blocked_by, "interested"),
                          (blocking, "interested"), (chatting, "interested")):
        await set_intent(db, liker, tess, intent)
    await insert_item(db, tess, in_list)
    await set_intent(db, tess, passed, "passed")
    await db.execute("INSERT INTO blocks VALUES (%s, %s), (%s, %s)",
                     (blocked_by, tess, tess, blocking))
    await open_chat(db, tess, chatting)
    await set_intent(db, tess, await person("Nobody"), "interested")  # likes, not liked

    assert set(await drops.likes_you(db, tess)) == {sent, keen}


async def test_acting_on_a_liker(db, person, tess):
    keen = await person("Kunal")
    await set_intent(db, keen, tess, "interested")

    acted = await drops.act_on_liker(db, tess, keen, "like", SETTINGS, NOW)

    assert acted.chat_id is not None and acted.status == "acted"
    assert await drops.likes_you(db, tess) == []

    stranger = await person("Stan")
    assert await drops.act_on_liker(db, tess, stranger, "like", SETTINGS, NOW) is None
    blocked = await person("Bharat")
    await set_intent(db, blocked, tess, "interested")
    await db.execute("INSERT INTO blocks VALUES (%s, %s)", (tess, blocked))
    assert await drops.act_on_liker(db, tess, blocked, "pass", SETTINGS, NOW) is None


async def test_acting_on_a_liker_added_meanwhile(db, person, tess, monkeypatch):
    """Their card was added between the look and the insert: the action uses that card."""
    keen = await person("Kunal")
    await set_intent(db, keen, tess, "interested")
    card = await insert_item(db, tess, keen)
    real_open_item = drops._open_item
    looks = []

    async def first_look_misses(conn, user_id, target):
        looks.append(target)
        return None if len(looks) == 1 else await real_open_item(conn, user_id, target)

    monkeypatch.setattr(drops, "_open_item", first_look_misses)

    acted = await drops.act_on_liker(db, tess, keen, "pass", SETTINGS, NOW)

    assert (acted.item_id, acted.status) == (card, "acted") and len(looks) == 2


async def test_acting_on_a_liker_waits_for_the_users_row(pool, db, person, tess):
    """The lock preparing a drop takes: the list changes one way at a time."""
    keen = await person("Kunal")
    await set_intent(db, keen, tess, "interested")
    async with pool.connection() as other, pool.connection() as api:
        async with other.transaction():
            await other.execute("SELECT 1 FROM users WHERE id = %s FOR NO KEY UPDATE", (tess,))
            acting = asyncio.create_task(
                drops.act_on_liker(api, tess, keen, "pass", SETTINGS, NOW)
            )
            assert await blocked(db, api, acting)
        acted = await acting
        await api.commit()
    assert acted.status == "acted"


async def test_sending_an_agent_to_a_liker_starts_their_date(db, person, tess):
    await db.execute("UPDATE users SET ai_mode = 'ask' WHERE id = %s", (tess,))
    keen = await person("Kunal")
    await set_intent(db, keen, tess, "interested")

    acted = await drops.act_on_liker(db, tess, keen, "like", SETTINGS, NOW)

    assert (acted.status, acted.chat_id) == ("preparing", None)
    status, drop_id, date_id = (await items_of(db, tess))[keen]
    assert (status, drop_id) == ("preparing", None) and date_id is not None
