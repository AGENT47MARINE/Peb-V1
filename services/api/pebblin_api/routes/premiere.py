"""The premiere: its card in the chat, Watch together paced by the server's clock, solo
playback, reactions and the recap.

Nothing of a premiere is shown until the editor has reviewed it (409 until then). Every line
goes through `visible_turns`, so withheld lines stay withheld and the editor's flags show as
"not confirmed: ask them". Importing this module registers, through `pebblin_core.premiere`,
what switching Watch together off does.
"""

from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from psycopg import AsyncConnection
from psycopg.rows import tuple_row
from pydantic import BaseModel, ConfigDict

from pebblin_api import deps, sse
from pebblin_api.deps import Conn, CurrentUser
from pebblin_api.routes.dates import Side, TurnView, never_share_and_names, visible_turns
from pebblin_core import premiere
from pebblin_core.config import Settings
from pebblin_core.guards.output import mask_never_share
from pebblin_core.premiere import (
    LIVE_SESSION,
    OWN_LINES_ONLY,
    UNAVAILABLE,
    MomentTurn,
    Premiere,
    ReactionKind,
    RecapView,
    Session,
)

router = APIRouter(prefix="/premieres")

By = Literal["me", "them"]


class SessionView(BaseModel):
    """A Watch together session. Phones show `current_line(started_at, now, n,
    line_seconds)`, with `now` on the server's clock: `server_now` when this was sent."""

    id: int
    mode: Literal["together", "solo"]
    status: Literal["inviting", "playing", "lapsed", "done"]
    started_at: datetime | None
    server_now: datetime
    n: int
    line_seconds: float
    you: Side
    by: By
    """Who sent the invite."""


class Them(BaseModel):
    """The other person, so the app can badge an AI persona."""

    first_name: str
    is_synthetic: bool


class PremiereView(BaseModel):
    status: Literal["generating", "ready"]
    title: str
    them: Them
    """The scenario: "Your agents went on a date: {title}"."""
    eta_min: int | None
    """While generating: "Your agents are still on their date, about {eta_min} min"."""
    can_watch_together: bool
    note: str | None
    session: SessionView | None
    """The latest Watch together session, if there has been one."""


class SoloView(BaseModel):
    turns: list[TurnView]
    line_seconds: float


class ReactionView(BaseModel):
    id: int
    turn_idx: int
    kind: ReactionKind
    by: By
    them: Them


class NewReaction(BaseModel):
    model_config = ConfigDict(extra="forbid")  # no free text, so nothing can be injected

    turn_idx: int
    kind: ReactionKind


@contextmanager
def _http_errors() -> Iterator[None]:
    try:
        yield
    except premiere.NoPremiere:
        raise HTTPException(404, "Premiere not found") from None
    except premiere.Gone as exc:
        raise HTTPException(410, str(exc)) from None
    except premiere.NotNow as exc:
        raise HTTPException(409, str(exc)) from None


async def _watchable(conn: AsyncConnection, date_id: int, user_id: int) -> Premiere:
    with _http_errors():
        found = await premiere.load_premiere(conn, date_id, user_id)
        premiere.check_watchable(found)
    return found


def _settings(request: Request) -> Settings:
    return request.app.state.settings


def _session_view(
    session: Session, found: Premiere, user_id: int, settings: Settings, now: datetime
) -> SessionView:
    return SessionView(
        id=session.id,
        mode=session.mode,
        status=session.shown_status(now, settings.invite_seconds),
        started_at=session.started_at,
        server_now=now,
        n=found.saved_turns,
        line_seconds=settings.premiere_line_seconds,
        you=found.side(user_id),
        by="me" if session.invited_by == user_id else "them",
    )


def _them(found: Premiere, user_id: int) -> Them:
    first_name, is_synthetic = found.them(user_id)
    return Them(first_name=first_name, is_synthetic=is_synthetic)


async def _reactions(
    conn: AsyncConnection, found: Premiere, user_id: int, after: int = 0
) -> list[ReactionView]:
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "SELECT id, turn_idx, kind, user_id FROM reactions WHERE date_id = %s AND id > %s "
        "ORDER BY id",
        (found.id, after),
    )
    them = _them(found, user_id)
    return [
        ReactionView(
            id=rid, turn_idx=idx, kind=kind, by="me" if uid == user_id else "them", them=them
        )
        for rid, idx, kind, uid in await cur.fetchall()
    ]


async def _moment_lines(conn: AsyncConnection, found: Premiere) -> list[MomentTurn]:
    """The lines a recap may show: neither withheld nor flagged as invented."""
    _, turns = await visible_turns(conn, found.id, "a", -1)
    names = {"a": found.names[0], "b": found.names[1]}
    return [
        MomentTurn(t.idx, names[t.speaker], t.text) for t in turns if not (t.flagged or t.withheld)
    ]


async def _refresh_recap(
    conn: AsyncConnection, found: Premiere, *, create: bool = False
) -> RecapView | None:
    lines = await _moment_lines(conn, found)
    return await premiere.refresh_recap(conn, found.id, lines, create=create)


@router.get("/{date_id}")
async def get_premiere(
    date_id: int, request: Request, user: CurrentUser, conn: Conn
) -> PremiereView:
    """The premiere card. 410 once the chat has closed or the premiere stopped."""
    settings = _settings(request)
    with _http_errors():
        found = await premiere.load_premiere(conn, date_id, user.id)
    if found.gone:  # its card is unavailable, or the chat has closed
        raise HTTPException(410, "This premiere is no longer available")
    status = premiere.card_status(found.status, found.reviewed)
    latest = await premiere.latest_session(conn, date_id)
    session = _session_view(latest, found, user.id, settings, deps.utcnow()) if latest else None
    return PremiereView(
        status=status,
        title=found.title,
        them=_them(found, user.id),
        eta_min=None if found.reviewed else found.eta_minutes(settings),
        can_watch_together=found.can_watch_together,
        note=None if found.can_watch_together else UNAVAILABLE,
        session=session,
    )


@router.post("/{date_id}/together")
async def together(
    date_id: int, request: Request, user: CurrentUser, conn: Conn
) -> SessionView:
    """Invite the other person to watch together, or get the invite or session there is.
    An AI persona joins at once."""
    settings, now = _settings(request), deps.utcnow()
    with _http_errors():
        session = await premiere.invite(
            conn, date_id, user.id, now,
            invite_seconds=settings.invite_seconds,
            line_seconds=settings.premiere_line_seconds,
        )
        found = await premiere.load_premiere(conn, date_id, user.id)
    if found.is_synthetic(found.other(user.id)):
        await _refresh_recap(conn, found)  # an AI persona's reactions count too
    return _session_view(session, found, user.id, settings, now)


@router.post("/sessions/{session_id}/join")
async def join(
    session_id: int, request: Request, user: CurrentUser, conn: Conn
) -> SessionView:
    """Join within the invite window: both phones start after the lead-in. 410 after it."""
    settings, now = _settings(request), deps.utcnow()
    with _http_errors():
        session = await premiere.join(
            conn, session_id, user.id, now, invite_seconds=settings.invite_seconds
        )
        found = await premiere.load_premiere(conn, session.date_id, user.id)
    return _session_view(session, found, user.id, settings, now)


@router.post("/{date_id}/solo")
async def solo(date_id: int, request: Request, user: CurrentUser, conn: Conn) -> SoloView:
    """Every line, for the phone to pace itself. Flagged lines carry `flagged: true`."""
    found = await _watchable(conn, date_id, user.id)
    _, turns = await visible_turns(conn, date_id, found.side(user.id), -1)
    return SoloView(turns=turns, line_seconds=_settings(request).premiere_line_seconds)


@router.get("/{date_id}/reactions")
async def reactions(date_id: int, user: CurrentUser, conn: Conn) -> list[ReactionView]:
    """Both people's reactions, including those saved while one watched alone."""
    found = await _watchable(conn, date_id, user.id)
    return await _reactions(conn, found, user.id)


@router.post("/{date_id}/reactions", status_code=201)
async def react(date_id: int, body: NewReaction, user: CurrentUser, conn: Conn) -> ReactionView:
    """React to a line. "So me" and "Not me" only on your own agent's lines; a "Not me"
    also feeds your style notes."""
    found = await _watchable(conn, date_id, user.id)
    you = found.side(user.id)
    _, turns = await visible_turns(conn, date_id, you, -1)
    line = next((t for t in turns if t.idx == body.turn_idx), None)
    if line is None or line.withheld:
        raise HTTPException(422, "No such line")
    if body.kind in OWN_LINES_ONLY and line.speaker != you:
        raise HTTPException(422, "That's for your own agent's lines")
    with _http_errors():
        reaction_id = await premiere.add_reaction(conn, date_id, user.id, body.turn_idx, body.kind)
    await _refresh_recap(conn, found)
    return ReactionView(
        id=reaction_id, turn_idx=body.turn_idx, kind=body.kind, by="me",
        them=_them(found, user.id),
    )


async def _session_events(
    request: Request, date_id: int, user_id: int, you: Side, after: int
) -> AsyncIterator[bytes]:
    hub, pool, settings = request.app.state.hub, request.app.state.pool, _settings(request)
    channel = f"premiere:{date_id}"
    queue = hub.subscribe(channel)  # before the first read, so nothing falls between
    sent = recap_seen = None
    try:
        yield sse.comment("connected")
        while True:
            async with pool.connection() as conn:
                try:
                    found = await premiere.load_premiere(conn, date_id, user_id)
                except premiere.NoPremiere:  # deleted with its user
                    found = None
                session = await premiere.latest_session(conn, date_id)
                new = [] if found is None else await _reactions(conn, found, user_id, after)
                recap_saved = await premiere.recap_saved_at(conn, date_id)
            if found is None or found.gone or session is None:
                yield sse.event({"you": you, "status": "closed"}, name="done")
                return
            view = _session_view(session, found, user_id, settings, deps.utcnow())
            state = view.model_dump(exclude={"server_now"})
            if state != sent:
                lapsed = view.status == "lapsed" and view.by == "me"
                data = {"type": "session", "session": view.model_dump(mode="json")}
                yield sse.event({**data, "lapsed": lapsed})
                sent = state
            for reaction in new:
                yield sse.event({"type": "reaction", **reaction.model_dump()}, id=reaction.id)
                after = reaction.id
            if recap_saved != recap_seen:
                yield sse.event({"type": "recap"})
                recap_seen = recap_saved
            if view.status not in LIVE_SESSION:
                yield sse.event({"you": you, "status": view.status}, name="done")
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
    after: int = 0,
    last_event_id: Annotated[int | None, Header()] = None,
) -> StreamingResponse:
    """The latest Watch together session as it changes, and reactions as they are saved.

    Unnamed events: `{"type": "session", "session", "lapsed"}`, where `lapsed` is true for
    the inviter of an invite that lapsed ("They're not here right now"), and `{"type":
    "reaction", ...}`, whose event id is the reaction's, so `Last-Event-ID` (or `after`)
    resumes after the last one seen. `{"type": "recap"}`, with no id, says the recap was
    created or refreshed, or that there is one already as the stream opens: fetch it again.
    Ends with a `done` event once the session is over or
    the premiere is gone. 409 when there has been no session.
    """
    found = await _watchable(conn, date_id, user.id)
    if await premiere.latest_session(conn, date_id) is None:
        raise HTTPException(409, "Nothing to watch together yet")
    start = after if last_event_id is None else last_event_id
    return sse.response(_session_events(request, date_id, user.id, found.side(user.id), start))


async def _masked(conn: AsyncConnection, recap: RecapView, date_id: int) -> RecapView:
    """The stored recap checked again against both people's never-share lists as they are
    now (C9): a moment that holds a value is left out, and so is such a question."""
    never_share, own_names = await never_share_and_names(conn, date_id)
    return RecapView(
        moments=[
            m for m in recap.moments
            if mask_never_share(m.text, never_share, None, own_names) is not None
        ],
        ask_in_person=recap.ask_in_person
        and mask_never_share(recap.ask_in_person, never_share, None, own_names),
    )


async def _for_viewer(
    conn: AsyncConnection, recap: RecapView, date_id: int, user_id: int
) -> RecapView:
    """The recap as `user_id` may see it, masked (`_masked`): until they have watched to
    the end themselves, every moment's reactions are left out and the moments come in line
    order, so neither the counts nor a ranking by them can spoil it (contract 2). The
    moments' text and the question stay."""
    recap = await _masked(conn, recap, date_id)
    cur = await conn.execute(
        "SELECT 1 FROM premiere_finishes WHERE date_id = %s AND user_id = %s", (date_id, user_id)
    )
    if await cur.fetchone() is not None:
        return recap
    return RecapView(
        moments=[
            m.model_copy(update={"reactions": {}})
            for m in sorted(recap.moments, key=lambda m: m.turn_idx)
        ],
        ask_in_person=recap.ask_in_person,
    )


@router.post("/{date_id}/finished")
async def finished(date_id: int, user: CurrentUser, conn: Conn) -> RecapView:
    """The caller watched to the end. The first to finish brings the recap card."""
    found = await _watchable(conn, date_id, user.id)
    await conn.execute(
        "INSERT INTO premiere_finishes (date_id, user_id) VALUES (%s, %s) "
        "ON CONFLICT DO NOTHING",
        (date_id, user.id),
    )
    recap = await _refresh_recap(conn, found, create=True)
    return await _for_viewer(conn, recap, date_id, user.id)


@router.get("/{date_id}/recap")
async def recap(date_id: int, user: CurrentUser, conn: Conn) -> RecapView:
    """The recap, once someone has finished watching (409 before). Its reactions only for a
    caller who has finished too."""
    await _watchable(conn, date_id, user.id)
    if (saved := await premiere.saved_recap(conn, date_id)) is None:
        raise HTTPException(409, "No recap yet")
    return await _for_viewer(conn, saved, date_id, user.id)
