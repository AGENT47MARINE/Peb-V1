"""The daily Date Drop (spec 5.5).

Each evening a tester's list of open items is topped up to five. Preparation starts at
`drop_hour - drop_prep_hours`: picks are computed, and a short date starts for every pick the
pair rule allows. When every date of a drop's batch has ended, their trailers are queued
together, so the laptop swaps to the editor once (spec 6.1, A21). At the drop hour the drop
is delivered: an item still waiting on its date becomes a plain card, and a trailer written
later turns it into a trailer card. A tester's first drop is prepared right after onboarding
and delivered as soon as its trailers are written.

The drop hour is the laptop's local time. The API imports this module, so it reaches no
model (A10): preparing a drop starts dates and queues jobs, and the worker runs them.
"""

import logging
import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from psycopg import AsyncConnection
from psycopg.rows import tuple_row

from pebblin_core.activity import Tell, push, push_all
from pebblin_core.config import Settings
from pebblin_core.dates.runner import LIVE, release_items, start_date
from pebblin_core.dates.trailers import enqueue_trailer
from pebblin_core.jobs import Priority, enqueue
from pebblin_core.matching.intents import (
    LIKES,
    OPEN_ITEMS,
    Action,
    IntentResult,
    act,
    date_allowed,
    lock_pair,
    pair_ended,
)
from pebblin_core.recs.picks import compute_picks

log = logging.getLogger(__name__)

DROP_SIZE = 5
"""A drop tops the open items up to this many."""
ITEM_DAYS = 7
TURNS_PER_DATE = 7
"""A short date runs 6 to 8 turns: the estimate counts 7."""
RETRY_AFTER = timedelta(minutes=5)
"""How long a tick waits before queueing again a drop job that died."""

NOBODY_NEARBY = "No one nearby yet. Try widening your distance."
DROP_DONE = "That's today's drop. Next one at {hour}."
INTERESTED, LIKE, SEND_MY_AGENT = "Interested", "Like", "Send my agent"

# The two orders of an item's pair, for `(x, y) IN (...)`.
_ITEM_PAIR = "((i.user_id, i.target_id), (i.target_id, i.user_id))"


def local(now: datetime) -> datetime:
    """`now` on the laptop's clock, which the drop hour is set in."""
    return now.astimezone()


def hour_label(hour: int) -> str:
    """21 -> "9 pm", as the empty drop says it."""
    return f"{(hour - 1) % 12 + 1} {'am' if hour < 12 else 'pm'}"


def eta_minutes(settings: Settings, dates: int, trailers: int) -> int:
    """Minutes until a first drop is ready: `dates` short dates still to run, at 7 turns
    each, then the editor's model swap and `trailers` trailers. With the same number for
    both, this is `ceil((dates × 7 × p50 + editor_swap + dates × trailer) / 60) + 1`; with
    no trailer to write there is no swap to wait for."""
    seconds = dates * TURNS_PER_DATE * settings.p50_turn_seconds
    if trailers:
        seconds += settings.editor_swap_seconds + trailers * settings.trailer_seconds
    return math.ceil(seconds / 60) + 1


def like_label(kind: str, viewer_mode: str, target_mode: str) -> str:
    """The button on a card: a trailer asks for interest; a plain card's Like sends an
    Ask-me-first user's agent (spec 5.3). With an Off user no date can run, so that Like is
    plain interest, as `act` records it."""
    if kind == "trailer":
        return INTERESTED
    return SEND_MY_AGENT if viewer_mode == "ask" and target_mode != "off" else LIKE


# --- what the owner of an item sees ---

VISIBLE = f"""
i.status IN ('preparing', 'plain', 'trailer')
AND NOT EXISTS (SELECT 1 FROM drops d WHERE d.id = i.drop_id AND d.delivered_at IS NULL)
AND (i.status <> 'preparing' OR EXISTS (
    SELECT 1 FROM pair_intents p WHERE p.actor_id = i.user_id AND p.target_id = i.target_id
    AND p.intent IN ('sent_agent', 'interested')))
AND NOT EXISTS (SELECT 1 FROM blocks b WHERE (b.blocker_id, b.blocked_id) IN {_ITEM_PAIR})
AND NOT EXISTS (SELECT 1 FROM matches m WHERE (m.user_a, m.user_b) IN {_ITEM_PAIR})
"""
"""An open item its owner sees, for `drop_items i`: one whose drop is delivered, or that
belongs to no drop (an item added for another tester's pick, or from "Likes you"). An item
still waiting on its date shows only once its owner has liked the person: the agents are on
their date. Never a pair that blocked each other, either way, or is chatting already."""


async def _open_targets(conn: AsyncConnection, user_id: int) -> set[int]:
    cur = await conn.execute(
        "SELECT target_id FROM drop_items WHERE user_id = %s AND status = ANY(%s)",
        (user_id, OPEN_ITEMS),
    )
    return {target for (target,) in await cur.fetchall()}


async def _liked_targets(conn: AsyncConnection, user_id: int) -> set[int]:
    cur = await conn.execute(
        "SELECT target_id FROM pair_intents WHERE actor_id = %s AND intent = ANY(%s)",
        (user_id, list(LIKES)),
    )
    return {target for (target,) in await cur.fetchall()}


async def _not_to_pick(conn: AsyncConnection, user_id: int) -> set[int]:
    """People a drop leaves out: already in the list, or already liked."""
    return await _open_targets(conn, user_id) | await _liked_targets(conn, user_id)


async def lock_user(conn: AsyncConnection, user_id: int) -> None:
    """Take the user's row lock, as preparing their drop and a consent change do, before
    adding to their list: changes to it take turns, so the cap of five holds. Take it before
    any pair's lock."""
    await conn.execute("SELECT 1 FROM users WHERE id = %s FOR NO KEY UPDATE", (user_id,))


async def empty_reason(conn: AsyncConnection, user_id: int, settings: Settings) -> str:
    """Why a list is empty: nobody left to suggest, or today's drop is used up."""
    picks = await compute_picks(conn, user_id, 1, await _not_to_pick(conn, user_id))
    return DROP_DONE.format(hour=hour_label(settings.drop_hour)) if picks else NOBODY_NEARBY


# --- preparing ---


_LIVE_TRAILER_JOB = (
    "SELECT 1 FROM jobs j WHERE j.kind = 'trailer.write' AND j.status IN ('queued', 'running') "
    "AND j.payload->>'date_id' = d.id::text"
)
_NO_TRAILER_COMING = f"""
d.status = 'done' AND NOT EXISTS (SELECT 1 FROM trailers t WHERE t.date_id = d.id)
AND NOT EXISTS ({_LIVE_TRAILER_JOB})
AND EXISTS (SELECT 1 FROM jobs j WHERE j.kind = 'trailer.write'
            AND j.payload->>'date_id' = d.id::text)
"""
"""For `dates d`: its trailer job died, or ended without a trailer to show, and no other is
on its way. Not a date whose trailer is still to be queued."""


async def _date_item_status(conn: AsyncConnection, date_id: int) -> str:
    """A pair's short date that has its trailer already shows it, one that will never have
    one is a plain card, and any other is waited on."""
    cur = await conn.execute(
        "SELECT status = 'done' AND EXISTS (SELECT 1 FROM trailers t WHERE t.date_id = d.id), "
        f"{_NO_TRAILER_COMING} FROM dates d WHERE id = %s",
        (date_id,),
    )
    has_trailer, none_coming = await cur.fetchone()
    return "trailer" if has_trailer else "plain" if none_coming else "preparing"


async def _insert_item(
    conn: AsyncConnection,
    user_id: int,
    target_id: int,
    drop_id: int | None,
    status: str,
    date_id: int | None,
    expires_at: datetime,
) -> int | None:
    """The new item's id, or None if the user has an open item for the target already."""
    cur = await conn.execute(
        "INSERT INTO drop_items (user_id, target_id, drop_id, status, date_id, expires_at) "
        "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING id",
        (user_id, target_id, drop_id, status, date_id, expires_at),
    )
    row = await cur.fetchone()
    return row[0] if row else None


async def _add_mirror(
    conn: AsyncConnection,
    tester: int,
    picked_by: int,
    status: str,
    date_id: int | None,
    expires_at: datetime,
) -> None:
    """Put `picked_by` into the list of `tester`, whom they were given as a pick, if
    `tester` is a real tester with a free slot (spec 5.5). Never into the list of someone
    who passed them, or of a pair that blocked either way. An open item `tester` has for
    them already waits on the date instead (A20)."""
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "SELECT NOT is_synthetic AND onboarding_complete FROM users WHERE id = %s", (tester,)
    )
    (real,) = await cur.fetchone()
    if not real or await pair_ended(conn, tester, picked_by):
        return
    await cur.execute(
        "SELECT EXISTS (SELECT 1 FROM pair_intents WHERE actor_id = %s AND target_id = %s "
        "AND intent = 'passed')",
        (tester, picked_by),
    )
    (passed,) = await cur.fetchone()
    if passed:
        return
    if date_id is not None:
        # A trailer already written for the date shows on the card at once, as
        # `save_trailer` shows it on the cards waiting then (final review B minor).
        await cur.execute(
            "UPDATE drop_items SET date_id = %(date)s, status = CASE WHEN EXISTS "
            "(SELECT 1 FROM trailers t WHERE t.date_id = %(date)s) THEN 'trailer' "
            "ELSE status END "
            "WHERE user_id = %(user)s AND target_id = %(target)s "
            "AND status IN ('plain', 'preparing')",
            {"date": date_id, "user": tester, "target": picked_by},
        )
        if cur.rowcount:
            return
    if len(await _open_targets(conn, tester)) < DROP_SIZE:
        await _insert_item(conn, tester, picked_by, None, status, date_id, expires_at)


async def _add_pick(
    conn: AsyncConnection,
    drop_id: int,
    user_id: int,
    my_mode: str,
    target: int,
    expires_at: datetime,
) -> bool:
    """Add one pick to the drop, with the short date the pair rule allows. False if it
    could not be added after all.

    Locks in the order every path takes them: users' rows, then the pair, then the date and
    the items."""
    cur = conn.cursor(row_factory=tuple_row)
    # A share lock: a mode change waits for this commit, and then withdraws the date.
    await cur.execute("SELECT ai_mode FROM users WHERE id = %s FOR SHARE", (target,))
    (their_mode,) = await cur.fetchone()
    await lock_pair(conn, user_id, target)  # before the items, as `act` and `save_trailer`
    if await pair_ended(conn, user_id, target):
        return False
    await cur.execute(
        "SELECT actor_id FROM pair_intents WHERE intent = ANY(%s) "
        "AND (actor_id, target_id) IN ((%s, %s), (%s, %s))",
        (list(LIKES), user_id, target, target, user_id),
    )
    liked_by = {actor for (actor,) in await cur.fetchall()}
    item_id = await _insert_item(conn, user_id, target, drop_id, "plain", None, expires_at)
    if item_id is None:  # in the list already: no date to start for it
        return False
    date_id, status = None, "plain"
    if date_allowed(my_mode, their_mode, user_id in liked_by, target in liked_by):
        date_id = await start_date(conn, "short", user_id, target)
        status = await _date_item_status(conn, date_id)
        await conn.execute(
            "UPDATE drop_items SET status = %s, date_id = %s WHERE id = %s",
            (status, date_id, item_id),
        )
    await _add_mirror(conn, target, user_id, status, date_id, expires_at)
    return True


async def prepare_drop(
    conn: AsyncConnection, user_id: int, day: date, now: datetime, *, synthetic_only: bool = False
) -> int:
    """Create the user's drop for `day` and fill it; return how many items it added.

    Picks top the open items up to five; a person already in the list, or already liked,
    is not picked again. Each item expires 7 days from `now`. A pick the pair rule allows
    gets a short date and waits on it ("preparing"); any other is a plain card. A pick who
    is a real tester also gets this user in their own list, if a slot is free.

    Only real, onboarded users get drops. A day that has its drop already gets nothing.
    `synthetic_only` picks AI personas alone: the developer's refresh, which must start no
    date with a real tester nor touch their list (spec 7).
    Commits, unless the caller has a transaction open.
    """
    async with conn.transaction():
        cur = conn.cursor(row_factory=tuple_row)
        # The lock a consent change takes: the user's mode stays as read until this commits.
        await cur.execute(
            "SELECT ai_mode FROM users WHERE id = %s AND onboarding_complete "
            "AND NOT is_synthetic FOR NO KEY UPDATE",
            (user_id,),
        )
        row = await cur.fetchone()
        if row is None:
            return 0
        (my_mode,) = row
        await cur.execute(
            "INSERT INTO drops (user_id, day) VALUES (%s, %s) ON CONFLICT DO NOTHING RETURNING id",
            (user_id, day),
        )
        row = await cur.fetchone()
        if row is None:
            return 0
        (drop_id,) = row
        # A pair that has opened a chat since is done with its cards.
        await cur.execute(
            "UPDATE drop_items i SET status = 'acted' WHERE i.user_id = %s AND i.status = ANY(%s) "
            f"AND EXISTS (SELECT 1 FROM matches m WHERE (m.user_a, m.user_b) IN {_ITEM_PAIR})",
            (user_id, OPEN_ITEMS),
        )
        slots = DROP_SIZE - len(await _open_targets(conn, user_id))
        if slots <= 0:
            return 0
        picks = await compute_picks(
            conn, user_id, slots, await _not_to_pick(conn, user_id), synthetic_only=synthetic_only
        )
        expires_at = now + timedelta(days=ITEM_DAYS)
        added = 0
        for pick in picks:
            added += await _add_pick(conn, drop_id, user_id, my_mode, pick.user_id, expires_at)
    log.info("drop %s prepared with %s items", drop_id, added)
    return added


# --- the batch, and delivery. None of these commit. ---

_BATCH = (
    "SELECT DISTINCT date_id FROM drop_items WHERE drop_id = %(drop)s AND date_id IS NOT NULL"
)
"""The short dates a drop's preparation started or found: its batch."""


async def _batch_running(conn: AsyncConnection, drop_id: int) -> bool:
    cur = await conn.execute(
        f"SELECT EXISTS (SELECT 1 FROM dates WHERE id IN ({_BATCH}) AND status = ANY(%(live)s))",
        {"drop": drop_id, "live": list(LIVE)},
    )
    return (await cur.fetchone())[0]


async def _close_batch(conn: AsyncConnection, drop_id: int, now: datetime) -> None:
    """Mark the drop prepared and queue the trailer of each of its dates that is done. A
    date that ends from now on has its trailer queued as it ends."""
    await conn.execute("UPDATE drops SET prepared_at = %s WHERE id = %s", (now, drop_id))
    # A final turn saving now holds its date `FOR NO KEY UPDATE` while its done handler
    # reads whether the drop is prepared. This share lock waits for that turn to commit, so
    # the select below sees the date done; or the turn waits for this commit, and then sees
    # the drop prepared and queues its trailer itself. Either way the trailer is queued.
    # Only live dates: a done one has no final turn to wait for, and a mode change may hold
    # a live date while it updates a done one (the deadlock of the final review).
    await conn.execute(
        f"SELECT 1 FROM dates WHERE id IN ({_BATCH}) AND status = ANY(%(live)s) "
        "ORDER BY id FOR SHARE",
        {"drop": drop_id, "live": list(LIVE)},
    )
    cur = await conn.execute(
        f"SELECT id FROM dates d WHERE id IN ({_BATCH}) AND status = 'done' "
        "AND NOT EXISTS (SELECT 1 FROM trailers t WHERE t.date_id = d.id) ORDER BY id",
        {"drop": drop_id},
    )
    for (date_id,) in await cur.fetchall():
        await enqueue_trailer(conn, date_id)


async def _lock_undelivered(conn: AsyncConnection, drop_id: int) -> tuple | None:
    """(user_id, prepared_at, first) of a drop not yet delivered, locked; else None.
    `first`: the user has no earlier drop, so it is their first."""
    cur = await conn.execute(
        "SELECT user_id, prepared_at, NOT EXISTS (SELECT 1 FROM drops e "
        "WHERE e.user_id = d.user_id AND e.id < d.id) "
        "FROM drops d WHERE id = %s AND delivered_at IS NULL FOR UPDATE",
        (drop_id,),
    )
    return await cur.fetchone()


async def close_batch_if_done(conn: AsyncConnection, drop_id: int, now: datetime) -> bool:
    """Once every short date of the drop's batch has ended (done, failed or aborted), queue
    the trailers of the done ones together (A21). True if the batch is closed now."""
    row = await _lock_undelivered(conn, drop_id)
    if row is None or row[1] is not None or await _batch_running(conn, drop_id):
        return False
    await _close_batch(conn, drop_id, now)
    return True


async def _trailers_pending(conn: AsyncConnection, drop_id: int) -> bool:
    """A date of the batch is still running, or one of its trailers is still to write."""
    cur = await conn.execute(
        f"SELECT EXISTS (SELECT 1 FROM dates d WHERE id IN ({_BATCH}) "
        f"AND (status = ANY(%(live)s) OR EXISTS ({_LIVE_TRAILER_JOB})))",
        {"drop": drop_id, "live": list(LIVE)},
    )
    return (await cur.fetchone())[0]


async def deliver(conn: AsyncConnection, drop_id: int, now: datetime) -> bool:
    """Show the user their drop, and tell them `drop_ready`. False if it was delivered.

    A batch cut short has the trailers of its done dates queued now. Every item still
    waiting on a date of the batch becomes a plain card, still linked to its date, so a
    trailer written later is shown on it (spec 5.3). Someone who has liked the person keeps
    waiting for the trailer: an Ask-me-first send is never turned plain (A21); if its date
    fails or its trailer cannot be written, that turns it plain.
    """
    row = await _lock_undelivered(conn, drop_id)
    if row is None:
        return False
    user_id, prepared_at, _ = row
    if prepared_at is None:
        await _close_batch(conn, drop_id, now)
    await conn.execute(
        "UPDATE drop_items SET status = 'plain' WHERE id IN ("
        f"SELECT i.id FROM drop_items i WHERE i.status = 'preparing' AND i.date_id IN ({_BATCH}) "
        "AND NOT EXISTS (SELECT 1 FROM pair_intents p WHERE p.actor_id = i.user_id "
        "AND p.target_id = i.target_id AND p.intent = ANY(%(likes)s)) "
        "ORDER BY i.id FOR UPDATE)",
        {"drop": drop_id, "likes": list(LIKES)},
    )
    await conn.execute("UPDATE drops SET delivered_at = %s WHERE id = %s", (now, drop_id))
    cur = await conn.execute(
        "SELECT NOT is_synthetic AND EXISTS (SELECT 1 FROM drop_items i "
        f"WHERE i.drop_id = %(drop)s AND {VISIBLE}) FROM users WHERE id = %(user)s",
        {"drop": drop_id, "user": user_id},
    )
    (tell,) = await cur.fetchone()
    if tell:  # a card to show, and a phone to show it on (AI personas have none)
        await push(conn, user_id, "drop_ready", {"drop_id": drop_id})
    log.info("drop %s delivered", drop_id)
    return True


async def deliver_first_if_ready(conn: AsyncConnection, drop_id: int, now: datetime) -> bool:
    """A first drop is delivered once its batch has ended and no trailer is pending (A21).
    True if delivered now."""
    row = await _lock_undelivered(conn, drop_id)
    if row is None or not row[2]:
        return False
    await close_batch_if_done(conn, drop_id, now)
    if await _trailers_pending(conn, drop_id):
        return False
    return await deliver(conn, drop_id, now)


async def first_drop_eta(conn: AsyncConnection, user_id: int, settings: Settings) -> int | None:
    """Minutes until the user's first drop is ready, while it is prepared; else None.

    Counts what is still to come: the batch's dates still running, and the trailers still
    to write. Before the `drop.first` job has picked anyone, every free slot counts."""
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "SELECT id, prepared_at IS NULL FROM drops d WHERE user_id = %s AND delivered_at IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM drops e WHERE e.user_id = d.user_id AND e.id < d.id)",
        (user_id,),
    )
    row = await cur.fetchone()
    if row is None:
        await cur.execute(
            "SELECT NOT EXISTS (SELECT 1 FROM drops WHERE user_id = %(user)s) AND EXISTS "
            "(SELECT 1 FROM jobs WHERE kind = 'drop.first' AND status IN ('queued', 'running') "
            "AND payload->>'user_id' = %(user)s::text)",
            {"user": user_id},
        )
        (waiting,) = await cur.fetchone()
        if not waiting:
            return None
        slots = max(0, DROP_SIZE - len(await _open_targets(conn, user_id)))
        return eta_minutes(settings, slots, slots)
    drop_id, unprepared = row
    await cur.execute(
        "SELECT count(*) FILTER (WHERE status = ANY(%(live)s)), "
        "count(*) FILTER (WHERE status = ANY(%(live)s) OR status = 'done' "
        "AND NOT EXISTS (SELECT 1 FROM trailers t WHERE t.date_id = d.id) "
        f"AND (%(unprepared)s OR EXISTS ({_LIVE_TRAILER_JOB}))) "
        f"FROM dates d WHERE id IN ({_BATCH})",
        {"drop": drop_id, "live": list(LIVE), "unprepared": unprepared},
    )
    running, trailers = await cur.fetchone()
    return eta_minutes(settings, running, trailers)


# --- acting on a card ---


class CardChanged(Exception):
    """The action does not fit the card as it is now, e.g. a Like on a plain card that has
    just become a trailer. The app should show the drop again."""


ITEM_ACTIONS: dict[str, tuple[Action, ...]] = {
    "trailer": ("interested", "pass"),
    "plain": ("like", "pass"),
    "preparing": ("like", "pass"),
}


@dataclass(frozen=True)
class Acted:
    item_id: int
    status: str
    """The item's status now: "acted" once it has left the list."""
    chat_id: int | None
    """The pair's chat, once both are interested."""


async def _intent(conn: AsyncConnection, actor: int, target: int) -> str | None:
    cur = await conn.execute(
        "SELECT intent FROM pair_intents WHERE actor_id = %s AND target_id = %s", (actor, target)
    )
    row = await cur.fetchone()
    return row[0] if row else None


async def follow_up(conn: AsyncConnection, actor: int, target: int, result: IntentResult) -> None:
    """Do what `act`'s result leaves to its caller. A short date it allows is started, and
    both people's open cards for each other wait on it (A20): the trailer is shown on both.
    Once the pair's chat is open, both cards leave the lists; a date started then still
    gives the chat its icebreaker (`save_trailer`)."""
    pair = {"a": actor, "b": target}
    if result.start_short_date:
        pair["date"] = await start_date(conn, "short", actor, target)
        await conn.execute(
            "UPDATE drop_items SET date_id = %(date)s WHERE id IN (SELECT id FROM drop_items "
            "WHERE status IN ('plain', 'preparing') "
            "AND (user_id, target_id) IN ((%(a)s, %(b)s), (%(b)s, %(a)s)) ORDER BY id FOR UPDATE)",
            pair,
        )
    if result.chat_id is not None:
        await conn.execute(
            "UPDATE drop_items SET status = 'acted' WHERE id IN (SELECT id FROM drop_items "
            "WHERE status = ANY(%(open)s) "
            "AND (user_id, target_id) IN ((%(a)s, %(b)s), (%(b)s, %(a)s)) ORDER BY id FOR UPDATE)",
            {**pair, "open": OPEN_ITEMS},
        )


async def _tell_ask_user(
    conn: AsyncConnection,
    actor: int,
    target: int,
    before: str | None,
    result: IntentResult,
    tells: list[Tell],
) -> None:
    """A newly liked Ask-me-first tester who has not liked the actor back is to be told
    `agent_wants_to_meet`: added to `tells`. No date runs until they like the actor too
    (spec 5.3)."""
    if before in LIKES or result.chat_id is not None:
        return
    if await _intent(conn, actor, target) not in LIKES:  # e.g. the pair has blocked
        return
    cur = await conn.execute(
        "SELECT u.ai_mode = 'ask' AND NOT u.is_synthetic AND me.ai_mode <> 'off' "
        "FROM users u, users me WHERE u.id = %s AND me.id = %s",
        (target, actor),
    )
    (tell,) = await cur.fetchone()
    if tell and await _intent(conn, target, actor) not in LIKES:
        tells.append((target, "agent_wants_to_meet", {"user_id": actor}))


async def _act_on_card(
    conn: AsyncConnection,
    user_id: int,
    target: int,
    item_id: int,
    action: Action,
    settings: Settings,
) -> Acted:
    """`act`, then what its result asks of the caller. Call with the pair locked. People
    are told last, after the items are locked: a delivery holds items as it tells."""
    before = await _intent(conn, user_id, target)
    tells: list[Tell] = []
    result = await act(conn, user_id, target, action, settings=settings, tells=tells)
    if action == "pass":  # `act` has set the item acted
        return Acted(item_id, "acted", None)
    await follow_up(conn, user_id, target, result)
    if action == "interested":
        await conn.execute(
            "UPDATE drop_items SET status = 'acted' WHERE id = %s AND status = ANY(%s)",
            (item_id, OPEN_ITEMS),
        )
    else:
        # Liked: their agents are on a date now, if one runs for the pair.
        await conn.execute(
            "UPDATE drop_items i SET status = 'preparing' WHERE id = %s AND status = 'plain' "
            "AND EXISTS (SELECT 1 FROM dates d WHERE d.id = i.date_id AND d.status = ANY(%s))",
            (item_id, list(LIVE)),
        )
    await _tell_ask_user(conn, user_id, target, before, result, tells)
    await push_all(conn, tells)
    cur = await conn.execute("SELECT status FROM drop_items WHERE id = %s", (item_id,))
    (status,) = await cur.fetchone()
    return Acted(item_id, status, result.chat_id)


async def act_on_item(
    conn: AsyncConnection, user_id: int, item_id: int, action: Action, settings: Settings
) -> Acted | None:
    """The user's action on one of their visible cards; None if they have no such card.
    Raises CardChanged when the action does not fit the card.

    - Pass: private; the card leaves the list (`act`).
    - Interested, on a trailer: the card leaves the list; the chat opens if the other
      person is interested too.
    - Like, on a plain card: a Scout or Off user is interested, an Ask-me-first user sends
      their agent (`act`). A short date the pair rule now allows starts, and the card waits
      on it: their trailer turns it into a trailer card.
    """
    cur = conn.cursor(row_factory=tuple_row)
    async with conn.transaction():
        await cur.execute(
            "SELECT target_id FROM drop_items WHERE id = %s AND user_id = %s", (item_id, user_id)
        )
        row = await cur.fetchone()
        if row is None:
            return None
        (target,) = row
        await lock_pair(conn, user_id, target)  # before the item, as `save_trailer` locks
        await cur.execute(
            f"SELECT status FROM drop_items i WHERE id = %s AND {VISIBLE}", (item_id,)
        )
        row = await cur.fetchone()
        if row is None:
            return None
        if action not in ITEM_ACTIONS[row[0]]:
            raise CardChanged(row[0])
        return await _act_on_card(conn, user_id, target, item_id, action, settings)


_LIKES_YOU = """
SELECT p.actor_id FROM pair_intents p
WHERE p.target_id = %(user)s AND p.intent = ANY(%(likes)s)
  AND NOT EXISTS (SELECT 1 FROM drop_items i WHERE i.user_id = %(user)s
                  AND i.target_id = p.actor_id AND i.status = ANY(%(open)s))
  AND NOT EXISTS (SELECT 1 FROM pair_intents q WHERE q.actor_id = %(user)s
                  AND q.target_id = p.actor_id AND q.intent IN ('passed', 'interested'))
  AND NOT EXISTS (SELECT 1 FROM blocks b WHERE (b.blocker_id, b.blocked_id)
                  IN ((p.actor_id, %(user)s), (%(user)s, p.actor_id)))
  AND NOT EXISTS (SELECT 1 FROM matches m WHERE (m.user_a, m.user_b)
                  IN ((p.actor_id, %(user)s), (%(user)s, p.actor_id)))
"""
"""Who has liked the user (sent their agent, or is interested) and is not in their list:
never someone the user passed on or is interested in already, a pair that blocked either
way, or one that is chatting."""


async def likes_you(conn: AsyncConnection, user_id: int) -> list[int]:
    """The people of "Likes you", the latest like first."""
    cur = await conn.execute(
        f"{_LIKES_YOU} ORDER BY p.updated_at DESC, p.actor_id",
        {"user": user_id, "likes": list(LIKES), "open": OPEN_ITEMS},
    )
    return [actor for (actor,) in await cur.fetchall()]


async def act_on_liker(
    conn: AsyncConnection,
    user_id: int,
    liker: int,
    action: Action,
    settings: Settings,
    now: datetime,
) -> Acted | None:
    """Act on someone who has liked the user: their "Likes you" card. None unless `liker`
    has sent their agent to the user or is interested in them, and the pair has not blocked
    either way or unmatched. The action goes through `act` as on a drop card, on the user's
    open card for them, or on a new one outside any drop, so a trailer of their date has a
    place to show. None, too, when their open card is one the user has not been shown yet:
    in a drop still to be delivered, say."""
    async with conn.transaction():
        await lock_user(conn, user_id)
        await lock_pair(conn, user_id, liker)
        if await _intent(conn, liker, user_id) not in LIKES:
            return None
        if await pair_ended(conn, user_id, liker):
            return None
        item_id = await _open_item(conn, user_id, liker)
        if item_id is not None and not await _visible(conn, item_id):
            return None
        if item_id is None:
            expires_at = now + timedelta(days=ITEM_DAYS)
            item_id = await _insert_item(conn, user_id, liker, None, "plain", None, expires_at)
        if item_id is None:  # added meanwhile, by a path that does not take these locks
            item_id = await _open_item(conn, user_id, liker)
        if item_id is None:
            return None
        return await _act_on_card(conn, user_id, liker, item_id, action, settings)


async def _visible(conn: AsyncConnection, item_id: int) -> bool:
    cur = await conn.execute(
        f"SELECT 1 FROM drop_items i WHERE i.id = %s AND {VISIBLE}", (item_id,)
    )
    return await cur.fetchone() is not None


async def _open_item(conn: AsyncConnection, user_id: int, target: int) -> int | None:
    cur = await conn.execute(
        "SELECT id FROM drop_items WHERE user_id = %s AND target_id = %s AND status = ANY(%s)",
        (user_id, target, OPEN_ITEMS),
    )
    row = await cur.fetchone()
    return row[0] if row else None


# --- the worker's jobs ---


async def run_prepare(conn: AsyncConnection, payload: dict, now: datetime) -> None:
    """The `drop.prepare {user_id, day}` job: the day's drop, delivered at the drop hour."""
    await prepare_drop(conn, payload["user_id"], date.fromisoformat(payload["day"]), now)
    await _advance(conn, payload["user_id"], now)


async def run_first_drop(conn: AsyncConnection, payload: dict, now: datetime) -> None:
    """The `drop.first {user_id}` job: today's drop, prepared at once, and delivered as soon
    as its trailers are written (spec 5.5). It counts as the day's drop."""
    await prepare_drop(conn, payload["user_id"], local(now).date(), now)
    await _advance(conn, payload["user_id"], now)


async def _advance(conn: AsyncConnection, user_id: int, now: datetime) -> None:
    """A drop that started no date closes its batch at once, and is delivered at once if
    it is the user's first, without waiting for the tick. Each drop in its own transaction:
    a delivery tells the user, and nothing may be locked after that."""
    async with conn.transaction():
        cur = await conn.execute(
            "SELECT id FROM drops WHERE user_id = %s AND delivered_at IS NULL ORDER BY id",
            (user_id,),
        )
        drop_ids = [drop_id for (drop_id,) in await cur.fetchall()]
    for drop_id in drop_ids:
        async with conn.transaction():
            await close_batch_if_done(conn, drop_id, now)
            await deliver_first_if_ready(conn, drop_id, now)


# --- the once-a-minute ticks. Each commits its own work. ---


async def _queue_missing(
    conn: AsyncConnection,
    kind: str,
    key: str,
    condition: str,
    params: dict,
    payload: dict,
    now: datetime,
) -> None:
    """Queue `kind` for every real onboarded user that meets `condition` (SQL on `users u`)
    and has no live job under `key`, a format with `{user}`. A user whose last such job died
    is queued to run `RETRY_AFTER` from now, so a job that keeps failing is not retried
    every minute."""
    cur = await conn.execute(
        "SELECT u.id, EXISTS (SELECT 1 FROM jobs j WHERE j.dedupe_key = format(%(key)s, u.id) "
        "AND j.status = 'dead') FROM users u "
        f"WHERE NOT u.is_synthetic AND u.onboarding_complete AND {condition} "
        "AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.dedupe_key = format(%(key)s, u.id) "
        "AND j.status IN ('queued', 'running')) ORDER BY u.id",
        {**params, "key": key.replace("{user}", "%s")},
    )
    for user_id, died in await cur.fetchall():
        await enqueue(
            conn,
            kind,
            {"user_id": user_id, **payload},
            Priority.DROP_PREP,
            delay=RETRY_AFTER if died else None,  # on the database's clock
            dedupe_key=key.format(user=user_id),
        )


async def tick_prepare(conn: AsyncConnection, settings: Settings, now: datetime) -> None:
    """Queue the drops due. A real onboarded user with no drop yet gets `drop.first`, at any
    hour: also when the job queued at onboarding died, so no new tester is left without a
    first drop. From `drop_hour - drop_prep_hours`, every other real onboarded user without
    today's drop gets `drop.prepare`. AI personas never get drops."""
    today = local(now).date()
    async with conn.transaction():
        await _queue_missing(
            conn,
            "drop.first",
            "first-drop:{user}",  # the key onboarding queues it under
            "NOT EXISTS (SELECT 1 FROM drops d WHERE d.user_id = u.id)",
            {},
            {},
            now,
        )
        if local(now).hour < settings.drop_hour - settings.drop_prep_hours:
            return
        await _queue_missing(
            conn,
            "drop.prepare",
            f"drop:{{user}}:{today.isoformat()}",
            "EXISTS (SELECT 1 FROM drops d WHERE d.user_id = u.id) AND NOT EXISTS "
            "(SELECT 1 FROM drops d WHERE d.user_id = u.id AND d.day = %(today)s)",
            {"today": today},
            {"day": today.isoformat()},
            now,
        )


async def tick_batch_trailers(conn: AsyncConnection, settings: Settings, now: datetime) -> None:
    """Close each drop's batch once all its short dates have ended, queueing their trailers."""
    async with conn.transaction():
        cur = await conn.execute(
            "SELECT id FROM drops WHERE prepared_at IS NULL AND delivered_at IS NULL ORDER BY id"
        )
        drop_ids = [drop_id for (drop_id,) in await cur.fetchall()]
    for drop_id in drop_ids:
        try:  # each drop on its own: one that raises does not hold up the rest
            async with conn.transaction():
                await close_batch_if_done(conn, drop_id, now)
        except Exception as exc:
            # The class name only: a message can carry a turn's text.
            log.error("drop %s: closing its batch failed: %s", drop_id, type(exc).__name__)


_LOST_TRAILERS = f"""
SELECT d.id FROM dates d
WHERE d.kind = 'short' AND d.status = 'done'
  AND NOT EXISTS (SELECT 1 FROM trailers t WHERE t.date_id = d.id)
  AND EXISTS (SELECT 1 FROM drop_items i WHERE i.date_id = d.id AND i.status = ANY(%(open)s))
  AND NOT EXISTS (SELECT 1 FROM drop_items i JOIN drops p ON p.id = i.drop_id
                  WHERE i.date_id = d.id AND p.prepared_at IS NULL)
  AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.kind = 'trailer.write'
                  AND j.payload->>'date_id' = d.id::text)
ORDER BY d.id
"""
"""Done short dates a card waits on that have no trailer and never had a trailer job: not
one whose batch is still being prepared (the batch queues it), nor one whose job ran or
died (`_STUCK` releases its cards)."""

_STUCK = f"""
SELECT d.id FROM dates d WHERE d.kind = 'short' AND {_NO_TRAILER_COMING}
AND EXISTS (SELECT 1 FROM drop_items i WHERE i.date_id = d.id AND i.status = 'preparing')
ORDER BY d.id
"""
"""Dates a card still waits on though no trailer is coming: a card linked to the date after
its trailer job ended, which that job could not release."""


async def tick_lost_trailers(conn: AsyncConnection, settings: Settings, now: datetime) -> None:
    """Queue the trailer of any done date that a card waits on and that slipped through:
    the safety net for a trailer neither the batch nor the date's end queued. And make plain
    the cards that wait on a trailer that will never come."""
    async with conn.transaction():
        cur = await conn.execute(_LOST_TRAILERS, {"open": OPEN_ITEMS})
        for (date_id,) in await cur.fetchall():
            log.warning("date %s had no trailer queued: queueing it now", date_id)
            await enqueue_trailer(conn, date_id)
        cur = await conn.execute(_STUCK)
        stuck = [date_id for (date_id,) in await cur.fetchall()]
    for date_id in stuck:
        async with conn.transaction():  # one date's items at a time, as the lock order asks
            await release_items(conn, date_id)
        log.warning("date %s will have no trailer: its cards are plain now", date_id)


async def tick_deliver(conn: AsyncConnection, settings: Settings, now: datetime) -> None:
    """Deliver the drops due: from the drop hour, today's and any left from earlier days; a
    first drop as soon as its trailers are written (A21), or at the next day's drop hour at
    the latest."""
    today, after_hour = local(now).date(), local(now).hour >= settings.drop_hour
    async with conn.transaction():
        cur = await conn.execute(
            "SELECT id, day, NOT EXISTS (SELECT 1 FROM drops e WHERE e.user_id = d.user_id "
            "AND e.id < d.id) FROM drops d WHERE delivered_at IS NULL ORDER BY id"
        )
        rows = await cur.fetchall()
    for drop_id, day, first in rows:
        due = (day < today and after_hour) if first else (day < today or after_hour)
        try:  # each drop on its own: one that raises does not hold up the rest
            async with conn.transaction():
                if due:
                    await deliver(conn, drop_id, now)
                elif first:
                    await deliver_first_if_ready(conn, drop_id, now)
        except Exception as exc:
            log.error("drop %s: delivering it failed: %s", drop_id, type(exc).__name__)


async def tick_expire(conn: AsyncConnection, settings: Settings, now: datetime) -> None:
    """Open items nobody acted on expire, silently, 7 days after they were added."""
    async with conn.transaction():
        await conn.execute(
            "UPDATE drop_items SET status = 'expired' WHERE id IN (SELECT id FROM drop_items "
            "WHERE status = ANY(%s) AND expires_at <= %s ORDER BY id FOR UPDATE)",
            (OPEN_ITEMS, now),
        )


TICKS = [tick_expire, tick_prepare, tick_batch_trailers, tick_lost_trailers, tick_deliver]
"""In order: expiry frees slots before preparation tops them up; a batch closes before its
drop is delivered."""
