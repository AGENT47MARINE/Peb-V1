"""Paths that lock several rows of one table take them in id order, so two of them can only
ever wait on each other, never deadlock (final review B-Critical)."""

import asyncio
from datetime import UTC, datetime

from drops_helpers import blocked, insert_date, insert_drop, insert_item, open_chat
from helpers import all_
from pebblin_core import drops
from pebblin_core.chat import unmatch
from pebblin_core.matching import modes
from pebblin_core.matching.intents import IntentResult, block
from pebblin_core.matching.modes import Consents

NOW = datetime.now(UTC)


def consents(mode: str) -> Consents:
    return Consents(photo_analysis=False, ai_mode=mode, watch_together=False)


async def test_close_batch_and_a_mode_change_do_not_deadlock(pool, db, make_users, monkeypatch):
    """The reviewer's reproduction: the drop owner switches to Ask-me-first while the
    worker delivers their drop. The switch holds the live date and then updates the done
    one; the delivery used to share-lock every date of the batch in id order, the done one
    first, and the two deadlocked (40P01, a 500 for the switch)."""
    u, t1, t2 = await make_users(3, ai_mode="scout", onboarding_complete=True)
    done = await insert_date(db, u, t1, status="done")
    live = await insert_date(db, u, t2, status="running")
    drop_id = await insert_drop(db, u, prepared=False, delivered=False)
    items = [
        await insert_item(db, u, t, "preparing", drop_id=drop_id, date_id=d)
        for t, d in ((t1, done), (t2, live))
    ]

    holds_live = asyncio.Event()
    go_on = asyncio.Event()
    real_abort = modes.abort_date

    async def abort_then_wait(conn, date_id):
        await real_abort(conn, date_id)  # the live date's lock, as the switch holds it
        holds_live.set()
        await go_on.wait()

    monkeypatch.setattr(modes, "abort_date", abort_then_wait)

    async with pool.connection() as api, pool.connection() as worker_conn:

        async def switch() -> None:  # PUT /consents, scout -> ask
            async with api.transaction():
                await api.execute("SELECT 1 FROM users WHERE id = %s FOR NO KEY UPDATE", (u,))
                await api.execute("UPDATE users SET ai_mode = 'ask' WHERE id = %s", (u,))
                await modes.on_consent_change(api, u, consents("scout"), consents("ask"))

        async def deliver() -> bool:
            async with worker_conn.transaction():
                return await drops.deliver(worker_conn, drop_id, NOW)

        switching = asyncio.create_task(switch())
        await asyncio.wait_for(holds_live.wait(), 10)
        delivering = asyncio.create_task(deliver())
        assert await blocked(db, worker_conn, delivering)
        go_on.set()
        await asyncio.gather(switching, delivering)  # psycopg.errors.DeadlockDetected before

    assert await all_(
        db, "SELECT id, status, end_reason FROM dates ORDER BY id"
    ) == [(done, "aborted", "withdrawn"), (live, "aborted", "withdrawn")]
    assert await all_(
        db, "SELECT status, date_id FROM drop_items WHERE id = ANY(%s) ORDER BY id", (items,)
    ) == [("plain", None), ("plain", None)]
    [(delivered,)] = await all_(
        db, "SELECT delivered_at IS NOT NULL FROM drops WHERE id = %s", (drop_id,)
    )
    assert delivered


async def assert_items_locked_in_id_order(pool, db, first: int, second: int, run) -> None:
    """`run(conn)` updates both drop items, `first` having the lower id. With `second`
    stored ahead of `first` and `first` held by another transaction, `run` must wait on
    `first` before it takes `second`: it locks them in id order, as every multi-row update
    of drop items does, so two such updates cannot deadlock."""
    assert first < second
    # A new version of `first`'s row, stored after `second`'s: a scan now meets `second`
    # first.
    await db.execute("UPDATE drop_items SET expires_at = expires_at WHERE id = %s", (first,))
    async with pool.connection() as holder, pool.connection() as conn:
        async with holder.transaction():
            await holder.execute("SELECT 1 FROM drop_items WHERE id = %s FOR UPDATE", (first,))
            task = asyncio.create_task(run(conn))
            assert await blocked(db, conn, task)
            # Free unless `run` took it out of order (LockNotAvailable then).
            await holder.execute(
                "SELECT 1 FROM drop_items WHERE id = %s FOR UPDATE NOWAIT", (second,)
            )
        await task
        await conn.commit()


async def two_items(db, make_users) -> tuple[int, int, int, int]:
    """(u, t, t's item for u, u's item for t), the items in id order. As u < t, an index
    on (user_id, target_id) meets u's item, the later one, first."""
    u, t = await make_users(2, ai_mode="scout", onboarding_complete=True)
    theirs = await insert_item(db, t, u)
    mine = await insert_item(db, u, t)
    return u, t, theirs, mine


async def test_block_locks_items_in_id_order(pool, db, make_users):
    u, t, first, second = await two_items(db, make_users)
    await assert_items_locked_in_id_order(pool, db, first, second, lambda c: block(c, u, t))
    assert await all_(
        db, "SELECT status FROM drop_items WHERE id = ANY(%s)", ([first, second],)
    ) == [("withdrawn",), ("withdrawn",)]


async def test_unmatch_locks_items_in_id_order(pool, db, make_users):
    u, t, first, second = await two_items(db, make_users)
    chat_id = await open_chat(db, u, t)
    await assert_items_locked_in_id_order(
        pool, db, first, second, lambda c: unmatch(c, chat_id, u)
    )
    assert await all_(
        db, "SELECT status FROM drop_items WHERE id = ANY(%s)", ([first, second],)
    ) == [("withdrawn",), ("withdrawn",)]


async def test_mode_change_locks_items_in_id_order(pool, db, make_users):
    u, t = await make_users(2, ai_mode="scout", onboarding_complete=True)
    d = await insert_date(db, u, t, status="done")
    first = await insert_item(db, t, u, "trailer", date_id=d)
    second = await insert_item(db, u, t, "trailer", date_id=d)
    await assert_items_locked_in_id_order(
        pool, db, first, second,
        lambda c: modes.on_mode_change(c, u, consents("scout"), consents("off")),
    )
    assert await all_(
        db, "SELECT status, date_id FROM drop_items WHERE id = ANY(%s)", ([first, second],)
    ) == [("plain", None), ("plain", None)]


async def test_follow_up_locks_items_in_id_order(pool, db, make_users):
    u, t, first, second = await two_items(db, make_users)
    started = IntentResult(chat_id=None, start_short_date=True)
    await assert_items_locked_in_id_order(
        pool, db, first, second, lambda c: drops.follow_up(c, u, t, started)
    )
    rows = await all_(
        db, "SELECT date_id FROM drop_items WHERE id = ANY(%s)", ([first, second],)
    )
    assert len({date_id for (date_id,) in rows}) == 1 and rows[0][0] is not None


async def test_follow_up_of_a_chat_locks_items_in_id_order(pool, db, make_users):
    u, t, first, second = await two_items(db, make_users)
    chat_id = await open_chat(db, u, t)
    opened = IntentResult(chat_id=chat_id, start_short_date=False)
    await assert_items_locked_in_id_order(
        pool, db, first, second, lambda c: drops.follow_up(c, u, t, opened)
    )
    assert await all_(
        db, "SELECT status FROM drop_items WHERE id = ANY(%s)", ([first, second],)
    ) == [("acted",), ("acted",)]


async def test_release_items_locks_items_in_id_order(pool, db, make_users):
    """C10: a failed date's waiting items become plain cards, locked in id order like
    every other multi-row update of drop items."""
    from pebblin_core.dates.runner import release_items

    u, t = await make_users(2, ai_mode="scout", onboarding_complete=True)
    d = await insert_date(db, u, t, status="running")
    first = await insert_item(db, t, u, "preparing", date_id=d)
    second = await insert_item(db, u, t, "preparing", date_id=d)

    async def release(conn) -> None:
        # In whatever order the plan meets the rows: a plain scan meets `second` first.
        await conn.execute("SET LOCAL enable_bitmapscan = off")
        await conn.execute("SET LOCAL enable_indexscan = off")
        await release_items(conn, d)

    await assert_items_locked_in_id_order(pool, db, first, second, release)
    assert await all_(
        db, "SELECT status, date_id FROM drop_items WHERE id = ANY(%s)", ([first, second],)
    ) == [("plain", d), ("plain", d)]
