"""A short date's trailer: queued when the date is done, saved once the editor has written
it, and shown the same to both people (spec 5.5, 5.6).

The API may import this module, so it reaches no model (A10): the worker's `trailer.write`
job calls the editor between `trailer_inputs` and `save_trailer`, with no transaction open.
Importing it registers the short kind's done handler and what happens when its job dies.
"""

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from psycopg import AsyncConnection
from psycopg.rows import dict_row, tuple_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from pebblin_core.activity import push_all
from pebblin_core.dates.editor_models import Trailer, TrailerResult
from pebblin_core.dates.runner import (
    DONE_HANDLERS,
    NO_TRAILER_COMING,
    cards_by_id,
    load_turns,
    release_items,
)
from pebblin_core.guards.output import mask_never_share
from pebblin_core.jobs import DEAD_HOOKS, Priority, enqueue
from pebblin_core.locks import lock_pair
from pebblin_core.matching.intents import pair_ended
from pebblin_core.persona.card import DateCard
from pebblin_core.persona.store import never_share_for

if TYPE_CHECKING:
    from pebblin_core.dates.engine import StoredTurn

log = logging.getLogger(__name__)

TRAILER_LABEL = "AI-generated from your agents' date"


# --- queueing ---


async def enqueue_trailer(conn: AsyncConnection, date_id: int) -> None:
    """Queue the date's `trailer.write` job, unless it ever had one. Does not commit.

    One job per date, retries included. Once that has ended without a trailer the cards are
    plain, and an Ask-me-first Like on them is interest (`act`): a second job could bring a
    trailer that its giver never answered."""
    cur = await conn.execute(
        "SELECT 1 FROM jobs WHERE kind = 'trailer.write' AND payload->>'date_id' = %s::text",
        (date_id,),
    )
    if await cur.fetchone() is not None:
        return
    await enqueue(
        conn,
        "trailer.write",
        {"date_id": date_id},
        Priority.TRAILER,
        dedupe_key=f"trailer:{date_id}",
    )


async def on_short_done(conn: AsyncConnection, date_id: int) -> None:
    """A short date is done. If it belongs to a drop still being prepared, its trailer waits:
    the drop's batch queues all of them together, so the laptop swaps models once (spec 6.1,
    A21). Any other date, an Ask-me-first send or one that ended after its batch, has its
    trailer queued now."""
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "SELECT EXISTS (SELECT 1 FROM drop_items i JOIN drops d ON d.id = i.drop_id "
        "WHERE i.date_id = %s AND d.prepared_at IS NULL)",
        (date_id,),
    )
    (in_batch,) = await cur.fetchone()
    if not in_batch:
        await enqueue_trailer(conn, date_id)


DONE_HANDLERS["short"] = on_short_done


async def _trailer_dead(conn: AsyncConnection, payload: dict) -> None:
    """The trailer could not be written (the editor kept failing). The items waiting on it
    become plain cards rather than stay "preparing" until they expire: the drop at its hour
    leaves an Ask-me-first send alone (A21), so nothing else would release them."""
    await release_items(conn, payload["date_id"])


DEAD_HOOKS["trailer.write"] = _trailer_dead

# --- writing: the worker's `trailer.write` job ---


@dataclass(frozen=True)
class TrailerInputs:
    """What the editor reads: the saved turns and the cards the date ran on."""

    turns: list["StoredTurn"]
    card_a: DateCard
    card_b: DateCard
    ns_a: list[str]
    ns_b: list[str]


async def trailer_inputs(conn: AsyncConnection, date_id: int) -> TrailerInputs | None:
    """The editor's inputs, read in a transaction of their own. None when no trailer is to
    be written: the date is not a done short date (a mode change withdrew it), it has its
    trailer already, or the pair has blocked or unmatched."""
    async with conn.transaction():
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute(
            "SELECT user_a, user_b, card_a_id, card_b_id FROM dates d "
            "WHERE id = %s AND kind = 'short' AND status = 'done' "
            "AND NOT EXISTS (SELECT 1 FROM trailers t WHERE t.date_id = d.id)",
            (date_id,),
        )
        date = await cur.fetchone()
        if date is None or await pair_ended(conn, date["user_a"], date["user_b"]):
            return None
        card_a, card_b = await cards_by_id(conn, date["card_a_id"], date["card_b_id"])
        return TrailerInputs(
            turns=await load_turns(conn, date_id),
            card_a=card_a,
            card_b=card_b,
            ns_a=await never_share_for(conn, date["user_a"]),
            ns_b=await never_share_for(conn, date["user_b"]),
        )


# The items to announce: their owner sent their agent, has a phone (AI personas have none),
# and has been shown the item already (an undelivered drop announces itself).
_ANNOUNCE = """
UPDATE drop_items i SET created_at = now()
FROM users u, pair_intents p
WHERE i.id = ANY(%s) AND u.id = i.user_id AND NOT u.is_synthetic
  AND p.actor_id = i.user_id AND p.target_id = i.target_id AND p.intent = 'sent_agent'
  AND NOT EXISTS (SELECT 1 FROM drops d WHERE d.id = i.drop_id AND d.delivered_at IS NULL)
RETURNING i.id, i.user_id
"""


async def save_trailer(conn: AsyncConnection, date_id: int, result: TrailerResult) -> int | None:
    """Store the editor's trailer and show it, all in one transaction. Returns the trailer's
    id, or None when nothing was stored: the date is no longer done (a mode change withdrew
    it while the editor wrote), the pair blocked or unmatched, another job stored it, its
    job was given up as lost meanwhile (the cards are plain, and may have been answered), or
    no best line was left to quote: then the items waiting on it become plain cards.

    - The turns the editor flagged are marked, for "not confirmed: ask them".
    - Each drop item still linked to the date and open becomes a trailer card: one still
      preparing, or one a late date left plain ("they are shown it", spec 5.3). Items acted
      on or withdrawn were unlinked from the date, so they never come back.
    - A pair already chatting gets the icebreaker on their chat, and nobody is told.
    - Otherwise the item of someone who sent their agent moves to the top ("Trailer ready")
      and is announced with `trailer_ready`. Its NOTIFY is delivered when this commits.
    """
    async with conn.transaction():
        cur = conn.cursor(row_factory=tuple_row)
        await cur.execute("SELECT user_a, user_b FROM dates WHERE id = %s", (date_id,))
        row = await cur.fetchone()
        if row is None:  # deleted with its user
            return None
        a, b = row
        # The pair's lock first, as `act` and `block` take it; then the date's row, which a
        # mode change updates. Neither can slip between these checks and the writes.
        await lock_pair(conn, a, b)
        await cur.execute("SELECT status FROM dates WHERE id = %s FOR NO KEY UPDATE", (date_id,))
        row = await cur.fetchone()
        if row is None or row[0] != "done" or await pair_ended(conn, a, b):
            return None
        await cur.execute(
            f"SELECT 1 FROM dates d WHERE id = %s AND {NO_TRAILER_COMING}", (date_id,)
        )
        if await cur.fetchone() is not None:
            log.warning("date %s: its trailer came after its job had ended", date_id)
            return None
        if not result.trailer.best_lines:
            await release_items(conn, date_id)
            log.info("date %s: no line could be quoted, so it has no trailer", date_id)
            return None
        await cur.execute(
            "INSERT INTO trailers (date_id, content, signals) VALUES (%s, %s, %s) "
            "ON CONFLICT (date_id) DO NOTHING RETURNING id",
            (
                date_id,
                Jsonb(result.trailer.model_dump(mode="json")),
                Jsonb(result.signals.model_dump()),
            ),
        )
        row = await cur.fetchone()
        if row is None:
            return None
        (trailer_id,) = row
        await cur.execute(
            "UPDATE date_turns SET flagged_invented = true WHERE date_id = %s AND idx = ANY(%s)",
            (date_id, [flag.turn for flag in result.flags]),
        )
        await cur.execute(
            "UPDATE drop_items SET status = 'trailer' "
            "WHERE date_id = %s AND status IN ('preparing', 'plain') RETURNING id",
            (date_id,),
        )
        items = [item_id for (item_id,) in await cur.fetchall()]
        # An icebreaker the chat already suggests stays.
        await cur.execute(
            "UPDATE chats c SET icebreaker = coalesce(c.icebreaker, %(icebreaker)s) "
            "FROM matches m WHERE m.id = c.match_id AND c.status = 'open' "
            "AND least(m.user_a, m.user_b) = least(%(a)s, %(b)s) "
            "AND greatest(m.user_a, m.user_b) = greatest(%(a)s, %(b)s) RETURNING c.id",
            {"icebreaker": result.trailer.icebreaker, "a": a, "b": b},
        )
        chatting = await cur.fetchone() is not None
        if items and not chatting:
            await cur.execute(_ANNOUNCE, (items,))
            await push_all(conn, [
                (user_id, "trailer_ready", {"item_id": item_id, "date_id": date_id})
                for item_id, user_id in await cur.fetchall()
            ])
    return trailer_id


# --- what the app shows ---


class BestLine(BaseModel):
    speaker_name: str
    text: str


class TrailerView(BaseModel):
    """A trailer as the app shows it. Never its hidden signals, nor the editor's flags."""

    trailer_id: int
    """What a report of the trailer names as its target (A22)."""
    date_id: int
    best_lines: list[BestLine]
    why_click: str
    worth_knowing: str | None
    icebreaker: str
    label: str = TRAILER_LABEL


# The editor's own fallbacks (dates/editor.py), here so the API need not import the editor
# and spaCy with it. A test keeps them the same.
MASKED_WHY_CLICK = "Take a look at what they said."
MASKED_ICEBREAKER = "Hi! What did you make of our agents' date?"


async def trailer_view(conn: AsyncConnection, date_id: int) -> TrailerView | None:
    """The date's trailer for the app, or None if it has none. The lines are the editor's
    quotes, which never take a withheld or flagged line, under each speaker's first name.

    Everything is checked again against both people's never-share lists as they are now
    (item 9): a value added since the trailer was written drops its line, and editor text
    that holds one falls back. The two first names are never a leak here."""
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "SELECT t.id, t.content, ua.first_name, ub.first_name, d.user_a, d.user_b "
        "FROM trailers t JOIN dates d ON d.id = t.date_id "
        "JOIN users ua ON ua.id = d.user_a JOIN users ub ON ub.id = d.user_b "
        "WHERE t.date_id = %s",
        (date_id,),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    trailer_id, content, name_a, name_b, user_a, user_b = row
    trailer = Trailer.model_validate(content)
    names = {"a": name_a, "b": name_b}
    never_share = [*await never_share_for(conn, user_a), *await never_share_for(conn, user_b)]
    own = [name for name in (name_a, name_b) if name]

    def mask[T](text: str, placeholder: T) -> str | T:
        return mask_never_share(text, never_share, placeholder, own)

    return TrailerView(
        trailer_id=trailer_id,
        date_id=date_id,
        best_lines=[
            BestLine(speaker_name=names[quote.speaker], text=quote.text)
            for quote in trailer.best_lines
            if mask(quote.text, None) is not None
        ],
        why_click=mask(trailer.why_click, MASKED_WHY_CLICK),
        worth_knowing=trailer.worth_knowing and mask(trailer.worth_knowing, None),
        icebreaker=mask(trailer.icebreaker, MASKED_ICEBREAKER),
    )
