"""A user's consents and AI-date mode, and who is told when they change."""

from collections.abc import Awaitable, Callable
from typing import Literal

from psycopg import AsyncConnection
from pydantic import BaseModel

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
