"""Dates run one turn per worker job, and resume from their persisted turns.

Starting, aborting and recovering a date take no model, so the API may import this module.
Only `run_turn` needs the engine, and it imports it when called (A10).
"""

import logging
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

from psycopg import AsyncConnection
from psycopg.rows import dict_row, tuple_row
from psycopg.types.json import Jsonb

from pebblin_core.activity import notify
from pebblin_core.dates.scenarios import DateKind, DateSpec, energy_for, make_spec
from pebblin_core.jobs import DEAD_HOOKS, Priority, enqueue
from pebblin_core.persona.build import current_input_hash
from pebblin_core.persona.card import DateCard
from pebblin_core.persona.refresh import request_card_build
from pebblin_core.persona.store import never_share_for

if TYPE_CHECKING:
    from pebblin_core.dates.engine import StoredTurn, TurnGuards
    from pebblin_core.llm.types import LLM

log = logging.getLogger(__name__)

KIND_PRIORITY: dict[str, Priority] = {
    "premiere": Priority.PREMIERE_TURN,
    "practice": Priority.PRACTICE_TURN,
    "short": Priority.SHORT_TURN,
}
LIVE = ("queued", "running")
LIVE_TRAILER_JOB = (
    "SELECT 1 FROM jobs j WHERE j.kind = 'trailer.write' AND j.status IN ('queued', 'running') "
    "AND j.payload->>'date_id' = d.id::text"
)
NO_TRAILER_COMING = f"""
d.status = 'done' AND NOT EXISTS (SELECT 1 FROM trailers t WHERE t.date_id = d.id)
AND NOT EXISTS ({LIVE_TRAILER_JOB})
AND EXISTS (SELECT 1 FROM jobs j WHERE j.kind = 'trailer.write'
            AND j.payload->>'date_id' = d.id::text)
"""
"""For `dates d`: its trailer job died, or ended without a trailer to show. It stays so: a
date never gets a second job (`enqueue_trailer`), nor a trailer from an ended one
(`save_trailer`). Not a date whose trailer is still to be queued."""
CARD_WAIT_SECONDS = 15
MAX_CARD_WAITS = 40
"""Turn 0 waits this many times for fresh cards, about 10 minutes, then the date fails."""

WITHHELD_LINE = "withheld_line"
"""Marks, in a turn's private `guard_events`, a last line that the date's end found to be an
injection. No next turn checks a last line, so the app withholds it as it would one that
the next turn withheld."""

DoneHandler = Callable[[AsyncConnection, int], Awaitable[None]]
DONE_HANDLERS: dict[str, DoneHandler] = {}
"""What happens when a date of each kind is done. Later tasks register theirs. A handler
runs inside the transaction that saves the last turn, so it commits with it."""


@dataclass(frozen=True)
class _Card:
    id: int
    card: DateCard
    hash: str
    provisional: bool


async def _latest_card(conn: AsyncConnection, user_id: int) -> _Card | None:
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        "SELECT id, card, hash, provisional FROM date_cards WHERE user_id = %s "
        "ORDER BY version DESC LIMIT 1",
        (user_id,),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    return _Card(row["id"], DateCard.model_validate(row["card"]), row["hash"], row["provisional"])


async def _enqueue_turn(
    conn: AsyncConnection, date_id: int, kind: str, idx: int, *, wait: int = 0
) -> None:
    payload = {"date_id": date_id, "idx": idx}
    key, delay = f"turn:{date_id}:{idx}", None
    if wait:
        # The job that is waiting still holds the plain key, so this one needs its own.
        payload["wait"] = wait
        key += f":wait{wait}"
        delay = timedelta(seconds=CARD_WAIT_SECONDS)  # on the database's clock
    await enqueue(conn, "date.turn", payload, KIND_PRIORITY[kind], dedupe_key=key, delay=delay)


async def _existing_date(
    conn: AsyncConnection, kind: str, a: int, b: int, chat_id: int | None
) -> int:
    """The date that a unique rule kept `start_date` from inserting."""
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "SELECT id FROM dates WHERE kind = %(kind)s AND CASE kind "
        "WHEN 'short' THEN least(user_a, user_b) = least(%(a)s, %(b)s) "
        "AND greatest(user_a, user_b) = greatest(%(a)s, %(b)s) "
        "AND status IN ('queued', 'running', 'done') "
        "WHEN 'premiere' THEN chat_id = %(chat)s ELSE false END "
        "ORDER BY status IN ('failed', 'aborted'), id DESC LIMIT 1",
        {"kind": kind, "a": a, "b": b, "chat": chat_id},
    )
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError(f"a new {kind} date conflicted, but no existing date matches")
    return row[0]


async def start_date(
    conn: AsyncConnection,
    kind: DateKind,
    a: int,
    b: int,
    *,
    chat_id: int | None = None,
    seed: int | None = None,
) -> int:
    """Create a date and queue its turn 0. Returns the date's id; when the unique rules
    already hold a date for this pair (short) or chat (premiere), returns that one instead.

    No model call (A9): a side with no card yet gets a provisional build requested, and
    turn 0 waits for it. Does not commit.
    """
    if a == b:
        raise ValueError("a date needs two different people")
    cards = [await _latest_card(conn, uid) for uid in (a, b)]
    rng = random.Random(random.randrange(2**31) if seed is None else seed)
    spec = make_spec(kind, rng, *(c.card if c else None for c in cards))
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "INSERT INTO dates (kind, user_a, user_b, scenario_id, spec, energies, "
        "card_a_id, card_b_id, chat_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT DO NOTHING RETURNING id",
        (
            kind, a, b, spec.scenario_id, Jsonb(spec.model_dump(mode="json")),
            Jsonb(spec.energies), *(c.id if c else None for c in cards), chat_id,
        ),
    )
    row = await cur.fetchone()
    if row is None:
        return await _existing_date(conn, kind, a, b, chat_id)
    (date_id,) = row
    for uid, card in zip((a, b), cards):
        if card is None:
            await request_card_build(conn, uid, provisional=True)
    await _enqueue_turn(conn, date_id, kind, 0)
    return date_id


async def abort_date(conn: AsyncConnection, date_id: int) -> None:
    """Stop an unfinished date: its next turn job finds it aborted and runs nothing, and a
    turn whose model call is under way is not saved. Does not commit."""
    cur = await conn.execute(
        "UPDATE dates SET status = 'aborted', ended_at = now() "
        "WHERE id = %s AND status IN ('queued', 'running')",
        (date_id,),
    )
    if cur.rowcount:
        await notify(conn, f"date:{date_id}", status="aborted")


async def release_items(conn: AsyncConnection, date_id: int) -> None:
    """Drop items still waiting on the date become plain cards: it will bring no trailer
    now. They stay linked to it. Locks them in id order, as every multi-row update of drop
    items does (`locks`, C10). Does not commit."""
    await conn.execute(
        "UPDATE drop_items SET status = 'plain' WHERE id IN ("
        "SELECT id FROM drop_items WHERE date_id = %s AND status = 'preparing' "
        "ORDER BY id FOR UPDATE)",
        (date_id,),
    )


async def fail_date(conn: AsyncConnection, date_id: int, end_reason: str | None = None) -> bool:
    """Mark an unfinished date failed: it cannot go on (A7). Its open streams end, and the
    drop items waiting on it become plain cards, as a drop shows a pair whose date failed.
    False if the date had already ended. Does not commit."""
    cur = await conn.execute(
        "UPDATE dates SET status = 'failed', end_reason = %s, ended_at = now() "
        "WHERE id = %s AND status IN ('queued', 'running')",
        (end_reason, date_id),
    )
    if not cur.rowcount:
        return False
    await notify(conn, f"date:{date_id}", status="failed")
    await release_items(conn, date_id)
    return True


async def _turn_dead(conn: AsyncConnection, payload: dict) -> None:
    """A date cannot continue past a lost turn."""
    await fail_date(conn, payload["date_id"])


DEAD_HOOKS["date.turn"] = _turn_dead


async def recover_dates(conn: AsyncConnection) -> int:
    """At worker start, queue the next turn of every unfinished date that has no turn job
    queued or running, so it resumes from its persisted turns. Returns how many."""
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "SELECT d.id, d.kind, (SELECT count(*) FROM date_turns t WHERE t.date_id = d.id) "
        "FROM dates d WHERE d.status IN ('queued', 'running') AND NOT EXISTS ("
        "SELECT 1 FROM jobs j WHERE j.kind = 'date.turn' AND j.status IN ('queued', 'running') "
        "AND (j.payload->>'date_id')::bigint = d.id) ORDER BY d.id"
    )
    rows = await cur.fetchall()
    for date_id, kind, saved in rows:
        await _enqueue_turn(conn, date_id, kind, saved)
    if rows:
        log.info("recovered %s unfinished dates", len(rows))
    return len(rows)


async def on_date_done(conn: AsyncConnection, date_id: int) -> None:
    """Run the done handler registered for the date's kind, if any."""
    # Importing the trailers module registers the short kind's handler, so a process that
    # runs dates cannot miss it. Imported here because at the top it would be circular.
    import pebblin_core.dates.trailers  # noqa: F401

    cur = await conn.execute("SELECT kind FROM dates WHERE id = %s", (date_id,))
    (kind,) = await cur.fetchone()
    if handler := DONE_HANDLERS.get(kind):
        await handler(conn, date_id)


# The turn job. Worker only.


async def _fresh_card(conn: AsyncConnection, user_id: int) -> _Card | None:
    """The user's latest card if it was built from their profile as it is now (A32).
    Otherwise request a build, keeping the card's provisional state, and return None."""
    card = await _latest_card(conn, user_id)
    if card is not None and card.hash == await current_input_hash(conn, user_id):
        return card
    await request_card_build(conn, user_id, provisional=card.provisional if card else True)
    return None


async def _still_allowed(conn: AsyncConnection, date: dict) -> bool:
    """Before turn 0: whether the pair may still have this date. A like and the other
    person's switch to Off or Ask-me-first can commit in either order, and a switch saved
    before the date existed never saw it to withdraw it (final review B-I2). A short date
    needs the pair rule as it is now; a premiere, neither side Off. Both users' rows are
    share-locked first, so a switch still being saved is waited for."""
    if date["kind"] == "practice":
        return True
    from pebblin_core.matching.intents import LIKES, date_allowed  # it imports this module

    a, b = date["user_a"], date["user_b"]
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "SELECT id, ai_mode FROM users WHERE id IN (%s, %s) ORDER BY id FOR SHARE", (a, b)
    )
    modes = dict(await cur.fetchall())
    if len(modes) < 2:
        return False
    if date["kind"] == "premiere":
        return "off" not in modes.values()
    await cur.execute(
        "SELECT actor_id FROM pair_intents WHERE intent = ANY(%s) "
        "AND (actor_id, target_id) IN ((%s, %s), (%s, %s))",
        (list(LIKES), a, b, b, a),
    )
    liked = {actor for (actor,) in await cur.fetchall()}
    return date_allowed(modes[a], modes[b], a in liked, b in liked)


async def _withdraw_unstarted(conn: AsyncConnection, date_id: int) -> None:
    """Stop a date the pair may no longer have, before its first turn: it is withdrawn, as
    a mode change withdraws one, and the cards waiting on it become plain."""
    await abort_date(conn, date_id)
    await conn.execute(
        "UPDATE dates SET end_reason = 'withdrawn' WHERE id = %s AND status = 'aborted'",
        (date_id,),
    )
    await release_items(conn, date_id)
    log.info("date %s withdrawn before turn 0: the pair rule no longer allows it", date_id)


async def _wait_for_cards(conn: AsyncConnection, date: dict, wait: int) -> None:
    """Try turn 0 again shortly, or give up on the date after `MAX_CARD_WAITS` tries."""
    if wait < MAX_CARD_WAITS:
        await _enqueue_turn(conn, date["id"], date["kind"], 0, wait=wait + 1)
        return
    if await fail_date(conn, date["id"], "no_card"):
        log.warning("date %s failed: no fresh date cards after %s waits", date["id"], wait)


async def cards_by_id(conn: AsyncConnection, *ids: int) -> list[DateCard]:
    """The cards with these row ids, in the same order."""
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute("SELECT id, card FROM date_cards WHERE id = ANY(%s)", (list(ids),))
    by_id = dict(await cur.fetchall())
    return [DateCard.model_validate(by_id[card_id]) for card_id in ids]


async def load_turns(conn: AsyncConnection, date_id: int) -> list["StoredTurn"]:
    """A date's saved turns in order, as the engine and the editor read them."""
    from pebblin_core.dates.engine import StoredTurn

    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        "SELECT idx, speaker, response, coalesce(inner_thought, '') AS inner_thought, "
        "interest_delta, wants_to_end, fallback, withheld_input, guard_events "
        "FROM date_turns WHERE date_id = %s ORDER BY idx",
        (date_id,),
    )
    return [StoredTurn(**row) for row in await cur.fetchall()]


async def _save_turn(
    conn: AsyncConnection, date: dict, spec: DateSpec, turn: "StoredTurn", end: str | None
) -> bool:
    """Save the turn with what follows it, in one transaction: the next turn's job, or the
    date's end and its done handler. False if the date stopped while the model ran, or the
    turn was saved meanwhile."""
    async with conn.transaction():
        cur = conn.cursor(row_factory=tuple_row)
        # The lock abort_date's update takes, so an abort cannot slip past this check.
        await cur.execute("SELECT status FROM dates WHERE id = %s FOR NO KEY UPDATE", (date["id"],))
        row = await cur.fetchone()
        if row is None or row[0] not in LIVE:
            return False
        await cur.execute(
            "INSERT INTO date_turns (date_id, idx, speaker, response, inner_thought, "
            "interest_delta, wants_to_end, fallback, withheld_input, guard_events) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (date_id, idx) DO NOTHING",
            (
                date["id"], turn.idx, turn.speaker, turn.response, turn.inner_thought,
                turn.interest_delta, turn.wants_to_end, turn.fallback, turn.withheld_input,
                Jsonb(turn.guard_events),
            ),
        )
        if cur.rowcount == 0:
            return False
        if turn.idx == 0:
            # The cards and energies the whole date runs on, checked fresh just now.
            await cur.execute(
                "UPDATE dates SET status = 'running', spec = %s, energies = %s, "
                "card_a_id = %s, card_b_id = %s WHERE id = %s",
                (
                    Jsonb(spec.model_dump(mode="json")), Jsonb(spec.energies),
                    date["card_a_id"], date["card_b_id"], date["id"],
                ),
            )
        if end is None:
            await _enqueue_turn(conn, date["id"], date["kind"], turn.idx + 1)
        else:
            await cur.execute(
                "UPDATE dates SET status = 'done', end_reason = %s, ended_at = now() WHERE id = %s",
                (end, date["id"]),
            )
            await on_date_done(conn, date["id"])
            log.info("date %s done after %s turns: %s", date["id"], turn.idx + 1, end)
    return True


async def run_turn(
    conn: AsyncConnection,
    date_id: int,
    idx: int,
    llm: "LLM",
    guards: "TurnGuards",
    *,
    wait: int = 0,
) -> None:
    """The `date.turn {date_id, idx[, wait]}` job: generate turn `idx`, commit it, then
    NOTIFY `date:<id>`. A turn already saved, or a date no longer running, ends the job.

    Before turn 0, the pair must still be allowed the date (`_still_allowed`), or it is
    withdrawn; and both cards must match their profiles as they are now (A32); if not, the
    job asks for builds and queues itself again a little later. Later turns use the cards
    turn 0 ran on, so an edit made during the date does not change it.
    """
    from pebblin_core.dates.engine import next_turn, stop_reason, turn_rng
    from pebblin_core.guards.injection import INJECTION_THRESHOLD

    async with conn.transaction():
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute(
            "SELECT id, kind, user_a, user_b, status, spec, card_a_id, card_b_id "
            "FROM dates WHERE id = %s",
            (date_id,),
        )
        date = await cur.fetchone()
        if date is None or date["status"] not in LIVE:
            return
        history = await load_turns(conn, date_id)
        if idx != len(history):
            return  # a retry or a duplicate of a turn already saved
        spec = DateSpec.model_validate(date["spec"])
        if idx == 0:
            if not await _still_allowed(conn, date):
                await _withdraw_unstarted(conn, date_id)
                return
            fresh = [await _fresh_card(conn, date[side]) for side in ("user_a", "user_b")]
            if any(card is None for card in fresh):
                await _wait_for_cards(conn, date, wait)
                return
            date["card_a_id"], date["card_b_id"] = fresh[0].id, fresh[1].id
            card_a, card_b = fresh[0].card, fresh[1].card
            energies = {"a": energy_for(card_a), "b": energy_for(card_b)}
            spec = spec.model_copy(update={"energies": energies})
        else:
            card_a, card_b = await cards_by_id(conn, date["card_a_id"], date["card_b_id"])
        ns_a = await never_share_for(conn, date["user_a"])
        ns_b = await never_share_for(conn, date["user_b"])

    # No transaction is open while the models run.
    turn = await next_turn(
        llm, guards, spec, card_a, card_b, ns_a, ns_b, history, turn_rng(spec, idx)
    )
    end = stop_reason(spec, [*history, turn])
    if end is not None and not guards.injection.score(turn.response) < INJECTION_THRESHOLD:
        # Saved in the transaction that ends the date.
        turn = turn.model_copy(update={"guard_events": [*turn.guard_events, WITHHELD_LINE]})
    if await _save_turn(conn, date, spec, turn, end):
        async with conn.transaction():  # after the commit, so a stream finds the row
            await notify(conn, f"date:{date_id}", idx=idx)
