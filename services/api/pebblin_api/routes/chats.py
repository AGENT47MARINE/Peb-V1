"""Chats: open once both people are interested, for the two of them only.

In a chat with an AI persona, the worker writes the persona's replies; the app badges it
"AI persona" and says the chat is practice. What a person sends a persona becomes model
input, so it passes the entry checks before it is stored. Between two people, a message is
stored as typed: spec §1 leaves their chat to report, block and unmatch.
"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from pydantic import BaseModel, StringConstraints

from pebblin_api.deps import BriefUser, Conn, CurrentUser, connection
from pebblin_api.entry_guards import EntryGuards, get_guards
from pebblin_api.routes.me import _REJECTIONS, EntryRejected
from pebblin_core.chat import MAX_BODY, ChatClosed, send_message, tell, tidy, unmatch
from pebblin_core.dates.scenarios import load_scenarios
from pebblin_core.guards.entry import refusal, removal_notice
from pebblin_core.guards.output import mask_never_share
from pebblin_core.persona.store import never_share_and_names
from pebblin_core.photos.store import photo_url
from pebblin_core.premiere import CardStatus, card_status

router = APIRouter(prefix="/chats")

Guards = Annotated[EntryGuards, Depends(get_guards)]


class Other(BaseModel):
    """The other person in the chat."""

    id: int
    first_name: str | None
    is_synthetic: bool
    """The app shows the "AI persona" badge."""
    avatar_seed: str | None
    """Set when there is no `photo_url`."""
    photo_url: str | None


class MessageView(BaseModel):
    id: int
    sender: Literal["me", "them"]
    body: str
    is_ai: bool
    """Written by an AI persona: the app offers "Report this AI message"."""


class Premiere(BaseModel):
    date_id: int
    """For `/premieres/{date_id}`."""
    status: CardStatus
    """The card's state: generating until the editor has read it, then ready, or
    unavailable once it failed or was aborted."""
    title: str


class ChatSummary(BaseModel):
    chat_id: int
    other: Other
    last_message: MessageView | None
    premiere: Premiere | None


class ChatView(BaseModel):
    icebreaker: str | None
    status: Literal["open", "closed"]
    other: Other
    is_practice: bool
    """The other side is an AI persona."""
    trailer_id: int | None
    """The trailer the icebreaker came from, for "Report" beside it (contract 5)."""


class NewMessage(BaseModel):
    # Any Unicode, except the NUL that Postgres cannot store.
    body: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=MAX_BODY, pattern=r"^[^\x00]*$"
        ),
    ]


class SentMessage(MessageView):
    removed_notice: list[str]
    """What the entry checks cut out of a message to an AI persona, one line per kind."""


# The caller's chats, each with the other person and their first profile photo.
_CHATS = """
SELECT c.id AS chat_id, c.status, c.icebreaker, m.created_at AS matched_at,
       o.id AS other_id, o.first_name, o.is_synthetic, o.avatar_seed,
       (SELECT p.path FROM profile_photos p WHERE p.user_id = o.id
        ORDER BY p.position, p.id LIMIT 1) AS photo_path
FROM chats c JOIN matches m ON m.id = c.match_id
JOIN users o ON o.id = CASE WHEN m.user_a = %(me)s THEN m.user_b ELSE m.user_a END
WHERE %(me)s IN (m.user_a, m.user_b)
"""


def _other(row: dict) -> Other:
    # A closed chat's other person may have blocked the caller: no photo then.
    photo = row["photo_path"] if row["status"] == "open" and not row["is_synthetic"] else None
    return Other(
        id=row["other_id"],
        first_name=row["first_name"],
        is_synthetic=row["is_synthetic"],
        avatar_seed=None if photo else row["avatar_seed"],
        photo_url=photo_url(photo) if photo else None,
    )


def _message(row: dict, me: int) -> MessageView:
    return MessageView(
        id=row["id"],
        sender="me" if row["sender_id"] == me else "them",
        body=row["body"],
        is_ai=row["is_ai"],
    )


async def _chat(conn: AsyncConnection, chat_id: int, user_id: int) -> dict:
    """The chat, if the caller is in it; else 404."""
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(f"{_CHATS} AND c.id = %(chat)s", {"me": user_id, "chat": chat_id})
    row = await cur.fetchone()
    if row is None:
        raise HTTPException(404, "Chat not found")
    return row


@router.get("")
async def chats(user: CurrentUser, conn: Conn) -> list[ChatSummary]:
    """Open chats, the most recently active first."""
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        f"""
        SELECT x.*, lm.id, lm.sender_id, lm.body, lm.is_ai, pr.status AS premiere_status,
               pr.scenario_id, pr.id AS premiere_id, pr.reviewed AS premiere_reviewed
        FROM ({_CHATS} AND c.status = 'open') x
        LEFT JOIN LATERAL (
            SELECT id, sender_id, body, is_ai, created_at FROM messages
            WHERE chat_id = x.chat_id ORDER BY id DESC LIMIT 1
        ) lm ON true
        LEFT JOIN LATERAL (
            SELECT d.id, d.status, d.scenario_id,
                   EXISTS (SELECT 1 FROM premiere_reviews r WHERE r.date_id = d.id) AS reviewed
            FROM dates d
            WHERE d.kind = 'premiere' AND d.chat_id = x.chat_id ORDER BY d.id DESC LIMIT 1
        ) pr ON true
        ORDER BY coalesce(lm.created_at, x.matched_at) DESC, x.chat_id DESC
        """,
        {"me": user.id},
    )
    scenarios = load_scenarios()
    return [
        ChatSummary(
            chat_id=row["chat_id"],
            other=_other(row),
            last_message=_message(row, user.id) if row["id"] is not None else None,
            premiere=Premiere(
                date_id=row["premiere_id"],
                status=card_status(row["premiere_status"], row["premiere_reviewed"]),
                title=scenarios[row["scenario_id"]].title,
            )
            if row["premiere_status"]
            else None,
        )
        for row in await cur.fetchall()
    ]


# The trailer whose icebreaker the chat suggests: the pair's latest short date's with it.
_ICEBREAKER_TRAILER = """
SELECT t.id FROM chats c JOIN matches m ON m.id = c.match_id
JOIN dates d ON d.kind = 'short'
     AND (d.user_a, d.user_b) IN ((m.user_a, m.user_b), (m.user_b, m.user_a))
JOIN trailers t ON t.date_id = d.id AND t.content->>'icebreaker' = c.icebreaker
WHERE c.id = %s ORDER BY d.id DESC LIMIT 1
"""


@router.get("/{chat_id}")
async def chat(chat_id: int, user: CurrentUser, conn: Conn) -> ChatView:
    """The chat. Its icebreaker, copied when the chat opened, is checked again against both
    people's never-share lists as they are now (C9): withheld, it is null, and so is the
    trailer to report beside it."""
    row = await _chat(conn, chat_id, user.id)
    never_share, own_names = await never_share_and_names(conn, [user.id, row["other_id"]])
    icebreaker = row["icebreaker"] and mask_never_share(
        row["icebreaker"], never_share, None, own_names
    )
    trailer = None
    if icebreaker:
        cur = await conn.execute(_ICEBREAKER_TRAILER, (chat_id,))
        trailer = await cur.fetchone()
    return ChatView(
        icebreaker=icebreaker or None,
        status=row["status"],
        other=_other(row),
        is_practice=row["is_synthetic"],
        trailer_id=trailer[0] if trailer else None,
    )


@router.get("/{chat_id}/messages")
async def messages(
    chat_id: int, user: CurrentUser, conn: Conn, after_id: int = 0
) -> list[MessageView]:
    await _chat(conn, chat_id, user.id)
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        "SELECT id, sender_id, body, is_ai FROM messages WHERE chat_id = %s AND id > %s "
        "ORDER BY id",
        (chat_id, after_id),
    )
    return [_message(row, user.id) for row in await cur.fetchall()]


@router.post("/{chat_id}/messages", status_code=201)
async def post_message(
    chat_id: int, body: NewMessage, user: BriefUser, guards: Guards, request: Request
) -> SentMessage:
    """409 once the chat is closed. To an AI persona, 422 `{field, message}` when the entry
    checks refuse it. No pooled connection is held while the checks run (final review
    C-I2): the chat is read on one connection and the message saved on another."""
    async with connection(request) as conn:
        chat = await _chat(conn, chat_id, user.id)
    if chat["status"] != "open":
        raise HTTPException(409, "This chat has ended")
    text, notice = body.body, []
    if chat["is_synthetic"]:
        text = tidy(text)  # bounds the detectors' work, and is what is stored
        [result] = await guards.check([text], kind="base")  # not a profile answer
        if result.rejected:
            raise EntryRejected("body", _REJECTIONS[result.rejected])
        if result.removed and not any(c.isalnum() for c in result.clean):
            raise EntryRejected("body", refusal(text, result.removed, answer=False))
        text, notice = result.clean, removal_notice([(text, result.removed)])
    async with connection(request) as conn:
        try:
            sent = await send_message(conn, chat_id, user.id, text)
        except ChatClosed:  # closed while the checks ran
            raise HTTPException(409, "This chat has ended") from None
        except LookupError:  # gone with an account deleted meanwhile
            raise HTTPException(404, "Chat not found") from None
        await conn.commit()  # the message is saved before anyone hears of it
        if sent.tell is not None:
            await tell(conn, sent.tell, chat_id, sent.message_id)
    return SentMessage(
        id=sent.message_id,
        sender="me",
        body=text,
        is_ai=False,
        removed_notice=notice,
    )


@router.post("/{chat_id}/unmatch", status_code=204)
async def unmatch_chat(chat_id: int, user: CurrentUser, conn: Conn) -> None:
    try:
        await unmatch(conn, chat_id, user.id)
    except LookupError:
        raise HTTPException(404, "Chat not found") from None
