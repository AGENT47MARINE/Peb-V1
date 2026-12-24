"""Profile and interest photos. Photo bytes are never logged.

Importing this module registers what switching photo analysis on or off does.
"""

import asyncio
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response, UploadFile
from psycopg import AsyncConnection
from pydantic import BaseModel

from pebblin_api import deps
from pebblin_api.deps import Conn, ConsentedUser, CurrentUser
from pebblin_api.limits import too_large
from pebblin_core.config import Settings
from pebblin_core.drops import VISIBLE
from pebblin_core.jobs import Priority, enqueue
from pebblin_core.matching.modes import CONSENT_HANDLERS, Consents
from pebblin_core.persona.refresh import profile_changed
from pebblin_core.photos.store import (
    ImageTooLarge,
    UnsupportedImage,
    delete_photo,
    photo_path,
    photo_url,
    reencode,
    save_photo,
)

MAX_PROFILE_PHOTOS = 3
MAX_INTEREST_PHOTOS = 6
INTEREST_PHOTOS_NEEDED = 3  # this many complete the onboarding step
NO_STORE = "private, no-store"

router = APIRouter()


class Photo(BaseModel):
    id: int
    url: str


async def _reencoded(file: UploadFile, settings: Settings) -> bytes:
    # `UploadLimit` bounds the request; this is the limit on the photo inside it.
    if file.size > settings.max_photo_bytes:
        raise HTTPException(413, too_large(settings.max_photo_bytes))
    try:
        return await asyncio.to_thread(
            reencode, await file.read(), max_pixels=settings.max_photo_pixels
        )
    except ImageTooLarge:
        raise HTTPException(422, "That photo is too large. Try a smaller one.") from None
    except UnsupportedImage:
        raise HTTPException(422, "That file isn't a photo we can read") from None


_PHOTO_ANALYSIS = (
    "SELECT coalesce((consents->>'photo_analysis')::boolean, false) FROM users WHERE id = %s"
)


async def _photo_analysis(conn: AsyncConnection, user_id: int, *, lock: bool = False) -> bool:
    """Whether the user allows photo analysis.

    `lock` makes this user's uploads and consent changes take turns until the commit.
    """
    query = f"{_PHOTO_ANALYSIS} FOR NO KEY UPDATE" if lock else _PHOTO_ANALYSIS
    cur = await conn.execute(query, (user_id,))
    (allowed,) = await cur.fetchone()
    return allowed


async def _enqueue_tagging(conn: AsyncConnection, photo_id: int) -> None:
    await enqueue(
        conn, "photo.tag", {"photo_id": photo_id}, Priority.PHOTO, dedupe_key=f"tag:{photo_id}"
    )


@router.post("/me/profile-photos", status_code=201)
async def add_profile_photo(
    file: UploadFile, user: ConsentedUser, conn: Conn, request: Request
) -> Photo:
    img = await _reencoded(file, request.app.state.settings)
    if await asyncio.to_thread(request.app.state.nsfw.is_nsfw, img):
        raise HTTPException(422, "This photo can't be used")

    await _photo_analysis(conn, user.id, lock=True)  # only the lock is wanted here
    cur = await conn.execute(
        "SELECT count(*), coalesce(max(position) + 1, 0) FROM profile_photos WHERE user_id = %s",
        (user.id,),
    )
    count, position = await cur.fetchone()
    if count >= MAX_PROFILE_PHOTOS:
        raise HTTPException(409, f"You can add {MAX_PROFILE_PHOTOS} profile photos")

    path = save_photo(request.app.state.settings, img)
    cur = await conn.execute(
        "INSERT INTO profile_photos (user_id, path, position) VALUES (%s, %s, %s) RETURNING id",
        (user.id, path, position),
    )
    (photo_id,) = await cur.fetchone()
    await deps.advance_onboarding(conn, user.id, "profile-photos")
    return Photo(id=photo_id, url=photo_url(path))


# CurrentUser, not ConsentedUser: someone never asked has not allowed it either, so gets 403.
@router.post("/me/interest-photos", status_code=201)
async def add_interest_photo(
    file: UploadFile, user: CurrentUser, conn: Conn, request: Request
) -> Photo:
    # Checked before decoding anything, and again under the lock: it may change meanwhile.
    off = HTTPException(403, "Photo analysis is off")
    if not await _photo_analysis(conn, user.id):
        raise off
    img = await _reencoded(file, request.app.state.settings)
    if not await _photo_analysis(conn, user.id, lock=True):
        raise off
    cur = await conn.execute("SELECT count(*) FROM interest_photos WHERE user_id = %s", (user.id,))
    (count,) = await cur.fetchone()
    if count >= MAX_INTEREST_PHOTOS:
        raise HTTPException(409, f"You can add {MAX_INTEREST_PHOTOS} interest photos")

    path = save_photo(request.app.state.settings, img)
    cur = await conn.execute(
        "INSERT INTO interest_photos (user_id, path) VALUES (%s, %s) RETURNING id",
        (user.id, path),
    )
    (photo_id,) = await cur.fetchone()
    await _enqueue_tagging(conn, photo_id)
    if count + 1 >= INTEREST_PHOTOS_NEEDED:
        await deps.advance_onboarding(conn, user.id, "interest-photos")
    return Photo(id=photo_id, url=photo_url(path))


async def _delete(conn: AsyncConnection, table: str, photo_id: int, user_id: int) -> None:
    cur = await conn.execute(
        f"DELETE FROM {table} WHERE id = %s AND user_id = %s RETURNING path", (photo_id, user_id)
    )
    row = await cur.fetchone()
    if row is None:
        raise HTTPException(404, "No such photo")
    delete_photo(row[0])


@router.delete("/me/profile-photos/{photo_id}", status_code=204)
async def delete_profile_photo(photo_id: int, user: CurrentUser, conn: Conn) -> None:
    """409 for an onboarded user's last profile photo: their card needs one."""
    await _photo_analysis(conn, user.id, lock=True)  # deletes of one user take turns
    cur = await conn.execute(
        "SELECT u.onboarding_step, count(p.id) FROM users u "
        "LEFT JOIN profile_photos p ON p.user_id = u.id WHERE u.id = %s "
        "GROUP BY u.onboarding_step",
        (user.id,),
    )
    step, count = await cur.fetchone()
    if step == deps.ONBOARDING_STEPS[-1] and count <= 1:
        cur = await conn.execute(
            "SELECT 1 FROM profile_photos WHERE id = %s AND user_id = %s", (photo_id, user.id)
        )
        if await cur.fetchone() is not None:
            raise HTTPException(409, "Add another photo before you remove this one")
    await _delete(conn, "profile_photos", photo_id, user.id)


@router.delete("/me/interest-photos/{photo_id}", status_code=204)
async def delete_interest_photo(photo_id: int, user: CurrentUser, conn: Conn) -> None:
    await _delete(conn, "interest_photos", photo_id, user.id)  # its tags cascade
    await profile_changed(conn, user.id)


# Interest photos are for their owner. A profile photo is also for a viewer who is shown
# the owner's card in their drop, has an open match with them or has them in "Likes you",
# unless either blocked the other.
_VISIBLE = f"""
SELECT 1 FROM interest_photos WHERE path = %(path)s AND user_id = %(viewer)s
UNION ALL
SELECT 1 FROM profile_photos p WHERE p.path = %(path)s AND (
    p.user_id = %(viewer)s
    OR NOT EXISTS (
        SELECT 1 FROM blocks
        WHERE (blocker_id, blocked_id) IN ((p.user_id, %(viewer)s), (%(viewer)s, p.user_id))
    )
    AND NOT EXISTS (
        SELECT 1 FROM matches
        WHERE status = 'unmatched'
        AND (user_a, user_b) IN ((p.user_id, %(viewer)s), (%(viewer)s, p.user_id))
    )
    AND (
        EXISTS (
            SELECT 1 FROM drop_items i
            WHERE i.user_id = %(viewer)s AND i.target_id = p.user_id AND {VISIBLE}
        )
        OR EXISTS (
            SELECT 1 FROM matches
            WHERE status = 'open'
            AND (user_a, user_b) IN ((p.user_id, %(viewer)s), (%(viewer)s, p.user_id))
        )
        OR EXISTS (
            SELECT 1 FROM pair_intents i
            WHERE i.actor_id = p.user_id AND i.target_id = %(viewer)s
            AND i.intent IN ('sent_agent', 'interested')
            AND NOT EXISTS (
                SELECT 1 FROM pair_intents
                WHERE actor_id = %(viewer)s AND target_id = p.user_id AND intent = 'passed'
            )
        )
    )
)
"""


@router.get("/photos/{key}", response_class=Response)
async def get_photo(key: str, user: CurrentUser, conn: Conn, request: Request) -> Response:
    """404 both for no such photo and for one the caller may not see."""
    # The key only ever reaches the file system after matching a stored path exactly.
    path = photo_path(request.app.state.settings, key)
    row = None
    if key.isalnum():  # keys are hex; Postgres would reject a NUL with an error
        cur = await conn.execute(_VISIBLE, {"path": path, "viewer": user.id})
        row = await cur.fetchone()
    if row is None:
        raise HTTPException(404, "No such photo")
    try:
        # Read at once: on Windows a file held open for streaming cannot be deleted.
        data = await asyncio.to_thread(Path(path).read_bytes)
    except FileNotFoundError:
        raise HTTPException(404, "No such photo") from None
    # A photo shown to someone may stop being theirs to see: never kept by any cache.
    return Response(data, media_type="image/webp", headers={"Cache-Control": NO_STORE})


async def _on_photo_analysis_change(
    conn: AsyncConnection, user_id: int, old: Consents, new: Consents
) -> None:
    if new.photo_analysis == old.photo_analysis:
        return
    if new.photo_analysis:
        cur = await conn.execute(
            "SELECT id FROM interest_photos WHERE user_id = %s AND status = 'pending'", (user_id,)
        )
        for (photo_id,) in await cur.fetchall():
            await _enqueue_tagging(conn, photo_id)
        return
    # Tags first, by source: a photo tag need not name its photo.
    await conn.execute("DELETE FROM photo_tags WHERE user_id = %s AND source = 'photo'", (user_id,))
    cur = await conn.execute(
        "DELETE FROM interest_photos WHERE user_id = %s RETURNING path", (user_id,)
    )
    for (path,) in await cur.fetchall():
        delete_photo(path)
    await profile_changed(conn, user_id)


CONSENT_HANDLERS.append(_on_photo_analysis_change)
