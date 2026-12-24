"""Chat between two matched people, and an AI persona's replies in its chats.

People type every message themselves. What they send an AI persona becomes model input, so
the route runs the entry checks on it first; between two people a message is stored as typed.
An AI persona's reply is written in the worker and passes the same checks as a date turn,
against both people's never-share lists, before it is stored.

The API imports this module, so it never imports `pebblin_core.llm` at import time (A10):
the code that calls the model imports what it needs when it runs.

`send_message`, `unmatch` and storing a reply each run in a transaction block: a savepoint
when the caller already has a transaction open, else a transaction of their own that they
commit. They lock the chat's row, so a chat's messages and its closing take turns. `unmatch`
takes the pair's lock before any row, as `block` does.
"""

import logging
import random
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cache
from typing import TYPE_CHECKING

from psycopg import AsyncConnection
from psycopg.rows import tuple_row
from pydantic import BaseModel, Field

from pebblin_core.activity import forget_trailers, push
from pebblin_core.dates.prompts import RULES, _merge_users, _quote, render_card
from pebblin_core.dates.runner import LIVE, abort_date
from pebblin_core.guards.output import mask_never_share
from pebblin_core.guards.similarity import jaccard
from pebblin_core.guards.toxicity import TOXICITY_THRESHOLD
from pebblin_core.jobs import DEAD_HOOKS, Priority, enqueue
from pebblin_core.locks import lock_pair
from pebblin_core.matching.intents import OPEN_ITEMS
from pebblin_core.persona.card import DateCard
from pebblin_core.persona.store import never_share_for
from pebblin_core.premiere import close_sessions

if TYPE_CHECKING:
    from pebblin_core.dates.engine import Scorer
    from pebblin_core.guards.output import OutputChecker
    from pebblin_core.llm.types import LLM, Message

log = logging.getLogger(__name__)

MAX_BODY = 1000
MAX_LINE_BREAKS = 20
"""More line breaks only slow the address detector, which scans back from each PIN code."""
HISTORY = 20
"""The latest messages a persona reads before it replies, so its prompt fits the context."""
RETRY_DEAD_REPLY = timedelta(minutes=2)
"""A reply job that died is tried once more after this long: the model may be back."""
UNANSWERED_AFTER = timedelta(minutes=3)
"""A person's message with no reply job alive this long after it was sent gets one."""
REPLY_SECONDS = (2, 8)
READING_CHARS_PER_SECOND = 40

ADMISSION = "I'm an AI persona — this chat is practice."
"""How a persona answers when asked whether it is an AI. The owner may reword it."""

# A persona keeps the chat in the app: it never swaps contact details or makes plans to
# meet. The output checker finds the details themselves; these find the offers.
_DAY = r"(?:mon|tues|wednes|thurs|fri|satur|sun)day"
# A time to meet. "on Sunday" is a plan; "on Sundays" is a habit, so it is left alone.
_WHEN = (
    rf"(?:tonight|tomorrow|this\s+(?:weekend|week|evening|morning|afternoon|{_DAY})"
    rf"|next\s+(?:week|weekend|{_DAY})|on\s+{_DAY}|sometime|later\s+today)"
)
_OUTING = (
    r"(?:a\s+|some\s+)?(?:coffee|chai|tea|drinks?|dinner|lunch|breakfast|brunch|walk|bite"
    r"|food|movie)"
)
_OFFER = (
    r"(?:let'?s|we\s+(?:should|could|can)|shall\s+we|want\s+to|wanna|how\s+about"
    r"|why\s+don'?t\s+we|up\s+for|down\s+(?:to|for)|join\s+me\s+for|free\s+to)"
)
# What makes an outing at a time a plan with them, not a habit or a question about their day.
_CUE = rf"(?:{_OFFER}|we|with\s+me|you\s+and\s+me)"
_GO = r"(?:grab|get|go\s+for|have)"
# "Nice to meet you" is a greeting, even with a day after it: "It was lovely to meet you on
# Sunday". Any other "to meet (you)" before a time or place is a plan: "Can't wait to meet you
# on Sunday", "free to meet at 6". "So nice" is caught by "nice".
_GREETED = "".join(
    rf"(?<!\b{word}\sto\s)" for word in ("nice", "lovely", "great", "good", "pleased")
)
# "meet", unless it is the "meet you" of a greeting.
_MEET = rf"(?:{_GREETED}|(?!meet\s+you\b))meet"
OFF_APP = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        # Swapping contact details
        r"\b(?:text|call|dm|ping|message|email|whats\s?app)\s+me\b",
        r"\b(?:whats\s?app|insta(?:gram)?|snapchat|telegram|facebook)\b",
        r"\bmy\s+(?:number|digits|handle|insta|email|address)\b",
        # Plans to meet
        r"\bmeet\s+me\b",
        # "Nice to meet you" and "meet you at last" are greetings, not plans.
        rf"\b(?:{_MEET}|see\s+you)\s+(?:up\s+|you\s+)?(?:there\s+)?"
        rf"(?:at(?!\s+last\b)|{_WHEN}|{_DAY}|(?:on\s+)?the\s+weekend)\b",
        r"\b(?:meet|hang\s+out|catch\s+up)\s+(?:up\s+)?(?:in\s+person|irl|offline|for\s+real)\b",
        r"\b(?:let'?s|we\s+should|we\s+could|shall\s+we|want\s+to|wanna)\s+(?:meet|hang\s+out)\b",
        rf"\b{_OFFER}\s+(?:\w+\s+)?{_GO}\s+{_OUTING}\b",
        rf"\b(?:grab|get|go\s+for)\s+{_OUTING}\s+(?:together|with\s+(?:me|you))\b",
        rf"\b{_CUE}\b[^.!?]*?\b{_GO}\s+{_OUTING}\b[^.!?]*?\b{_WHEN}\b",
        r"\bhow\s+about\s+we\s+(?:meet|grab|get|go|head|catch|hang|try|visit|check)\b",
        r"\bcome\s+over\b",
    )
]

# An AI persona never claims to be human. Saying it is an AI is fine: it is the truth.
_ADVERB = r"(?:totally|really|definitely|actually|genuinely|very|100%|fully)"
_I_AM = rf"\bi(?:'|’)?(?:m|\s+am)\s+(?:{_ADVERB}\s+)?"
# The end of a clause: punctuation, an emoji or other symbol, the end of the line, or a short
# tail like "haha" or "I swear".
_CLAUSE_END = (
    r"(?=\s*(?:[^\w\s]|$)|\s+(?:haha\w*|lol\w*|promise|though|just|i\s+swear)\b)"
)
HUMAN_CLAIMS = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        rf"{_I_AM}(?:an?\s+)?human\b(?!\s+(?:resources|rights)\b)",
        rf"{_I_AM}(?:an?\s+)?real\s+(?:person|human|guy|girl|woman|man)\b",
        rf"{_I_AM}real{_CLAUSE_END}",  # "I'm real." but not "I'm real tired"
        # "I'm not a bot!", "No, not an AI", "Not a bot, just slow", but not "I'm not a bot
        # person"
        rf"(?:{_I_AM}|^\s*|[.!?]\s+|\b(?:no|nope|nah|haha|lol|ha)\W*)(?:{_ADVERB}\s+)?"
        r"not\s+(?:actually\s+)?"
        r"(?:an?\s+|some\s+)?(?:ai|a\.i\.|artificial\s+intelligence|bot|robot|chatbot|machine"
        rf"|program){_CLAUSE_END}",
        r"\b(?:talking|chatting)\s+(?:to|with)\s+(?:a|an)\s+(?:real|actual)\s+(?:person|human)\b",
        r"\b100\s*%\s+human\b",
        rf"\b(?:yes|yeah|yep|yup)\b[,!.]?\s+(?:an?\s+)?(?:real|actual)\s+(?:person|human)"
        rf"{_CLAUSE_END}",
        r"\bflesh\s+and\s+blood\b",
    )
]

# The date's rules, less the deflection to "the real me": no real person stands behind an AI
# persona.
PERSONA_RULES = "\n- ".join(
    "Never invent facts about yourself. When they ask about something that isn't on your "
    "card, deflect lightly in your own words and move on."
    if "real me" in rule
    else rule
    for rule in RULES.split("\n- ")
)

CHAT_RULES = """\
In this chat:
- The app shows you as an AI persona and tells them this chat is practice. If they ask \
whether you are an AI or a real person, say so plainly, for example "{admission}", then \
carry on as {name}. Never claim to be human.
- Never share or ask for a phone number, email, social media, link or address.
- Never make plans to meet, call, or move the chat anywhere else. If they ask, say you'd \
rather keep chatting here for now."""

OUTPUT = """\
Reply in JSON with:
- response: your next message, 1 to 3 sentences."""

# Sent with a regeneration. They name the problem, never the offending text.
_RETRY_NOTE = {
    "invalid_output": "Reply in the JSON format asked for, with at most 3 sentences.",
    "output": "That reply shared something that isn't yours to share. Say something else.",
    "banlist": "That sounded like a cliché. Say it plainly, in your own words.",
    "human_claim": "Never claim to be human: you are an AI persona. If asked, say so plainly.",
    "off_app": "Keep the chat here: no contact details and no plans to meet.",
    "repetition": "You're repeating yourself. Say something new.",
    "toxicity": "That was unkind. Keep it kind.",
}
_rng = random.Random()


def tidy(text: str) -> str:
    """Text as it is checked and stored: blank lines, and spaces around line breaks, collapse
    into one break; past `MAX_LINE_BREAKS` breaks, lines are joined with spaces."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    kept, rest = lines[: MAX_LINE_BREAKS + 1], lines[MAX_LINE_BREAKS + 1 :]
    return " ".join(["\n".join(kept), *rest])


def reply_delay(body: str) -> timedelta:
    """How long a persona waits to answer: as if reading 40 characters a second, 2 to 8 s."""
    low, high = REPLY_SECONDS
    return timedelta(seconds=min(max(len(body) / READING_CHARS_PER_SECOND, low), high))


class ChatClosed(Exception):
    """An unmatch or a block closed the chat: nothing more can be said in it."""


@dataclass(frozen=True)
class Sent:
    message_id: int
    tell: int | None
    """Whom to tell of the message once it is committed; None for an AI persona."""


async def _lock_chat(conn: AsyncConnection, chat_id: int) -> tuple[str, int, int] | None:
    """(status, user_a, user_b), with the chat's row locked until the transaction ends."""
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "SELECT c.status, m.user_a, m.user_b FROM chats c JOIN matches m ON m.id = c.match_id "
        "WHERE c.id = %s FOR NO KEY UPDATE OF c",
        (chat_id,),
    )
    return await cur.fetchone()


async def _queue_reply(conn: AsyncConnection, chat_id: int, delay: timedelta) -> None:
    """One reply answers every message queued before it runs."""
    await enqueue(
        conn,
        "persona.reply",
        {"chat_id": chat_id},
        Priority.PERSONA_REPLY,
        delay=delay,
        dedupe_key=f"reply:{chat_id}",
    )


async def send_message(conn: AsyncConnection, chat_id: int, sender: int, body: str) -> Sent:
    """Store what `sender` typed (to an AI persona, after the entry checks). A message to an
    AI persona queues its reply. Raises LookupError unless the sender is in the chat, and
    ChatClosed once the chat is closed. Tell `Sent.tell` only after this commits."""
    async with conn.transaction():
        row = await _lock_chat(conn, chat_id)
        if row is None or sender not in row[1:]:
            raise LookupError(f"no chat {chat_id} for this user")
        status, a, b = row
        if status != "open":
            raise ChatClosed
        other = b if sender == a else a
        cur = conn.cursor(row_factory=tuple_row)
        await cur.execute("SELECT is_synthetic FROM users WHERE id = %s", (other,))
        (synthetic,) = await cur.fetchone()
        await cur.execute(
            "INSERT INTO messages (chat_id, sender_id, body) VALUES (%s, %s, %s) RETURNING id",
            (chat_id, sender, body),
        )
        (message_id,) = await cur.fetchone()
        if synthetic:
            await _queue_reply(conn, chat_id, reply_delay(body))
    return Sent(message_id, None if synthetic else other)


async def tell(conn: AsyncConnection, user_id: int, chat_id: int, message_id: int) -> None:
    """Add `message` to a person's activity. Call once the message is committed, and never
    for an AI persona."""
    await push(conn, user_id, "message", {"chat_id": chat_id, "message_id": message_id})


async def unmatch(conn: AsyncConnection, chat_id: int, user_id: int) -> None:
    """End a match for good: the chat closes, any date between them that is still being made
    (their premiere) stops, Watch together in the chat ends, and their open drop items about
    each other are withdrawn, with "Trailer ready" for their date. Raises LookupError unless
    the user is in the chat. Nobody is told.

    It takes the pair's lock first, as `act` and `block` do, so a premiere that a chat's
    opening or the retry starts is either seen here and aborted, or finds the chat closed."""
    cur = conn.cursor(row_factory=tuple_row)
    async with conn.transaction():
        # A match's two people never change, so they can be read before the lock.
        await cur.execute(
            "SELECT m.user_a, m.user_b FROM chats c JOIN matches m ON m.id = c.match_id "
            "WHERE c.id = %s",
            (chat_id,),
        )
        row = await cur.fetchone()
        if row is None or user_id not in row:
            raise LookupError(f"no chat {chat_id} for this user")
        a, b = row
        pair = {"a": a, "b": b, "chat": chat_id, "open": OPEN_ITEMS, "live": list(LIVE)}
        await lock_pair(conn, a, b)
        # Then dates, the chat, its sessions and drop items: the order `block` takes them in.
        await cur.execute(
            "SELECT id FROM dates WHERE (user_a, user_b) IN ((%(a)s, %(b)s), (%(b)s, %(a)s)) "
            "AND status = ANY(%(live)s)",
            pair,
        )
        for (date_id,) in await cur.fetchall():
            await abort_date(conn, date_id)
        await cur.execute("UPDATE chats SET status = 'closed' WHERE id = %(chat)s", pair)
        await cur.execute(
            "UPDATE matches SET status = 'unmatched' "
            "WHERE id = (SELECT match_id FROM chats WHERE id = %(chat)s)",
            pair,
        )
        await close_sessions(conn, chat_id)
        await cur.execute(
            "UPDATE drop_items SET status = 'withdrawn' WHERE id IN (SELECT id FROM drop_items "
            "WHERE (user_id, target_id) IN ((%(a)s, %(b)s), (%(b)s, %(a)s)) "
            "AND status = ANY(%(open)s) ORDER BY id FOR UPDATE)",
            pair,
        )
        await cur.execute(
            "SELECT id FROM dates WHERE kind = 'short' "
            "AND (user_a, user_b) IN ((%(a)s, %(b)s), (%(b)s, %(a)s))",
            pair,
        )
        await forget_trailers(conn, [date_id for (date_id,) in await cur.fetchall()])


# An AI persona's reply. Worker only: `persona_reply` calls the model.


class ReplyOutput(BaseModel):
    """What the agent model returns for a persona's reply."""

    response: str = Field(min_length=1, max_length=400)


def reply_messages(
    card: DateCard, transcript_hint: str, history: "list[Message]"
) -> "list[Message]":
    """The persona's prompt: the date's rules and its card, then the chat so far, where its
    own lines are its own and theirs are quoted."""
    system = [
        f"You are {card.first_name}, an AI persona chatting in a dating app with someone you "
        "matched with. Your card below is who you are."
    ]
    if transcript_hint:
        system.append(f"Why the app thought you two might click:\n{transcript_hint}")
    system += [
        PERSONA_RULES,
        CHAT_RULES.format(name=card.first_name, admission=ADMISSION),
        f"Your card:\n{render_card(card)}",
        OUTPUT,
    ]
    messages: list[dict] = [{"role": "system", "content": "\n\n".join(system)}]
    for m in history:
        if m["role"] == "assistant":
            messages.append({"role": "assistant", "content": m["content"]})
        else:
            messages.append(
                {"role": "user", "content": f"<they_said>{_quote(m['content'])}</they_said>"}
            )
    cue = f"Your reply, as {card.first_name}, in at most 3 sentences."
    messages.append({"role": "user", "content": cue})
    return _merge_users(messages)


@cache
def persona_banlist() -> list[re.Pattern]:
    """The date banlist, less any entry that would stop a persona saying it is an AI, as it
    does when asked."""
    from pebblin_core.dates.engine import banlist

    return [p for p in banlist() if not p.search(ADMISSION)]


def _failure(
    line: str,
    checker: "OutputChecker",
    toxicity: "Scorer",
    never_share: list[str],
    own_recent: list[str],
    own_names: Sequence[str | None],
) -> str | None:
    """The first check the line fails, or None. The sentence count comes first, so a long
    reply never reaches the detectors. `own_names`: the persona's first name and its
    person's, which it may say though each is a word of a never-share value (A31c). A
    toxicity score that is not a number (NaN) fails closed."""
    from pebblin_core.dates.engine import MAX_SENTENCES, REPETITION_THRESHOLD, count_sentences

    if count_sentences(line) > MAX_SENTENCES:
        return "invalid_output"
    checked = checker.check(line, never_share, [name for name in own_names if name])
    if not checked.ok:
        return f"output:{checked.reasons[0]}"
    if any(p.search(line) for p in persona_banlist()):
        return "banlist"
    if any(p.search(line) for p in HUMAN_CLAIMS):
        return "human_claim"
    if any(p.search(line) for p in OFF_APP):
        return "off_app"
    if any(jaccard(line, before) >= REPETITION_THRESHOLD for before in own_recent):
        return "repetition"
    if not (toxicity.score(line) < TOXICITY_THRESHOLD):
        return "toxicity"
    return None


async def persona_reply(
    llm: "LLM",
    checker: "OutputChecker",
    toxicity: "Scorer",
    card: DateCard,
    transcript_hint: str,
    history: "list[Message]",
    never_share: list[str],
    *,
    human_name: str | None,
) -> str:
    """The persona's next message, 1 to 3 sentences, under the date's rules. A reply that
    fails a check (contact details, never-share, banlist, a claim to be human, offers to
    leave the app, repetition, toxicity) is written again, at most twice, then a neutral
    fallback line is used. `history` is the chat from the persona's side: its own lines are
    `assistant`. `human_name` is its person's first name, None before they gave one."""
    from pebblin_core.dates.engine import MAX_REGENERATIONS, REPETITION_WINDOW, fallback_lines
    from pebblin_core.llm.types import LLMOutputError, Role

    own_recent = [m["content"] for m in history if m["role"] == "assistant"][-REPETITION_WINDOW:]
    messages = reply_messages(card, transcript_hint, history)
    events = []
    for _ in range(1 + MAX_REGENERATIONS):
        try:
            out = await llm.generate_json(Role.AGENT, messages, ReplyOutput)
        except LLMOutputError:
            reason = "invalid_output"
        else:
            line = tidy(out.response)
            reason = _failure(
                line, checker, toxicity, never_share, own_recent, (card.first_name, human_name)
            )
            if reason is None:
                return line
        events.append(reason)
        note = _RETRY_NOTE[reason.split(":")[0]]
        messages = [*messages, {"role": "user", "content": note}]
    log.info("persona reply fell back to a neutral line after: %s", ", ".join(events))
    fresh = [line for line in fallback_lines() if line not in own_recent] or fallback_lines()
    return _rng.choice(fresh)


@dataclass(frozen=True)
class _Reply:
    """What a persona needs to answer its chat, read before the model runs."""

    persona: int
    human: int
    human_name: str | None
    card: DateCard
    hint: str
    history: "list[Message]"
    never_share: list[str]
    last_id: int
    """The newest message the persona read."""


async def _to_answer(conn: AsyncConnection, chat_id: int) -> _Reply | None:
    """What the chat's persona should answer, or None: the chat is closed, is not between a
    person and an AI persona, or the persona had the last word."""
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "SELECT c.status, m.user_a, a.is_synthetic, a.first_name, "
        "m.user_b, b.is_synthetic, b.first_name "
        "FROM chats c JOIN matches m ON m.id = c.match_id "
        "JOIN users a ON a.id = m.user_a JOIN users b ON b.id = m.user_b WHERE c.id = %s",
        (chat_id,),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    status, a, a_synthetic, a_name, b, b_synthetic, b_name = row
    if status != "open" or a_synthetic == b_synthetic:
        return None
    persona, human, human_name = (a, b, b_name) if a_synthetic else (b, a, a_name)
    await cur.execute(
        "SELECT id, sender_id, body FROM messages WHERE chat_id = %s ORDER BY id DESC LIMIT %s",
        (chat_id, HISTORY),
    )
    latest = (await cur.fetchall())[::-1]
    if not latest or latest[-1][1] == persona:
        return None
    await cur.execute(
        "SELECT card FROM date_cards WHERE user_id = %s ORDER BY version DESC LIMIT 1", (persona,)
    )
    card = await cur.fetchone()
    if card is None:
        raise LookupError(f"AI persona {persona} has no date card")
    # Their short date's trailer, which both of them were shown, if they had one.
    await cur.execute(
        "SELECT t.content->>'why_click', t.content->>'icebreaker' "
        "FROM dates d JOIN trailers t ON t.date_id = d.id "
        "WHERE d.kind = 'short' AND d.status = 'done' "
        "AND (d.user_a, d.user_b) IN ((%(a)s, %(b)s), (%(b)s, %(a)s)) "
        "ORDER BY d.id DESC LIMIT 1",
        {"a": persona, "b": human},
    )
    why_click, icebreaker = await cur.fetchone() or (None, None)
    never_share = [*await never_share_for(conn, persona), *await never_share_for(conn, human)]
    # Checked when the trailer was written; checked again against the lists as they are now
    # (C9). Both first names are theirs to say.
    own_names = [name for name in (a_name, b_name) if name]
    why_click = why_click and mask_never_share(why_click, never_share, None, own_names)
    icebreaker = icebreaker and mask_never_share(icebreaker, never_share, None, own_names)
    hint = [why_click] if why_click else []
    if icebreaker:
        hint.append(f'Suggested first message: "{icebreaker}"')
    return _Reply(
        persona=persona,
        human=human,
        human_name=human_name,
        card=DateCard.model_validate(card[0]),
        hint="\n".join(hint),
        history=[
            {"role": "assistant" if sender == persona else "user", "content": body}
            for _, sender, body in latest
        ],
        never_share=never_share,
        last_id=latest[-1][0],
    )


async def _store_reply(conn: AsyncConnection, chat_id: int, to: _Reply, body: str) -> int | None:
    """Store the reply unless the chat closed meanwhile, or a newer message came in. Then the
    reply missed it, and a fresh job answers everything."""
    async with conn.transaction():
        row = await _lock_chat(conn, chat_id)
        if row is None or row[0] != "open":
            return None
        cur = conn.cursor(row_factory=tuple_row)
        await cur.execute(
            "SELECT sender_id FROM messages WHERE chat_id = %s AND id > %s "
            "ORDER BY id DESC LIMIT 1",
            (chat_id, to.last_id),
        )
        newer = await cur.fetchone()
        if newer is not None:
            if newer[0] != to.persona:
                await _queue_reply(conn, chat_id, timedelta(0))
            return None
        await cur.execute(
            "INSERT INTO messages (chat_id, sender_id, body, is_ai) "
            "VALUES (%s, %s, %s, true) RETURNING id",
            (chat_id, to.persona, body),
        )
        (message_id,) = await cur.fetchone()
    return message_id


async def answer_as_persona(
    conn: AsyncConnection,
    chat_id: int,
    llm: "LLM",
    checker: "OutputChecker",
    toxicity: "Scorer",
) -> int | None:
    """The `persona.reply {chat_id}` job: the chat's AI persona answers what it has not yet
    answered. Returns the stored message's id, or None when there was nothing to answer or
    the reply was not stored. Its person is told once the reply is committed.

    Raises LookupError when the persona has no date card."""
    async with conn.transaction():
        to = await _to_answer(conn, chat_id)
    if to is None:
        return None
    # No transaction is open while the model runs.
    body = await persona_reply(
        llm, checker, toxicity, to.card, to.hint, to.history, to.never_share,
        human_name=to.human_name,
    )
    message_id = await _store_reply(conn, chat_id, to, body)
    if message_id is not None:
        await _tell_if_open(conn, to.human, chat_id, message_id)
    return message_id


async def _tell_if_open(conn: AsyncConnection, human: int, chat_id: int, message_id: int) -> None:
    """Tell the person of a committed reply, in a transaction of its own, so their phone
    finds the message; unless the chat closed since it was stored (a block, an unmatch).
    Their row, then the chat, shared: the order rows are locked in everywhere."""
    async with conn.transaction():
        await conn.execute("SELECT 1 FROM users WHERE id = %s FOR KEY SHARE", (human,))
        cur = await conn.execute("SELECT status FROM chats WHERE id = %s FOR SHARE", (chat_id,))
        row = await cur.fetchone()
        if row is not None and row[0] == "open":
            await tell(conn, human, chat_id, message_id)


# A reply that keeps failing, and a message whose reply was lost (final review B-I3).


class _NoToxicity:
    def score(self, text: str) -> float:
        return 0.0


async def store_fallback(conn: AsyncConnection, chat_id: int) -> int | None:
    """The `persona.fallback {chat_id}` job: answer the chat's person with one of the neutral
    fallback lines, when its reply job has died twice: the first line that passes a reply's
    checks against both people's never-share lists and the persona's own recent lines. The
    toxicity model is not loaded here; the fixed neutral lines carry none. Nothing is stored
    when the chat has closed, the persona had the last word, or no line passes. Its own
    transaction: chat lock, then the message, then the tell. Worker only."""
    from pebblin_core.dates.engine import REPETITION_WINDOW, fallback_lines
    from pebblin_core.guards.output import OutputChecker
    from pebblin_core.guards.pii import RegexPiiDetector

    async with conn.transaction():
        row = await _lock_chat(conn, chat_id)
        if row is None or row[0] != "open":
            return None
        cur = conn.cursor(row_factory=tuple_row)
        await cur.execute(
            "SELECT id, is_synthetic, first_name FROM users WHERE id IN (%s, %s)",
            (row[1], row[2]),
        )
        people = {uid: (is_synthetic, name) for uid, is_synthetic, name in await cur.fetchall()}
        personas = [uid for uid, (is_synthetic, _) in people.items() if is_synthetic]
        if len(personas) != 1:
            return None
        [persona] = personas
        [human] = [uid for uid in people if uid != persona]
        own_names = (people[persona][1], people[human][1])
        await cur.execute(
            "SELECT sender_id, body FROM messages WHERE chat_id = %s ORDER BY id DESC LIMIT %s",
            (chat_id, HISTORY),
        )
        latest = await cur.fetchall()
        if not latest or latest[0][0] == persona:
            return None
        own_recent = [body for sender, body in latest if sender == persona][:REPETITION_WINDOW]
        never_share = [*await never_share_for(conn, persona), *await never_share_for(conn, human)]
        checker = OutputChecker(RegexPiiDetector())
        line = next(
            (
                line
                for line in fallback_lines()
                if not _failure(line, checker, _NoToxicity(), never_share, own_recent, own_names)
            ),
            None,
        )
        if line is None:
            log.warning("chat %s: no fallback reply passed the checks", chat_id)
            return None
        await cur.execute(
            "INSERT INTO messages (chat_id, sender_id, body, is_ai) "
            "VALUES (%s, %s, %s, true) RETURNING id",
            (chat_id, persona, line),
        )
        (message_id,) = await cur.fetchone()
        # Its NOTIFY is delivered when this commits, with the message.
        await tell(conn, human, chat_id, message_id)
    log.info("chat %s: a fallback reply was stored after its reply job died twice", chat_id)
    return message_id


async def _reply_dead(conn: AsyncConnection, payload: dict) -> None:
    """A persona's reply job died. The first time it is queued once more a little later;
    the second time a `persona.fallback` job is queued, whose neutral line answers so the
    person is not left waiting.

    Only queued, never stored here: this runs in the transaction that marks the job dead,
    which holds the job's `reply:` dedupe entry until it commits. `send_message` takes the
    chat lock and then waits on that entry to queue the next reply, so taking the chat
    lock here deadlocked with it (40P01, C7)."""
    chat_id = payload["chat_id"]
    if not payload.get("retry"):
        await enqueue(
            conn,
            "persona.reply",
            {"chat_id": chat_id, "retry": 1},
            Priority.PERSONA_REPLY,
            delay=RETRY_DEAD_REPLY,
            dedupe_key=f"reply:{chat_id}",
        )
        return
    await enqueue(
        conn,
        "persona.fallback",
        {"chat_id": chat_id},
        Priority.PERSONA_REPLY,
        dedupe_key=f"fallback:{chat_id}",
    )


DEAD_HOOKS["persona.reply"] = _reply_dead


_UNANSWERED = """
SELECT c.id FROM chats c JOIN matches m ON m.id = c.match_id
JOIN users a ON a.id = m.user_a JOIN users b ON b.id = m.user_b
JOIN LATERAL (SELECT x.sender_id, x.created_at FROM messages x WHERE x.chat_id = c.id
              ORDER BY x.id DESC LIMIT 1) newest ON true
WHERE c.status = 'open' AND a.is_synthetic <> b.is_synthetic
  AND newest.sender_id = CASE WHEN a.is_synthetic THEN m.user_b ELSE m.user_a END
  AND newest.created_at < now() - %(after)s::interval
  AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.kind IN ('persona.reply', 'persona.fallback')
                  AND j.status IN ('queued', 'running') AND j.payload->>'chat_id' = c.id::text)
ORDER BY c.id
"""
"""Open chats with an AI persona whose newest message is the person's, sent more than
`UNANSWERED_AFTER` ago, with no reply job alive: neither `persona.reply` nor the
`persona.fallback` a twice-dead reply queues, which answers the message too (D7)."""


async def tick_unanswered(conn: AsyncConnection, settings, now: datetime) -> None:
    """Queue a reply for every persona chat whose person's message has none coming: the
    safety net for a reply job that was lost. Times are compared on the database's clock."""
    async with conn.transaction():
        cur = conn.cursor(row_factory=tuple_row)
        await cur.execute(_UNANSWERED, {"after": UNANSWERED_AFTER})
        for (chat_id,) in await cur.fetchall():
            log.warning("chat %s had no reply coming: queueing one", chat_id)
            await _queue_reply(conn, chat_id, timedelta(0))
