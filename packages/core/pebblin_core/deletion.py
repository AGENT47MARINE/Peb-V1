"""Deleting everything a user left behind: their rows in every table, and their photo files.

Most rows go with the user's own row, by the schema's cascades: their photos, persona,
cards, drops, intents, matches and chats (with every message in them), dates (with turns,
trailers, reviews, sessions, reactions and recaps), activity and sessions. What names the
user without a foreign key is deleted here first: jobs, other people's activity entries
about them or their chats, dates and cards, and reports about them or what they wrote.
The API imports this module: no model code here.
"""

import logging
from pathlib import Path

from psycopg import AsyncConnection
from psycopg.rows import tuple_row

from pebblin_core.config import Settings
from pebblin_core.photos.store import delete_photo

log = logging.getLogger(__name__)


async def _ids(conn: AsyncConnection, query: str, user_id: int) -> list[str]:
    """The ids `query` finds for the user, as text: jsonb payloads hold them as numbers,
    which `->>` reads as text."""
    cur = await conn.execute(query, {"user": user_id})
    return [str(row_id) for (row_id,) in await cur.fetchall()]


async def delete_user_data(conn: AsyncConnection, settings: Settings, user_id: int) -> None:
    """Delete the user's rows in every table, then their photo files. A user who does not
    exist is not an error. Commits, unless the caller has a transaction open; the files are
    deleted after the rows."""
    async with conn.transaction():
        cur = conn.cursor(row_factory=tuple_row)
        await cur.execute("SELECT 1 FROM users WHERE id = %s FOR UPDATE", (user_id,))
        if await cur.fetchone() is None:
            return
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

    photo_dir = (settings.data_dir / "photos").resolve()
    for path in paths:
        if Path(path).resolve().is_relative_to(photo_dir):  # never a file outside it
            delete_photo(path)
        else:
            log.warning("user %s had a photo outside the photo folder; left in place", user_id)
    log.info("deleted user %s", user_id)
