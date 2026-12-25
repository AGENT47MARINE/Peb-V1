"""Developer shortcuts, so the later screens can be tried by hand. The app includes this
router only when `dev_mode` is on; otherwise every path here is a 404. A shortcut acts on
the caller's own data, or on an AI persona, never on another tester (spec 7)."""

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from pebblin_api import deps
from pebblin_api.deps import Conn, CurrentUser
from pebblin_core import drops
from pebblin_core.activity import Tell, push_all
from pebblin_core.deletion import delete_user_data, remove_photo_files
from pebblin_core.matching.intents import OPEN_ITEMS, act

router = APIRouter(prefix="/dev")


class Refreshed(BaseModel):
    added: int


class PersonaInterest(BaseModel):
    chat_id: int | None


async def _clear_today(conn, user_id: int) -> None:
    """Forget the caller's drop of today, so another can be prepared. Its cards stay, now
    in no drop."""
    today = drops.local(deps.utcnow()).date()
    await conn.execute(
        "UPDATE drop_items SET drop_id = NULL WHERE drop_id IN "
        "(SELECT id FROM drops WHERE user_id = %s AND day = %s)",
        (user_id, today),
    )
    await conn.execute("DELETE FROM drops WHERE user_id = %s AND day = %s", (user_id, today))


@router.post("/drop/refresh")
async def refresh_drop(user: CurrentUser, conn: Conn) -> Refreshed:
    """Top the caller's list up to five now with AI personas, and deliver it at once, as
    the drop hour would: a card whose date is still running shows as a plain card, and turns
    into a trailer card when its trailer is written. Real testers are never picked here."""
    now = deps.utcnow()
    await drops.lock_user(conn, user.id)
    await _clear_today(conn, user.id)
    # AI personas only: a shortcut never starts a date with a real tester (spec 7).
    added = await drops.prepare_drop(
        conn, user.id, drops.local(now).date(), now, synthetic_only=True
    )
    cur = await conn.execute(
        "SELECT id FROM drops WHERE user_id = %s AND delivered_at IS NULL ORDER BY id", (user.id,)
    )
    drop_ids = [drop_id for (drop_id,) in await cur.fetchall()]
    for drop_id in drop_ids:
        # Each in its own transaction, the first apart from the preparation too: a delivery
        # tells the user, and nothing may be locked after that (`locks`). The commit gives up
        # the user's row, which makes one user's refreshes take turns: take it again.
        await conn.commit()
        await drops.lock_user(conn, user.id)
        await drops.deliver(conn, drop_id, now)
    return Refreshed(added=added)


@router.post("/reset-day", status_code=204)
async def reset_day(user: CurrentUser, conn: Conn) -> None:
    """Start the caller's day again: their open cards expire and today's drop is forgotten,
    so the next preparation fills a whole new drop."""
    await drops.lock_user(conn, user.id)
    await conn.execute(
        "UPDATE drop_items SET status = 'expired' WHERE user_id = %s AND status = ANY(%s)",
        (user.id, OPEN_ITEMS),
    )
    await _clear_today(conn, user.id)


@router.post("/synthetic/{user_id}/interested")
async def persona_interested(
    user_id: int, user: CurrentUser, conn: Conn, request: Request
) -> PersonaInterest:
    """Make an AI persona interested in the caller, as its own answer would. 403 for anyone
    who is not an AI persona."""
    cur = await conn.execute("SELECT is_synthetic FROM users WHERE id = %s", (user_id,))
    row = await cur.fetchone()
    if row is None or user_id == user.id:
        raise HTTPException(404, "No such user")
    if not row[0]:
        raise HTTPException(403, "Only an AI persona can be made interested")
    await drops.lock_user(conn, user.id)
    tells: list[Tell] = []
    result = await act(
        conn, user_id, user.id, "interested", settings=request.app.state.settings, tells=tells
    )
    await drops.follow_up(conn, user_id, user.id, result)
    await push_all(conn, tells)
    return PersonaInterest(chat_id=result.chat_id)


@router.delete("/me", status_code=204)
async def delete_me(user: CurrentUser, conn: Conn, request: Request) -> None:
    """Delete everything of the caller's, photos included. Their session ends with it. The
    photo files go once the rows' deletion has committed."""
    paths = await delete_user_data(conn, request.app.state.settings, user.id)
    await conn.commit()
    remove_photo_files(user.id, paths)
