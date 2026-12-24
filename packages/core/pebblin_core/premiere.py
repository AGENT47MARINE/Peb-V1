"""The premiere: a long date made when a chat opens, read once by the editor, then played
back on one phone, or on both at once with Watch together.

The server's clock paces Watch together: both phones show `current_line` of the session's
`started_at`. Reactions are saved, and reach the other phone through `premiere:<date_id>`.

The API imports this module, so it reaches no model (A10): only `run_review`, which the
worker runs, imports the editor, and only when called. No function here commits a
transaction its caller opened; those whose writes must go together run in a transaction
block of their own, which is a savepoint inside the caller's transaction.
"""

import logging
import math
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal

from psycopg import AsyncConnection
from psycopg.rows import class_row, dict_row, tuple_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from pebblin_core.activity import Tell, notify, push, push_all
from pebblin_core.config import Settings
from pebblin_core.dates.runner import (
    DONE_HANDLERS,
    WITHHELD_LINE,
    cards_by_id,
    load_turns,
    start_date,
)
from pebblin_core.dates.scenarios import Speaker, load_scenarios
from pebblin_core.jobs import DEAD_HOOKS, Priority, enqueue
from pebblin_core.locks import lock_pair
from pebblin_core.matching.modes import CONSENT_HANDLERS, Consents
from pebblin_core.persona.refresh import request_style_notes
from pebblin_core.persona.store import never_share_for

if TYPE_CHECKING:
    from pebblin_core.dates.engine import TurnGuards
    from pebblin_core.llm.types import LLM

log = logging.getLogger(__name__)

LEAD_IN = timedelta(seconds=2)
"""From a join to the first line, so both phones are ready for it."""
UNAVAILABLE = "Watch together isn't available for this chat"
ReactionKind = Literal["so_me", "not_me", "laugh", "love", "cringe"]
CardStatus = Literal["generating", "ready", "unavailable"]
OWN_LINES_ONLY = ("so_me", "not_me")
LIVE_SESSION = ("inviting", "playing")
REVIEW_GRACE = timedelta(minutes=10)
"""How long a finished premiere may wait with no review job alive before it fails."""
RETRY_AFTER = timedelta(minutes=10)
"""From a premiere failing to the next try for its chat."""
MAX_FAILED = 3
"""A chat whose premiere has failed this many times gets no more tries."""


class NoPremiere(LookupError):
    """No such premiere or session, or not the caller's."""


class Gone(Exception):
    """The premiere's chat has closed, its date stopped or failed, or the invite lapsed."""


class NotNow(Exception):
    """Not ready yet, or not allowed as things stand. The message is copy for the app."""


def current_line(started_at: datetime, now: datetime, n_turns: int, line_s: float) -> int:
    """The line every phone shows `now`. It counts from `started_at` on the server's clock,
    and stays at 0 during the lead-in."""
    elapsed = (now - started_at).total_seconds()
    return max(0, min(n_turns - 1, math.floor(elapsed / line_s)))


def card_status(date_status: str, reviewed: bool) -> CardStatus:
    """The premiere card in a chat: being made until the editor has read it, ready after,
    and unavailable once it failed or was aborted."""
    if date_status in ("failed", "aborted"):
        return "unavailable"
    return "ready" if date_status == "done" and reviewed else "generating"


# --- the premiere and who may see it ---


@dataclass(frozen=True)
class Premiere:
    id: int
    chat_id: int
    users: tuple[int, int]
    """Sides a and b."""
    names: tuple[str, str]
    synthetic: tuple[bool, bool]
    watch_together: tuple[bool, bool]
    status: str
    """The date's."""
    chat_open: bool
    reviewed: bool
    scenario_id: str
    max_turns: int
    saved_turns: int

    def side(self, user_id: int) -> Speaker:
        return "a" if user_id == self.users[0] else "b"

    def other(self, user_id: int) -> int:
        return self.users[1] if user_id == self.users[0] else self.users[0]

    def is_synthetic(self, user_id: int) -> bool:
        return self.synthetic[self.users.index(user_id)]

    @property
    def gone(self) -> bool:
        return card_status(self.status, self.reviewed) == "unavailable" or not self.chat_open

    def them(self, user_id: int) -> tuple[str, bool]:
        """The other person's first name, and whether they are an AI persona."""
        i = 1 if user_id == self.users[0] else 0
        return self.names[i], self.synthetic[i]

    @property
    def can_watch_together(self) -> bool:
        return all(self.watch_together)

    @property
    def title(self) -> str:
        return load_scenarios()[self.scenario_id].title

    def eta_minutes(self, settings: Settings) -> int:
        """Minutes until it is ready: the turns it may still take, then the swap to the
        editor and its review, timed as the first drop's estimate times a trailer."""
        left = max(self.max_turns - self.saved_turns, 0)
        seconds = left * settings.p50_turn_seconds
        seconds += settings.editor_swap_seconds + settings.trailer_seconds
        return math.ceil(seconds / 60) + 1


_PREMIERE = """
SELECT d.id, d.chat_id, d.user_a, d.user_b, coalesce(ua.first_name, ''),
       coalesce(ub.first_name, ''), ua.is_synthetic, ub.is_synthetic,
       ua.watch_together, ub.watch_together, d.status, c.status = 'open', d.scenario_id,
       (d.spec->>'max_turns')::int,
       EXISTS (SELECT 1 FROM premiere_reviews r WHERE r.date_id = d.id),
       (SELECT count(*) FROM date_turns t WHERE t.date_id = d.id)
FROM dates d
JOIN chats c ON c.id = d.chat_id
JOIN users ua ON ua.id = d.user_a
JOIN users ub ON ub.id = d.user_b
WHERE d.id = %s AND d.kind = 'premiere'
"""
_LOCKS = {
    None: "",
    # A block or unmatch closes the chat, so it takes turns with what holds this.
    "chat": " FOR SHARE OF c",
    # Switching Watch together off updates the user's row, so it takes turns too.
    "chat_and_users": " FOR SHARE OF c, ua, ub",
}


async def load_premiere(
    conn: AsyncConnection,
    date_id: int,
    user_id: int,
    *,
    lock: Literal["chat", "chat_and_users"] | None = None,
) -> Premiere:
    """The premiere, for one of its two people. NoPremiere for anyone else."""
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(_PREMIERE + _LOCKS[lock], (date_id,))
    row = await cur.fetchone()
    if row is None or user_id not in (row[2], row[3]):
        raise NoPremiere("no such premiere")
    (did, chat_id, a, b, name_a, name_b, syn_a, syn_b, wt_a, wt_b, status, chat_open,
     scenario, max_turns, reviewed, saved) = row
    return Premiere(
        did, chat_id, (a, b), (name_a, name_b), (syn_a, syn_b), (wt_a, wt_b), status,
        chat_open, reviewed, scenario, max_turns, saved,
    )


def check_watchable(premiere: Premiere) -> None:
    """Raise Gone when it can no longer be watched, NotNow until the editor has read it."""
    if premiere.gone:
        raise Gone("This premiere is no longer available")
    if not premiere.reviewed:
        raise NotNow("The premiere isn't ready yet")


async def start_premiere(conn: AsyncConnection, chat_id: int) -> int | None:
    """Start the open chat's premiere, unless either person has AI dates off. Returns the
    date's id, or None. Again for the same chat, it returns the premiere being made or
    made; one that failed or was aborted no longer counts, so a new one starts (A29).

    Call it holding the pair's lock, so a block or an unmatch either sees the new premiere
    and aborts it, or has closed the chat before this reads it."""
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "SELECT m.user_a, m.user_b, bool_or(u.ai_mode = 'off') FROM chats c "
        "JOIN matches m ON m.id = c.match_id JOIN users u ON u.id IN (m.user_a, m.user_b) "
        "WHERE c.id = %s AND c.status = 'open' GROUP BY m.user_a, m.user_b",
        (chat_id,),
    )
    row = await cur.fetchone()
    if row is None or row[2]:
        return None
    return await start_date(conn, "premiere", row[0], row[1], chat_id=chat_id)


# --- the editor's review ---


async def on_premiere_done(conn: AsyncConnection, date_id: int) -> None:
    """The last turn is saved: the editor reads the premiere next."""
    await enqueue(
        conn,
        "premiere.review",
        {"date_id": date_id},
        Priority.PREMIERE_REVIEW,
        dedupe_key=f"review:{date_id}",
    )


DONE_HANDLERS["premiere"] = on_premiere_done


async def run_review(
    conn: AsyncConnection, date_id: int, llm: "LLM", guards: "TurnGuards"
) -> None:
    """The `premiere.review {date_id}` job. Worker only.

    Saves the editor's default moments, question and hidden signals, marks the lines it
    flagged as invented, and tells both people it is ready (AI personas have no phone).
    Until this commits, the app is shown none of the premiere's lines. A review that comes
    back once the premiere is no longer done (the sweep failed it meanwhile) stores nothing
    and tells nobody.
    """
    from pebblin_core.dates.editor import review_premiere

    async with conn.transaction():
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute(
            "SELECT user_a, user_b, card_a_id, card_b_id FROM dates d "
            "JOIN chats c ON c.id = d.chat_id WHERE d.id = %s "
            "AND d.kind = 'premiere' AND d.status = 'done' AND c.status = 'open' "
            "AND NOT EXISTS (SELECT 1 FROM premiere_reviews r WHERE r.date_id = d.id)",
            (date_id,),
        )
        date = await cur.fetchone()
        if date is None:
            return  # reviewed already, deleted, or its chat closed: no editor call
        turns = await load_turns(conn, date_id)
        card_a, card_b = await cards_by_id(conn, date["card_a_id"], date["card_b_id"])
        ns_a = await never_share_for(conn, date["user_a"])
        ns_b = await never_share_for(conn, date["user_b"])

    # No transaction is open while the model runs.
    review = await review_premiere(
        llm, turns, card_a, card_b, guards=guards, ns_a=ns_a, ns_b=ns_b
    )
    async with conn.transaction():
        cur = conn.cursor(row_factory=tuple_row)
        # The date's row first: failing the premiere updates it, so that cannot slip
        # between this check and the writes.
        await cur.execute("SELECT status FROM dates WHERE id = %s FOR NO KEY UPDATE", (date_id,))
        row = await cur.fetchone()
        if row is None or row[0] != "done":
            return
        # Then its chat, shared: a block or an unmatch closing it now is waited for and
        # seen, so nobody it shuts out is told the premiere is ready (final review B minor).
        await cur.execute(
            "SELECT c.status FROM dates d JOIN chats c ON c.id = d.chat_id WHERE d.id = %s "
            "FOR SHARE OF c",
            (date_id,),
        )
        chat = await cur.fetchone()
        if chat is None or chat[0] != "open":
            return
        await cur.execute(
            "INSERT INTO premiere_reviews (date_id, default_moments, ask_in_person, signals) "
            "VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
            (date_id, review.default_moments, review.ask_in_person,
             Jsonb(review.signals.model_dump())),
        )
        if cur.rowcount == 0:
            return
        await cur.execute(
            "UPDATE date_turns SET flagged_invented = true WHERE date_id = %s AND idx = ANY(%s)",
            (date_id, [flag.turn for flag in review.flags]),
        )
        await cur.execute(
            "SELECT d.chat_id, u.id FROM dates d JOIN chats c ON c.id = d.chat_id "
            "JOIN users u ON u.id IN (d.user_a, d.user_b) "
            "WHERE d.id = %s AND c.status = 'open' AND NOT u.is_synthetic ORDER BY u.id",
            (date_id,),
        )
        for chat_id, user_id in await cur.fetchall():
            await push(conn, user_id, "premiere_ready", {"date_id": date_id, "chat_id": chat_id})
        await notify(conn, f"premiere:{date_id}", status="ready")


# --- premieres that fail, and the next try ---


async def _review_dead(conn: AsyncConnection, payload: dict) -> None:
    """The editor kept failing and the review job died: its premiere fails now, in the
    job's own transaction, so the retry can start the next one."""
    date_id = payload["date_id"]
    cur = await conn.execute(
        "UPDATE dates d SET status = 'failed', end_reason = 'no_review', ended_at = now() "
        "WHERE d.id = %s AND d.kind = 'premiere' AND d.status = 'done' "
        "AND NOT EXISTS (SELECT 1 FROM premiere_reviews r WHERE r.date_id = d.id)",
        (date_id,),
    )
    if cur.rowcount:
        log.warning("premiere %s failed: its review job died", date_id)


DEAD_HOOKS["premiere.review"] = _review_dead


async def fail_unreviewed(conn: AsyncConnection) -> list[int]:
    """Finished premieres whose review is not coming fail, so their chat can try again:
    no review saved, and no `premiere.review` job queued, running, or ended in the last
    `REVIEW_GRACE`. A review job that dies fails its premiere itself; this is the backstop
    for one that was lost. Returns their ids. On the database's clock, which wrote the
    times compared (final review B minor)."""
    async with conn.transaction():
        cur = conn.cursor(row_factory=tuple_row)
        await cur.execute(
            "UPDATE dates d SET status = 'failed', end_reason = 'no_review', ended_at = now() "
            "WHERE d.kind = 'premiere' AND d.status = 'done' "
            "AND d.ended_at < now() - %(grace)s::interval "
            "AND NOT EXISTS (SELECT 1 FROM premiere_reviews r WHERE r.date_id = d.id) "
            "AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.kind = 'premiere.review' "
            "AND j.payload->>'date_id' = d.id::text "
            "AND (j.status IN ('queued', 'running') "
            "OR j.updated_at >= now() - %(grace)s::interval)) "
            "RETURNING d.id",
            {"grace": REVIEW_GRACE},
        )
        failed = [date_id for (date_id,) in await cur.fetchall()]
    for date_id in failed:
        log.warning("premiere %s failed: its review never finished", date_id)
    return failed


async def retry_failed(conn: AsyncConnection) -> list[int]:
    """Open chats whose newest premiere failed at least `RETRY_AFTER` ago, on the
    database's clock, get a new one, until `MAX_FAILED` have failed. An aborted premiere is
    not tried again: only its chat closing aborts it. Returns the new premieres' ids.

    Each chat's try runs in a transaction of its own that takes the pair's lock first, as
    `block` and `unmatch` do, then checks again that the chat is open. A try that raises is
    logged and the next chat's goes ahead."""
    async with conn.transaction():
        cur = conn.cursor(row_factory=tuple_row)
        await cur.execute(
            "SELECT c.id, m.user_a, m.user_b FROM chats c JOIN matches m ON m.id = c.match_id "
            "JOIN LATERAL (SELECT d.status, coalesce(d.ended_at, d.created_at) AS ended "
            "FROM dates d WHERE d.chat_id = c.id AND d.kind = 'premiere' "
            "ORDER BY d.id DESC LIMIT 1) newest ON true "
            "WHERE c.status = 'open' AND newest.status = 'failed' "
            "AND newest.ended <= now() - %s::interval "
            "AND (SELECT count(*) FROM dates d WHERE d.chat_id = c.id "
            "AND d.kind = 'premiere' AND d.status = 'failed') < %s ORDER BY c.id",
            (RETRY_AFTER, MAX_FAILED),
        )
        chats = await cur.fetchall()
    started = []
    for chat_id, a, b in chats:
        try:
            async with conn.transaction():
                await lock_pair(conn, a, b)
                date_id = await start_premiere(conn, chat_id)  # None once the chat closed
        except Exception as exc:
            # The class name only: a message can carry turn text.
            log.warning("premiere retry for chat %s failed: %s", chat_id, type(exc).__name__)
            continue
        if date_id is not None:
            started.append(date_id)
    return started


# --- Watch together sessions ---


@dataclass(frozen=True)
class Session:
    id: int
    date_id: int
    mode: str
    status: str
    invited_by: int
    invited_at: datetime
    started_at: datetime | None

    def shown_status(self, now: datetime, invite_seconds: float) -> str:
        """Its status as the app sees it: an invite past the window has lapsed, even
        before the tick records it."""
        if self.status == "inviting" and (now - self.invited_at).total_seconds() > invite_seconds:
            return "lapsed"
        return self.status


_SESSION = (
    "SELECT id, date_id, mode, status, invited_by, invited_at, started_at FROM premiere_sessions"
)


async def latest_session(conn: AsyncConnection, date_id: int) -> Session | None:
    """The premiere's newest Watch together session, live or not."""
    cur = conn.cursor(row_factory=class_row(Session))
    await cur.execute(
        f"{_SESSION} WHERE date_id = %s AND mode = 'together' ORDER BY id DESC LIMIT 1",
        (date_id,),
    )
    return await cur.fetchone()


async def lapse_invites(
    conn: AsyncConnection,
    now: datetime,
    invite_seconds: float,
    *,
    date_id: int | None = None,
    tells: list[Tell] | None = None,
) -> int:
    """Invites older than the window lapse: the inviter's stream hears of it, and the
    other person gets `watch_missed` while their chat is open. Every premiere's, or one's.
    Returns how many. The pushes are added to `tells` for a caller that has more to lock."""
    async with conn.transaction():
        cur = conn.cursor(row_factory=tuple_row)
        await cur.execute(
            "UPDATE premiere_sessions s SET status = 'lapsed' "
            "FROM dates d JOIN chats c ON c.id = d.chat_id "
            "JOIN users ua ON ua.id = d.user_a JOIN users ub ON ub.id = d.user_b "
            "WHERE d.id = s.date_id AND s.status = 'inviting' "
            "AND s.invited_at < %(now)s - make_interval(secs => %(window)s) "
            "AND (%(date)s::bigint IS NULL OR s.date_id = %(date)s) "
            "RETURNING s.id, s.date_id, "
            "CASE WHEN s.invited_by = d.user_a THEN d.user_b ELSE d.user_a END, "
            "CASE WHEN s.invited_by = d.user_a THEN ub.is_synthetic ELSE ua.is_synthetic END, "
            "c.status = 'open'",
            {"now": now, "window": invite_seconds, "date": date_id},
        )
        rows = await cur.fetchall()
        told: list[Tell] = []
        for session_id, lapsed_date, invitee, synthetic, chat_open in rows:
            if chat_open and not synthetic:
                told.append((invitee, "watch_missed",
                             {"date_id": lapsed_date, "session_id": session_id}))
            await notify(conn, f"premiere:{lapsed_date}", session=session_id, status="lapsed")
        if tells is None:
            await push_all(conn, told)
        else:
            tells += told
    return len(rows)


async def finish_sessions(
    conn: AsyncConnection, now: datetime, line_seconds: float, *, date_id: int | None = None
) -> int:
    """Playing sessions whose last line has had its time end, so the premiere can be
    watched together again. Every premiere's, or one's. Returns how many."""
    async with conn.transaction():
        cur = conn.cursor(row_factory=tuple_row)
        await cur.execute(
            "UPDATE premiere_sessions s SET status = 'done' WHERE s.status = 'playing' "
            "AND s.started_at + make_interval(secs => %(line)s * "
            "(SELECT count(*) FROM date_turns t WHERE t.date_id = s.date_id)) <= %(now)s "
            "AND (%(date)s::bigint IS NULL OR s.date_id = %(date)s) RETURNING s.id, s.date_id",
            {"now": now, "line": line_seconds, "date": date_id},
        )
        rows = await cur.fetchall()
        for session_id, done_date in rows:
            await notify(conn, f"premiere:{done_date}", session=session_id, status="done")
    return len(rows)


async def close_sessions(conn: AsyncConnection, chat_id: int) -> int:
    """The chat has closed, by a block or an unmatch: its premieres' live sessions end, an
    invite lapsing and playback stopping. Nobody is told; the streams hear it and close.
    Returns how many.

    Call it after closing the chat, in the same transaction: the chat's row first, then
    the sessions, the order `invite` and `join` take them in.
    """
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "UPDATE premiere_sessions s "
        "SET status = CASE s.status WHEN 'inviting' THEN 'lapsed' ELSE 'done' END "
        "FROM dates d WHERE d.id = s.date_id AND d.chat_id = %s "
        "AND s.status IN ('inviting', 'playing') RETURNING s.id, s.date_id, s.status",
        (chat_id,),
    )
    rows = await cur.fetchall()
    for session_id, date_id, status in rows:
        await notify(conn, f"premiere:{date_id}", session=session_id, status=status)
    return len(rows)


async def invite(
    conn: AsyncConnection,
    date_id: int,
    user_id: int,
    now: datetime,
    *,
    invite_seconds: float,
    line_seconds: float,
) -> Session:
    """Watch together: create the premiere's one inviting or playing session, or return
    the one there is, so two taps make one session. A new invite tells the other person
    `watch_invite`. An AI persona on the other side joins at once and reacts by rule.

    Raises NoPremiere for someone not in the premiere, Gone, and NotNow when it is not
    ready or either person has Watch together off.
    """
    async with conn.transaction():
        premiere = await load_premiere(conn, date_id, user_id, lock="chat_and_users")
        check_watchable(premiere)
        if not premiere.can_watch_together:
            raise NotNow(UNAVAILABLE)
        # Ended sessions no longer hold the premiere's one live place.
        tells: list[Tell] = []
        await lapse_invites(conn, now, invite_seconds, date_id=date_id, tells=tells)
        await finish_sessions(conn, now, line_seconds, date_id=date_id)
        other = premiere.other(user_id)
        persona = premiere.is_synthetic(other)
        cur = conn.cursor(row_factory=tuple_row)
        await cur.execute(
            "INSERT INTO premiere_sessions (date_id, mode, status, invited_by, invited_at, "
            "started_at) VALUES (%s, 'together', %s, %s, %s, %s) "
            "ON CONFLICT (date_id) WHERE mode = 'together' AND status IN ('inviting', 'playing') "
            "DO NOTHING RETURNING id",
            (date_id, "playing" if persona else "inviting", user_id, now,
             now + LEAD_IN if persona else None),
        )
        if created := await cur.fetchone():
            if persona:
                await _persona_reacts(conn, premiere, other)
            else:
                tells.append((other, "watch_invite",
                              {"date_id": date_id, "session_id": created[0]}))
            await notify(conn, f"premiere:{date_id}", session=created[0])
        await push_all(conn, tells)
        return await latest_session(conn, date_id)


async def _persona_reacts(conn: AsyncConnection, premiere: Premiere, persona: int) -> None:
    """An AI persona's reactions are rule-based, never written by a model: 🥰 on its agent's
    line with the highest interest, 😂 on the next, both only where its interest rose, and
    "So me" on its first line. Lines withheld or flagged as invented are left alone."""
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "SELECT t.idx, t.interest_delta FROM date_turns t WHERE t.date_id = %(date)s "
        "AND t.speaker = %(side)s AND NOT t.flagged_invented AND NOT t.guard_events ? %(mark)s "
        "AND NOT EXISTS (SELECT 1 FROM date_turns n WHERE n.date_id = t.date_id "
        "AND n.idx = t.idx + 1 AND n.withheld_input) ORDER BY t.idx",
        {"date": premiere.id, "side": premiere.side(persona), "mark": WITHHELD_LINE},
    )
    lines = await cur.fetchall()
    if not lines:
        return
    strongest = sorted(
        (line for line in lines if line[1] > 0), key=lambda line: (-line[1], line[0])
    )
    picks = [(lines[0][0], "so_me")]
    picks += [(line[0], kind) for line, kind in zip(strongest, ("love", "laugh"))]
    await _reactions_in_turn(conn, premiere.id)
    for turn_idx, kind in picks:
        await cur.execute(
            "INSERT INTO reactions (date_id, turn_idx, user_id, kind) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT DO NOTHING",
            (premiere.id, turn_idx, persona, kind),
        )


async def join(
    conn: AsyncConnection, session_id: int, user_id: int, now: datetime, *, invite_seconds: float
) -> Session:
    """The other person joins within the window: playback starts after the lead-in, on
    both phones at once. Joining a session already playing returns it.

    Raises NoPremiere for someone not in the premiere, Gone when the invite has lapsed or
    ended or the premiere is gone, and NotNow for the inviter.
    """
    async with conn.transaction():
        cur = conn.cursor(row_factory=class_row(Session))
        query = f"{_SESSION} WHERE id = %s AND mode = 'together'"
        await cur.execute(query, (session_id,))
        if (found := await cur.fetchone()) is None:
            raise NoPremiere("no such session")
        # The chat before the session, as `invite` and a block take them.
        premiere = await load_premiere(conn, found.date_id, user_id, lock="chat")
        await cur.execute(query + " FOR UPDATE", (session_id,))
        if (session := await cur.fetchone()) is None:
            raise NoPremiere("no such session")
        if premiere.gone:
            raise Gone("This premiere is no longer available")
        if session.status == "playing":
            return session
        if session.shown_status(now, invite_seconds) != "inviting":
            raise Gone("The invite has lapsed")
        if session.invited_by == user_id:
            raise NotNow("Waiting for them to join")
        await cur.execute(
            "UPDATE premiere_sessions SET status = 'playing', started_at = %s WHERE id = %s "
            "RETURNING id, date_id, mode, status, invited_by, invited_at, started_at",
            (now + LEAD_IN, session_id),
        )
        session = await cur.fetchone()
        await notify(conn, f"premiere:{session.date_id}", session=session_id, status="playing")
        return session


async def on_watch_together_change(
    conn: AsyncConnection, user_id: int, old: Consents, new: Consents
) -> None:
    """Switching Watch together off cancels the user's pending invites, sent or received
    (spec 5.3): they lapse, and the inviter's stream hears of it."""
    if not old.watch_together or new.watch_together:
        return
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "UPDATE premiere_sessions s SET status = 'lapsed' FROM dates d "
        "WHERE d.id = s.date_id AND s.status = 'inviting' AND %s IN (d.user_a, d.user_b) "
        "RETURNING s.id, s.date_id",
        (user_id,),
    )
    for session_id, date_id in await cur.fetchall():
        await notify(conn, f"premiere:{date_id}", session=session_id, status="lapsed")


CONSENT_HANDLERS.append(on_watch_together_change)


# --- reactions ---


async def _reactions_in_turn(conn: AsyncConnection, date_id: int) -> None:
    """Reactions to one premiere, and refreshes of its recap, take turns until the
    transaction ends. A reaction's id is drawn while this is held, so ids commit in order,
    and a stream that has seen one id has seen every smaller one. Taking it again in the
    same transaction is free."""
    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"reactions:{date_id}",)
    )


async def add_reaction(
    conn: AsyncConnection, date_id: int, user_id: int, turn_idx: int, kind: ReactionKind
) -> int:
    """Save a reaction, once, and return its id. A new "Not me" is also a correction that
    the user's style notes are rewritten from. The caller has checked the line: one shown
    to the user, and their own agent's for "So me" and "Not me".

    Raises NoPremiere, Gone and NotNow as `load_premiere` and `check_watchable` do.
    """
    async with conn.transaction():
        # First, so the user's corrections are numbered in the order they commit, which
        # `style_notes_upto` relies on.
        await conn.execute("SELECT 1 FROM users WHERE id = %s FOR NO KEY UPDATE", (user_id,))
        check_watchable(await load_premiere(conn, date_id, user_id, lock="chat"))
        await _reactions_in_turn(conn, date_id)
        cur = conn.cursor(row_factory=tuple_row)
        await cur.execute(
            "INSERT INTO reactions (date_id, turn_idx, user_id, kind) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT DO NOTHING RETURNING id",
            (date_id, turn_idx, user_id, kind),
        )
        if (row := await cur.fetchone()) is None:
            await cur.execute(
                "SELECT id FROM reactions WHERE date_id = %s AND turn_idx = %s "
                "AND user_id = %s AND kind = %s",
                (date_id, turn_idx, user_id, kind),
            )
            return (await cur.fetchone())[0]
        if kind == "not_me":
            await cur.execute(
                "INSERT INTO agent_corrections (user_id, date_id, turn_idx, reason) "
                "VALUES (%s, %s, %s, 'not_me')",
                (user_id, date_id, turn_idx),
            )
            await request_style_notes(conn, user_id)
        await notify(conn, f"premiere:{date_id}", reaction=row[0])
        return row[0]


# --- the recap ---


@dataclass(frozen=True)
class ReviewPicks:
    """What the recap uses from the editor's review."""

    default_moments: list[int]
    ask_in_person: str | None


@dataclass(frozen=True)
class MomentTurn:
    """A line that may be a moment: shown to both people, and not flagged as invented."""

    idx: int
    speaker_name: str
    text: str


class Moment(BaseModel):
    turn_idx: int
    speaker_name: str
    text: str
    reactions: dict[str, int]


class RecapView(BaseModel):
    """No score and no verdict: moments and a question."""

    moments: list[Moment]
    ask_in_person: str | None


def compute_recap(
    reactions: Iterable[tuple[int, str]], review: ReviewPicks, turns: list[MomentTurn]
) -> RecapView:
    """The three most-reacted moments, ties going to the editor's order, filled up from
    the editor's default moments. In code, with no model call."""
    lines = {turn.idx: turn for turn in turns}
    counts: dict[int, Counter] = {}
    for turn_idx, kind in reactions:
        if turn_idx in lines:
            counts.setdefault(turn_idx, Counter())[kind] += 1
    editor_order = {idx: i for i, idx in enumerate(review.default_moments)}
    top = sorted(
        counts,
        key=lambda idx: (-counts[idx].total(), editor_order.get(idx, len(editor_order)), idx),
    )[:3]
    for idx in review.default_moments:
        if len(top) == 3:
            break
        if idx in lines and idx not in top:
            top.append(idx)
    return RecapView(
        moments=[
            Moment(
                turn_idx=idx,
                speaker_name=lines[idx].speaker_name,
                text=lines[idx].text,
                reactions=dict(counts.get(idx, {})),
            )
            for idx in top
        ],
        ask_in_person=review.ask_in_person,
    )


async def refresh_recap(
    conn: AsyncConnection, date_id: int, lines: list[MomentTurn], *, create: bool = False
) -> RecapView | None:
    """Compute the recap from every reaction so far and save it. `create` makes the first
    one, when the first viewer finishes; otherwise only an existing recap is updated, and
    None is returned when there is none. `lines` are the ones that may be moments."""
    # Refreshes take turns with each other and with new reactions, so the last to save
    # has read every reaction.
    await _reactions_in_turn(conn, date_id)
    cur = conn.cursor(row_factory=tuple_row)
    if not create:
        await cur.execute("SELECT 1 FROM recaps WHERE date_id = %s", (date_id,))
        if await cur.fetchone() is None:
            return None
    await cur.execute(
        "SELECT default_moments, ask_in_person FROM premiere_reviews WHERE date_id = %s",
        (date_id,),
    )
    picks = ReviewPicks(*await cur.fetchone())
    await cur.execute("SELECT turn_idx, kind FROM reactions WHERE date_id = %s", (date_id,))
    recap = compute_recap(await cur.fetchall(), picks, lines)
    await cur.execute(
        "INSERT INTO recaps (date_id, moments, ask_in_person) VALUES (%s, %s, %s) "
        "ON CONFLICT (date_id) DO UPDATE SET moments = excluded.moments, "
        "ask_in_person = excluded.ask_in_person, updated_at = now()",
        (date_id, Jsonb([m.model_dump() for m in recap.moments]), recap.ask_in_person),
    )
    await notify(conn, f"premiere:{date_id}", recap=True)
    return recap


async def recap_saved_at(conn: AsyncConnection, date_id: int) -> datetime | None:
    """When the recap was last saved, for a stream to tell that it changed."""
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute("SELECT updated_at FROM recaps WHERE date_id = %s", (date_id,))
    row = await cur.fetchone()
    return row and row[0]


async def saved_recap(conn: AsyncConnection, date_id: int) -> RecapView | None:
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute("SELECT moments, ask_in_person FROM recaps WHERE date_id = %s", (date_id,))
    row = await cur.fetchone()
    return None if row is None else RecapView(moments=row[0], ask_in_person=row[1])
