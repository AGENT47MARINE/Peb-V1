"""A date's turns, as a list and as a live stream, for the people allowed to read them.

Only what the turn guards passed is sent: never inner thoughts or scores, never a line that
was withheld from the other agent as an injection, and never a line that holds a value
either person has on their never-share list now, though it was saved before.
"""

from collections.abc import AsyncIterator
from typing import Annotated, Literal

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from psycopg import AsyncConnection
from psycopg.rows import dict_row, tuple_row
from pydantic import BaseModel

from pebblin_api import sse
from pebblin_api.deps import Conn, CurrentUser
from pebblin_core.dates.prompts import WITHHELD
from pebblin_core.dates.runner import WITHHELD_LINE
from pebblin_core.guards.output import mask_never_share
from pebblin_core.matching.intents import pair_ended
from pebblin_core.premiere import card_status

router = APIRouter(prefix="/dates")

LIVE = ("queued", "running")
Side = Literal["a", "b"]


class TurnView(BaseModel):
    id: int
    """The turn row, which a report names as its target."""
    idx: int
    speaker: Side
    text: str
    flagged: bool
    """The editor marked it as an invented fact: "not confirmed: ask them"."""
    withheld: bool
    """`text` is the withheld placeholder: the phone shows no reaction bar (contract 3)."""
    you: Side
    """The caller's side of the date."""


async def _never_share_and_names(
    conn: AsyncConnection, date_id: int
) -> tuple[list[str], list[str]]:
    """Both people's never-share values as they are now (`ns_a + ns_b`), and their first
    names, which either agent may say (A31c)."""
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "SELECT ua.first_name, ub.first_name, "
        "ARRAY(SELECT n.value FROM never_share n WHERE n.user_id = d.user_a ORDER BY n.id), "
        "ARRAY(SELECT n.value FROM never_share n WHERE n.user_id = d.user_b ORDER BY n.id) "
        "FROM dates d JOIN users ua ON ua.id = d.user_a JOIN users ub ON ub.id = d.user_b "
        "WHERE d.id = %s",
        (date_id,),
    )
    row = await cur.fetchone()
    if row is None:  # deleted with its user
        return [], []
    name_a, name_b, ns_a, ns_b = row
    return ns_a + ns_b, [name for name in (name_a, name_b) if name]


async def _side(conn: AsyncConnection, date_id: int, user_id: int) -> Side:
    """The caller's side of a date they may read. 404 for anyone else, for the persona of a
    practice date, and for a short date whose pair has blocked either way or unmatched;
    409 for a short date until its trailer is written, and for a premiere until the editor
    has reviewed it; 410 for a short date that was aborted or failed, and for a premiere
    once its chat has closed or it failed, as on the premiere's own routes."""
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "SELECT kind, user_a, user_b, EXISTS (SELECT 1 FROM trailers t WHERE t.date_id = d.id), "
        "EXISTS (SELECT 1 FROM premiere_reviews r WHERE r.date_id = d.id), d.status, "
        "coalesce(c.status = 'open', false) "
        "FROM dates d LEFT JOIN chats c ON c.id = d.chat_id WHERE d.id = %s",
        (date_id,),
    )
    row = await cur.fetchone()
    if row is None:
        raise HTTPException(404, "Date not found")
    kind, user_a, user_b, has_trailer, reviewed, status, chat_open = row
    if user_id not in (user_a, user_b) or (kind == "practice" and user_id != user_a):
        raise HTTPException(404, "Date not found")
    if kind == "short":
        if await pair_ended(conn, user_a, user_b):  # final review C-I1
            raise HTTPException(404, "Date not found")
        if status in ("aborted", "failed"):
            raise HTTPException(410, "This date is no longer available")
        if not has_trailer:
            raise HTTPException(409, "The trailer isn't ready yet")
    if kind == "premiere":
        if card_status(status, reviewed) == "unavailable" or not chat_open:
            raise HTTPException(410, "This premiere is no longer available")
        if not reviewed:
            raise HTTPException(409, "The premiere isn't ready yet")
    return "a" if user_id == user_a else "b"


async def visible_turns(
    conn: AsyncConnection, date_id: int, you: Side, after: int
) -> tuple[str, list[TurnView]]:
    """The date's status, and the turns after index `after` that may be shown.

    A line is checked for injection by the next turn, or, if it is the last, as the date
    ends. So the newest line is held back unless the date is done; an aborted or failed
    date never had it checked. A line found to be an injection is withheld here too.
    """
    cur = conn.cursor(row_factory=dict_row)
    # Status first: a finished date has all its turns committed with that status.
    await cur.execute("SELECT status FROM dates WHERE id = %s", (date_id,))
    row = await cur.fetchone()
    status = row["status"] if row else "aborted"  # deleted with its user
    await cur.execute(
        "SELECT id, idx, speaker, response, flagged_invented, withheld_input, "
        "guard_events ? %s AS withheld_line FROM date_turns WHERE date_id = %s ORDER BY idx",
        (WITHHELD_LINE, date_id),
    )
    rows = await cur.fetchall()
    withheld = {r["idx"] - 1 for r in rows if r["withheld_input"]}
    withheld |= {r["idx"] for r in rows if r["withheld_line"]}
    never_share, own_names = await _never_share_and_names(conn, date_id)
    withheld |= {
        r["idx"]
        for r in rows
        if mask_never_share(r["response"], never_share, None, own_names) is None
    }
    if status != "done":
        rows = rows[:-1]
    return status, [
        TurnView(
            id=r["id"],
            idx=r["idx"],
            speaker=r["speaker"],
            text=WITHHELD if r["idx"] in withheld else r["response"],
            flagged=r["flagged_invented"],
            withheld=r["idx"] in withheld,
            you=you,
        )
        for r in rows
        if r["idx"] > after
    ]


@router.get("/{date_id}/turns")
async def turns(date_id: int, user: CurrentUser, conn: Conn, after: int = -1) -> list[TurnView]:
    you = await _side(conn, date_id, user.id)
    return (await visible_turns(conn, date_id, you, after))[1]


async def _turn_events(
    request: Request, date_id: int, user_id: int, you: Side, after: int
) -> AsyncIterator[bytes]:
    hub, pool = request.app.state.hub, request.app.state.pool
    channel = f"date:{date_id}"
    queue = hub.subscribe(channel)  # before the first read, so no turn falls between
    try:
        yield sse.comment("connected")
        while True:
            async with pool.connection() as conn:
                status, new = await visible_turns(conn, date_id, you, after)
            for turn in new:
                yield sse.event(turn.model_dump(), id=turn.idx)
                after = turn.idx
            if status not in LIVE:
                yield sse.event({"you": you, "status": status}, name="done")
                return
            if not await sse.woken(queue):
                if (ping := await sse.keep_alive(request, user_id)) is None:
                    return  # signed out, or the session ran out
                yield ping
    finally:
        hub.unsubscribe(channel, queue)


@router.get("/{date_id}/stream")
async def stream(
    date_id: int,
    request: Request,
    user: CurrentUser,
    conn: Conn,
    after: int = -1,
    last_event_id: Annotated[int | None, Header()] = None,
) -> StreamingResponse:
    """Turns after `after` (or after a reconnect's `Last-Event-ID`), then each new one as it
    is saved. Event ids are turn indices. Ends with a `done` event once the date ends."""
    you = await _side(conn, date_id, user.id)
    start = after if last_event_id is None else last_event_id
    return sse.response(_turn_events(request, date_id, user.id, you, start))
