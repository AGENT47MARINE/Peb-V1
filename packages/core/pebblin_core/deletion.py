"""Deleting everything a user left behind: their rows in every table, and their photo files.

Most rows go with the user's own row, by the schema's cascades: their photos, persona,
cards, drops, intents, matches and chats (with every message in them), dates (with turns,
trailers, reviews, sessions, reactions and recaps), activity and sessions. What names the
user without a foreign key is deleted here first: jobs, other people's activity entries
about them or their chats, dates and cards, and reports about them or what they wrote.
Their photo files go only once the deletion has committed (`remove_photo_files`), so a
deletion that rolls back never leaves rows pointing at missing files. The API imports
this module: no model code here.
"""

import asyncio
import logging
from pathlib import Path

from psycopg import AsyncConnection
from psycopg.errors import DeadlockDetected
from psycopg.rows import tuple_row

from pebblin_core.config import Settings
from pebblin_core.photos.store import delete_photo

log = logging.getLogger(__name__)

DEADLOCK_TRIES = 3
"""A deletion that Postgres picks to break a deadlock is tried again this many times in all."""


async def _ids(conn: AsyncConnection, query: str, user_id: int) -> list[str]:
    """The ids `query` finds for the user, as text: jsonb payloads hold them as numbers,
    which `->>` reads as text."""
    cur = await conn.execute(query, {"user": user_id})
    return [str(row_id) for (row_id,) in await cur.fetchall()]


async def delete_user_data(
    conn: AsyncConnection, settings: Settings, user_id: int
) -> list[str]:
    """Delete the user's rows in every table. A user who does not exist is not an error.
    Commits, unless the caller has a transaction open (then a savepoint of it).

    Returns the paths of their photo files inside the photo folder: hand them to
    `remove_photo_files` once the rows' deletion has committed (final review B minor).

    The user's row is locked first, then their drops, dates, chats and drop items, each
    in id order, as everything else takes them, before the cascades delete them. A
    deletion Postgres still fails to break a deadlock (a delivery's push waits on the
    user's row, say) is tried again."""
    for attempt in range(1, DEADLOCK_TRIES + 1):
        try:
            paths = await _delete_rows(conn, user_id)
            break
        except DeadlockDetected:
            if attempt == DEADLOCK_TRIES:
                raise
            log.warning("deleting user %s met a deadlock; trying again", user_id)
            await asyncio.sleep(0.05 * attempt)
    if paths is None:
        return []
    photo_dir = (settings.data_dir / "photos").resolve()
    inside = []
    for path in paths:
        if Path(path).resolve().is_relative_to(photo_dir):  # never a file outside it
            inside.append(path)
        else:
            log.warning("user %s had a photo outside the photo folder; left in place", user_id)
    log.info("deleted user %s", user_id)
    return inside


def remove_photo_files(user_id: int, paths: list[str]) -> None:
    """Delete the photo files `delete_user_data` returned. Call after its commit."""
    for path in paths:
        delete_photo(path)
    log.info("removed %s photo files of user %s", len(paths), user_id)


_LOCKS = [
    "SELECT 1 FROM drops WHERE user_id = %(user)s ORDER BY id FOR UPDATE",
    "SELECT 1 FROM dates WHERE %(user)s IN (user_a, user_b) ORDER BY id FOR UPDATE",
    "SELECT 1 FROM chats c JOIN matches m ON m.id = c.match_id "
    "WHERE %(user)s IN (m.user_a, m.user_b) ORDER BY c.id FOR UPDATE OF c",
    "SELECT 1 FROM drop_items WHERE %(user)s IN (user_id, target_id) ORDER BY id FOR UPDATE",
]
"""What the cascades will delete, locked in the order the rest of the code base takes it:
a drop before its dates (delivery), then dates, chats and drop items (`locks.py`)."""


async def _delete_rows(conn: AsyncConnection, user_id: int) -> list[str] | None:
    """The deletion's one transaction. The user's photo paths; None if there is no user."""
    async with conn.transaction():
        cur = conn.cursor(row_factory=tuple_row)
        await cur.execute("SELECT 1 FROM users WHERE id = %s FOR UPDATE", (user_id,))
        if await cur.fetchone() is None:
            return None
        for lock in _LOCKS:
            await cur.execute(lock, {"user": user_id})
        await cur.execute(
            "SELECT path FROM profile_photos WHERE user_id = %(user)s "
            "UNION ALL SELECT path FROM interest_photos WHERE user_id = %(user)s",
            {"user": user_id},
        )
        paths = [path for (path,) in await cur.fetchall()]
        photos = await _ids(conn, "SELECT id FROM interest_photos WHERE user_id = %(user)s", user_id)
        dates = await _ids(
            conn, "SELECT id FROM dates WHERE %(user)s IN (user_a, user_b)", user_id
        )
        chats = await _ids(
            conn,
            "SELECT c.id FROM chats c JOIN matches m ON m.id = c.match_id "
            "WHERE %(user)s IN (m.user_a, m.user_b)",
            user_id,
        )
        items = await _ids(
            conn,
            "SELECT id FROM drop_items WHERE %(user)s IN (user_id, target_id)",
            user_id,
        )
        drops = await _ids(conn, "SELECT id FROM drops WHERE user_id = %(user)s", user_id)
        ids = {
            "user": str(user_id),
            "photos": photos,
            "dates": dates,
            "chats": chats,
            "items": items,
            "drops": drops,
        }

        await cur.execute(
            "DELETE FROM abuse_reports WHERE (target_kind = 'user' AND target_id::text = %(user)s) "
            "OR (target_kind IN ('message', 'persona_reply') AND target_id IN "
            "(SELECT id FROM messages WHERE chat_id::text = ANY(%(chats)s))) "
            "OR (target_kind = 'turn' AND target_id IN "
            "(SELECT id FROM date_turns WHERE date_id::text = ANY(%(dates)s))) "
            "OR (target_kind = 'trailer' AND target_id IN "
            "(SELECT id FROM trailers WHERE date_id::text = ANY(%(dates)s))) "
            "OR (target_kind = 'recap' AND target_id::text = ANY(%(dates)s))",
            ids,
        )
        await cur.execute(
            "DELETE FROM activity WHERE payload->>'user_id' = %(user)s "
            "OR payload->>'chat_id' = ANY(%(chats)s) OR payload->>'date_id' = ANY(%(dates)s) "
            "OR payload->>'item_id' = ANY(%(items)s) OR payload->>'drop_id' = ANY(%(drops)s)",
            ids,
        )
        # Of every status: a running job's end then updates no row, which is harmless.
        await cur.execute(
            "DELETE FROM jobs WHERE payload->>'user_id' = %(user)s "
            "OR payload->>'persona' = %(user)s OR payload->>'other' = %(user)s "
            "OR payload->>'date_id' = ANY(%(dates)s) OR payload->>'photo_id' = ANY(%(photos)s) "
            "OR payload->>'chat_id' = ANY(%(chats)s)",
            ids,
        )
        await cur.execute("DELETE FROM users WHERE id = %s", (user_id,))
    return paths
