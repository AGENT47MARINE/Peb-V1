"""A user's consents and AI-date mode, and who is told when they change."""

from collections.abc import Awaitable, Callable
from typing import Literal

from psycopg import AsyncConnection
from psycopg.rows import tuple_row
from pydantic import BaseModel

from pebblin_core.activity import forget_trailers
from pebblin_core.dates.runner import LIVE, abort_date

AiMode = Literal["scout", "ask", "off"]


class Consents(BaseModel):
    photo_analysis: bool
    ai_mode: AiMode
    watch_together: bool


ConsentHandler = Callable[[AsyncConnection, int, Consents, Consents], Awaitable[None]]
"""(conn, user_id, old, new), run in the transaction that saves `new`."""

# Each handler is appended by the module that owns it, and checks its own field.
CONSENT_HANDLERS: list[ConsentHandler] = []


async def on_consent_change(
    conn: AsyncConnection, user_id: int, old: Consents, new: Consents
) -> None:
    for handler in CONSENT_HANDLERS:
        await handler(conn, user_id, old, new)


# The user's short dates with someone they are not chatting with, locked in one statement
# in id order: live and done ones alike, so this never holds a live date while it waits on a
# done one that a drop's batch holds (the deadlock of the final review).
_WITHDRAWABLE = """
SELECT d.id, d.status FROM dates d
WHERE d.kind = 'short' AND %(user)s IN (d.user_a, d.user_b)
  AND NOT EXISTS (
      SELECT 1 FROM matches m JOIN chats c ON c.match_id = m.id
      WHERE c.status = 'open'
        AND least(m.user_a, m.user_b) = least(d.user_a, d.user_b)
        AND greatest(m.user_a, m.user_b) = greatest(d.user_a, d.user_b))
ORDER BY d.id FOR NO KEY UPDATE OF d
"""


async def on_mode_change(
    conn: AsyncConnection, user_id: int, old: Consents, new: Consents
) -> None:
    """Switching to Off or Ask-me-first takes effect at once (spec 5.3): every short date of
    the user's that has not led to an open chat is stopped, its transcript and trailer are
    deleted, both people's items for it become plain cards, and their "Trailer ready" goes. A
    withdrawn date counts as aborted, so the pair may have a new one later. Open chats and
    their premieres stay."""
    if old.ai_mode == new.ai_mode or new.ai_mode == "scout":
        return
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(_WITHDRAWABLE, {"user": user_id})
    rows = await cur.fetchall()
    if not rows:
        return
    for date_id, status in rows:
        if status in LIVE:
            await abort_date(conn, date_id)  # its next turn job then runs nothing
    withdrawn = [date_id for date_id, status in rows if status in (*LIVE, "done")]
    every = [date_id for date_id, _ in rows]
    await cur.execute(
        "UPDATE dates SET status = 'aborted', end_reason = 'withdrawn', "
        "ended_at = coalesce(ended_at, now()) WHERE id = ANY(%s)",
        (withdrawn,),
    )
    await cur.execute("DELETE FROM date_turns WHERE date_id = ANY(%s)", (every,))
    await cur.execute("DELETE FROM trailers WHERE date_id = ANY(%s)", (every,))
    # An item already acted on, expired or withdrawn keeps its status. Locked in id order.
    await cur.execute(
        "UPDATE drop_items SET date_id = NULL, status = CASE WHEN status IN "
        "('preparing', 'trailer') THEN 'plain' ELSE status END WHERE id IN "
        "(SELECT id FROM drop_items WHERE date_id = ANY(%s) ORDER BY id FOR UPDATE)",
        (every,),
    )
    await forget_trailers(conn, every)


CONSENT_HANDLERS.append(on_mode_change)
