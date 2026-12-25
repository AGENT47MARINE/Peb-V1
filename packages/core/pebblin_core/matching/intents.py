"""Pair intents: likes, private passes and the one gate to chat; AI personas' answers;
blocks and reports.

Each person has at most one intent towards each other person. Chat opens only when both are
`interested`. The API imports this module, so it never reaches a model (A10).

`act`, `persona_decides` and `block` each run in a transaction block: a savepoint when the
caller already has a transaction open, else a transaction of their own that they commit.
"""

import random
from dataclasses import dataclass
from typing import Literal

from pgvector import Vector
from psycopg import AsyncConnection
from psycopg.rows import tuple_row

from pebblin_core.activity import Tell, forget_trailers, push_all
from pebblin_core.config import Settings
from pebblin_core.dates.runner import LIVE, NO_TRAILER_COMING, abort_date
from pebblin_core.jobs import Priority, enqueue
from pebblin_core.locks import lock_pair  # still importable from here
from pebblin_core.matching.modes import AiMode
from pebblin_core.matching.synthetic import response_delay, synthetic_interested
from pebblin_core.persona.vectors import nudge
from pebblin_core.premiere import close_sessions, start_premiere
from pebblin_core.recs.picks import PASS_DAYS, harmonic

Action = Literal["like", "interested", "pass"]
Intent = Literal["sent_agent", "interested", "passed"]
LIKES = ("sent_agent", "interested")
OPEN_ITEMS = ["preparing", "plain", "trailer"]
ReportKind = Literal["user", "message", "turn", "trailer", "persona_reply", "recap"]

# The two orders of a pair, for `(x, y) IN (...)`.
_PAIR = "((%(a)s, %(b)s), (%(b)s, %(a)s))"
_rng = random.Random()


def date_allowed(mode_a: AiMode, mode_b: AiMode, a_liked_b: bool, b_liked_a: bool) -> bool:
    """The pair rule (spec 5.3): a short date runs when neither side is Off and each side is
    scouting or has already liked the other."""
    if "off" in (mode_a, mode_b):
        return False
    return (mode_a == "scout" or a_liked_b) and (mode_b == "scout" or b_liked_a)


@dataclass(frozen=True)
class IntentResult:
    chat_id: int | None
    """The pair's open chat, once both are interested."""
    start_short_date: bool
    """The pair rule allows a short date, the target has not passed on the actor within the
    picks' window, and the pair has none: the caller starts it."""


async def pair_ended(conn: AsyncConnection, a: int, b: int) -> bool:
    """Blocked either way, or unmatched: both are final for the POC."""
    cur = await conn.execute(
        f"SELECT EXISTS (SELECT 1 FROM blocks WHERE (blocker_id, blocked_id) IN {_PAIR}) "
        f"OR EXISTS (SELECT 1 FROM matches WHERE (user_a, user_b) IN {_PAIR} "
        "AND status = 'unmatched')",
        {"a": a, "b": b},
    )
    return (await cur.fetchone())[0]


async def _intents(conn: AsyncConnection, a: int, b: int) -> tuple[Intent | None, Intent | None]:
    """(a's intent towards b, b's towards a)."""
    cur = await conn.execute(
        f"SELECT actor_id, intent FROM pair_intents WHERE (actor_id, target_id) IN {_PAIR}",
        {"a": a, "b": b},
    )
    by_actor = dict(await cur.fetchall())
    return by_actor.get(a), by_actor.get(b)


async def _passed_recently(conn: AsyncConnection, actor: int, target: int) -> bool:
    """`actor` passed on `target` within the window in which the picks keep them apart."""
    cur = await conn.execute(
        "SELECT EXISTS (SELECT 1 FROM pair_intents WHERE actor_id = %s AND target_id = %s "
        "AND intent = 'passed' AND updated_at > now() - make_interval(days => %s))",
        (actor, target, PASS_DAYS),
    )
    return (await cur.fetchone())[0]


def _intent_for(
    action: Action, mode: AiMode, their_mode: AiMode, current: Intent | None, no_trailer: bool
) -> Intent:
    """A Like is interest, except from an Ask-me-first user, for whom it sends their agent.
    With an Off user no date can ever run, so there is no agent to send: an Ask-me-first
    Like is interest there too, and a mutual like opens the chat (spec 5.3). So it is once
    the pair's one date is done and will have no trailer (`no_trailer`): no card would ever
    ask for their interest. It never takes back interest already shown."""
    if action == "pass":
        return "passed"
    if action == "interested" or mode != "ask" or their_mode == "off" or current == "interested":
        return "interested"
    return "interested" if no_trailer else "sent_agent"


async def without_trailer(conn: AsyncConnection, user_id: int, others: list[int]) -> set[int]:
    """Those of `others` whose short date with the user is done and will have no trailer."""
    cur = await conn.execute(
        "SELECT CASE WHEN d.user_a = %(user)s THEN d.user_b ELSE d.user_a END FROM dates d "
        "WHERE d.kind = 'short' AND (d.user_a = %(user)s AND d.user_b = ANY(%(others)s) "
        f"OR d.user_b = %(user)s AND d.user_a = ANY(%(others)s)) AND {NO_TRAILER_COMING}",
        {"user": user_id, "others": others},
    )
    return {other for (other,) in await cur.fetchall()}


async def _open_chat(conn: AsyncConnection, a: int, b: int) -> tuple[int, bool]:
    """(the pair's chat, whether it was opened just now). Call with the pair locked."""
    low, high = sorted((a, b))
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "INSERT INTO matches (user_a, user_b, status) VALUES (%s, %s, 'open') "
        "ON CONFLICT DO NOTHING RETURNING id",
        (low, high),
    )
    row = await cur.fetchone()
    if row is None:  # matched already, and `pair_ended` has ruled out an unmatch
        await cur.execute(
            "SELECT c.id FROM matches m JOIN chats c ON c.match_id = m.id "
            "WHERE least(m.user_a, m.user_b) = %s AND greatest(m.user_a, m.user_b) = %s",
            (low, high),
        )
        return (await cur.fetchone())[0], False
    # The icebreaker of their short date's trailer, if they had one.
    await cur.execute(
        f"SELECT t.content->>'icebreaker' FROM dates d JOIN trailers t ON t.date_id = d.id "
        f"WHERE d.kind = 'short' AND d.status = 'done' AND (d.user_a, d.user_b) IN {_PAIR} "
        "ORDER BY d.id DESC LIMIT 1",
        {"a": a, "b": b},
    )
    icebreaker = await cur.fetchone()
    await cur.execute(
        "INSERT INTO chats (match_id, icebreaker, status) VALUES (%s, %s, 'open') RETURNING id",
        (row[0], icebreaker[0] if icebreaker else None),
    )
    (chat_id,) = await cur.fetchone()
    return chat_id, True


async def _nudge_seek(conn: AsyncConnection, actor: int, target: int) -> None:
    """Move whom the actor seeks a step towards who the target is. Needs both vectors."""
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "SELECT a.seek_vec, t.self_vec FROM user_vectors a JOIN user_vectors t "
        "ON t.user_id = %s WHERE a.user_id = %s FOR NO KEY UPDATE OF a",
        (target, actor),
    )
    row = await cur.fetchone()
    if row is None or None in row:
        return
    seek, liked = row
    moved = nudge(seek.to_list(), liked.to_list())
    await cur.execute(
        "UPDATE user_vectors SET seek_vec = %s WHERE user_id = %s", (Vector(moved), actor)
    )


async def _has_short_date(conn: AsyncConnection, a: int, b: int) -> bool:
    """A short date that counts for the pair: the one `dates_one_short_per_pair` allows."""
    cur = await conn.execute(
        f"SELECT EXISTS (SELECT 1 FROM dates WHERE kind = 'short' "
        f"AND (user_a, user_b) IN {_PAIR} AND status IN ('queued', 'running', 'done'))",
        {"a": a, "b": b},
    )
    return (await cur.fetchone())[0]


async def act(
    conn: AsyncConnection,
    actor: int,
    target: int,
    action: Action,
    *,
    settings: Settings | None = None,
    tells: list[Tell] | None = None,
) -> IntentResult:
    """Record what `actor` decided about `target`. Repeating a like changes nothing.

    Whom it tells, it tells last. A caller with more to lock afterwards passes `tells`: the
    pushes are added to it, and the caller makes them at its own end (`push_all`).

    - A pass is private: it marks the actor's open drop item acted, unlinked from its date,
      and tells no one. Each pass, repeated or not, starts the picks' window afresh.
    - When both are interested, the match and chat open once, with the icebreaker of their
      short date's trailer if there is one, and both are told `chat_opened` (AI personas
      have no phone, so they are not). Their premiere starts, unless either has AI dates off.
    - Newly interested, the actor's `seek_vec` steps towards the target, and a real target
      who is not chatting with them yet, and has not passed on them within the picks'
      window, is told `liked_you`.
    - A new like of an AI persona queues the persona's answer, `synthetic.decide`, after a
      delay set by `settings.synthetic_mode`: one answer per like.
    - No short date is offered with someone who passed on the actor within the window.
    - Nothing happens between people who blocked or unmatched each other.
    """
    if actor == target:
        raise ValueError("a user cannot act on themselves")
    if action not in ("like", "interested", "pass"):
        raise ValueError(f"unknown action {action!r}")
    async with conn.transaction():
        await lock_pair(conn, actor, target)
        cur = conn.cursor(row_factory=tuple_row)
        await cur.execute(
            "SELECT id, ai_mode, is_synthetic FROM users WHERE id IN (%s, %s)", (actor, target)
        )
        users = {uid: (mode, synthetic) for uid, mode, synthetic in await cur.fetchall()}
        if len(users) < 2:
            raise LookupError("no such user")
        if await pair_ended(conn, actor, target):
            return IntentResult(None, False)
        (my_mode, _), (their_mode, target_synthetic) = users[actor], users[target]

        mine, theirs = await _intents(conn, actor, target)
        # Only an Ask-me-first Like depends on it.
        no_trailer = my_mode == "ask" and target in await without_trailer(conn, actor, [target])
        intent = _intent_for(action, my_mode, their_mode, mine, no_trailer)
        # A pass is always stamped: a pass made after the window must suppress again.
        if intent != mine or intent == "passed":
            await cur.execute(
                "INSERT INTO pair_intents (actor_id, target_id, intent) VALUES (%s, %s, %s) "
                "ON CONFLICT (actor_id, target_id) "
                "DO UPDATE SET intent = excluded.intent, updated_at = now()",
                (actor, target, intent),
            )
        if intent == "passed":
            # Unlinked, so a trailer written for the date later cannot bring the card back.
            await cur.execute(
                "UPDATE drop_items SET status = 'acted', date_id = NULL "
                "WHERE user_id = %s AND target_id = %s AND status = ANY(%s)",
                (actor, target, OPEN_ITEMS),
            )
            return IntentResult(None, False)

        chat_id = None
        told: list[Tell] = []
        if intent == "interested" and theirs == "interested":
            chat_id, opened = await _open_chat(conn, actor, target)
            if opened:
                told += [
                    (uid, "chat_opened", {"chat_id": chat_id})
                    for uid in (actor, target) if not users[uid][1]
                ]
                await start_premiere(conn, chat_id)  # unless either has AI dates off
        if intent == "interested" and mine != "interested":
            await _nudge_seek(conn, actor, target)
            # Never to someone who passed on the actor within the picks' window.
            if (
                chat_id is None
                and not target_synthetic
                and not await _passed_recently(conn, target, actor)
            ):
                told.append((target, "liked_you", {"user_id": actor}))
        if target_synthetic and mine not in LIKES and theirs is None:
            mode = (settings or Settings()).synthetic_mode
            await enqueue(
                conn,
                "synthetic.decide",
                {"persona": target, "other": actor},
                Priority.SYNTH_DECIDE,
                delay=response_delay(mode, _rng),  # on the database's clock
                dedupe_key=f"synth:{target}:{actor}",
            )
        start = (
            date_allowed(my_mode, their_mode, True, theirs in LIKES)
            and not await _passed_recently(conn, target, actor)
            and not await _has_short_date(conn, actor, target)
        )
        if tells is None:
            await push_all(conn, told)
        else:
            tells += told
        return IntentResult(chat_id, start)


async def _pair_score(conn: AsyncConnection, a: int, b: int) -> float:
    """How well two people suit each other from both sides, as the picks rank them."""
    cur = await conn.execute(
        "SELECT 1 - (x.seek_vec <=> y.self_vec), 1 - (y.seek_vec <=> x.self_vec) "
        "FROM user_vectors x, user_vectors y WHERE x.user_id = %s AND y.user_id = %s",
        (a, b),
    )
    row = await cur.fetchone()
    return harmonic(*(s or 0.0 for s in row)) if row else 0.0  # NULL: no vector yet


async def persona_decides(
    conn: AsyncConnection, persona: int, other: int, settings: Settings, rng: random.Random
) -> bool:
    """The `synthetic.decide` job: an AI persona answers `other`'s like, once. Returns
    whether it is interested.

    A yes is the persona acting `interested`, so `other` learns of it as they would from a
    person: a chat, or `liked_you`. A no leaves no trace. The score and the roll stay here.
    A like taken back meanwhile, or a block, is not answered.
    """
    async with conn.transaction():
        await lock_pair(conn, persona, other)
        cur = await conn.execute("SELECT is_synthetic FROM users WHERE id = %s", (persona,))
        row = await cur.fetchone()
        if row is None or not row[0] or await pair_ended(conn, persona, other):
            return False
        mine, theirs = await _intents(conn, persona, other)
        if mine is not None or theirs not in LIKES:
            return False
        score = await _pair_score(conn, persona, other)
        if not synthetic_interested(score, settings.synthetic_mode, rng):
            return False
        # Its `start_short_date` is not needed: `other`'s own like already offered any
        # short date the pair rule allows.
        await act(conn, persona, other, "interested", settings=settings)
        return True


async def block(conn: AsyncConnection, blocker: int, blocked: int) -> None:
    """Block someone, in effect both ways: their chat closes, any date between them stops,
    their open drop items about each other are withdrawn, and neither can act on the other
    again, Watch together in their chat ends, and "Trailer ready" for their date leaves both
    feeds. The picks leave out blocked pairs.
    Nobody is told."""
    if blocker == blocked:
        raise ValueError("a user cannot block themselves")
    pair = {"a": blocker, "b": blocked}
    async with conn.transaction():
        await lock_pair(conn, blocker, blocked)
        cur = conn.cursor(row_factory=tuple_row)
        await cur.execute(
            "INSERT INTO blocks (blocker_id, blocked_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            (blocker, blocked),
        )
        # Dates before drop items: the order the runner and a mode change lock them in,
        # so a block during a mode switch cannot deadlock.
        await cur.execute(
            f"SELECT id FROM dates WHERE (user_a, user_b) IN {_PAIR} AND status = ANY(%(live)s)",
            {**pair, "live": list(LIVE)},
        )
        for (date_id,) in await cur.fetchall():
            await abort_date(conn, date_id)
        await cur.execute(
            "UPDATE chats SET status = 'closed' WHERE status = 'open' AND match_id IN "
            f"(SELECT id FROM matches WHERE (user_a, user_b) IN {_PAIR}) RETURNING id",
            pair,
        )
        for (chat_id,) in await cur.fetchall():
            # After the chat's row: the order Watch together takes them in.
            await close_sessions(conn, chat_id)
        # Unlinked, so a trailer written for a date later cannot bring a card back. Locked
        # in id order, as every update of several drop items is.
        await cur.execute(
            "UPDATE drop_items SET status = 'withdrawn', date_id = NULL WHERE id IN "
            f"(SELECT id FROM drop_items WHERE (user_id, target_id) IN {_PAIR} "
            "AND status = ANY(%(open)s) ORDER BY id FOR UPDATE)",
            {**pair, "open": OPEN_ITEMS},
        )
        await cur.execute(
            f"SELECT id FROM dates WHERE kind = 'short' AND (user_a, user_b) IN {_PAIR}", pair
        )
        await forget_trailers(conn, [date_id for (date_id,) in await cur.fetchall()])


# What a reporter may report: something of each kind that they were shown.
_IN_THEIR_CHAT = (
    "SELECT 1 FROM messages x JOIN chats c ON c.id = x.chat_id "
    "JOIN matches m ON m.id = c.match_id "
    "WHERE x.id = %(target)s AND %(reporter)s IN (m.user_a, m.user_b)"
)
_IN_THEIR_DATE = (
    "SELECT 1 FROM {} x JOIN dates d ON d.id = x.date_id "
    "WHERE x.id = %(target)s AND %(reporter)s IN (d.user_a, d.user_b)"
)
_REPORTABLE: dict[str, str] = {
    "user": "SELECT 1 FROM users WHERE id = %(target)s AND id <> %(reporter)s",
    "message": _IN_THEIR_CHAT,
    "persona_reply": _IN_THEIR_CHAT + " AND x.is_ai",
    "turn": _IN_THEIR_DATE.format("date_turns"),
    "trailer": _IN_THEIR_DATE.format("trailers"),
    # A premiere's recap, named by the premiere's date id (contract 4).
    "recap": (
        "SELECT 1 FROM recaps x JOIN dates d ON d.id = x.date_id "
        "WHERE x.date_id = %(target)s AND d.kind = 'premiere' "
        "AND %(reporter)s IN (d.user_a, d.user_b)"
    ),
}


async def report(
    conn: AsyncConnection, reporter: int, target_kind: ReportKind, target_id: int, reason: str
) -> int:
    """Store an abuse report and return its id. Raises LookupError when the target does not
    exist or is not something the reporter was shown. The reason is never logged."""
    if target_kind not in _REPORTABLE:
        raise ValueError(f"unknown report target {target_kind!r}")
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(_REPORTABLE[target_kind], {"target": target_id, "reporter": reporter})
    if await cur.fetchone() is None:
        raise LookupError(f"no {target_kind} {target_id} for this reporter")
    await cur.execute(
        "INSERT INTO abuse_reports (reporter_id, target_kind, target_id, reason) "
        "VALUES (%s, %s, %s, %s) RETURNING id",
        (reporter, target_kind, target_id, reason),
    )
    return (await cur.fetchone())[0]
