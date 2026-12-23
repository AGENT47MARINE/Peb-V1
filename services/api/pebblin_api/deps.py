"""What routes depend on: a database connection, the signed-in user and the clock."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from psycopg import AsyncConnection
from psycopg.rows import class_row

_bearer = HTTPBearer(auto_error=False)  # auto_error would not answer every case with 401


def utcnow() -> datetime:
    """The API's clock. Tests stop it by replacing this function."""
    return datetime.now(UTC)


async def get_conn(request: Request) -> AsyncIterator[AsyncConnection]:
    """A pooled connection: committed if the route returns, rolled back if it raises."""
    async with request.app.state.pool.connection() as conn:
        yield conn


# scope="function" commits before the response is sent, so a client can use what it
# was just given. It also keeps a streaming response from holding a connection.
Conn = Annotated[AsyncConnection, Depends(get_conn, scope="function")]


@dataclass
class User:
    id: int
    username: str


async def current_user(
    conn: Conn,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> User:
    """The owner of a valid, unexpired session, else 401."""
    user = None
    if credentials:
        async with conn.cursor(row_factory=class_row(User)) as cur:
            await cur.execute(
                "SELECT u.id, u.username FROM sessions s JOIN users u ON u.id = s.user_id "
                "WHERE s.token = %s AND s.expires_at > %s",
                (credentials.credentials, utcnow()),
            )
            user = await cur.fetchone()
    if user is None:
        raise HTTPException(401, "Sign in again", headers={"WWW-Authenticate": "Bearer"})
    return user


CurrentUser = Annotated[User, Depends(current_user)]


async def consented_user(conn: Conn, user: CurrentUser) -> User:
    """The signed-in user once they have set their consents, else 409."""
    # The column defaults cannot show this, but only saving consents writes the jsonb key.
    cur = await conn.execute(
        "SELECT consents ? 'photo_analysis' FROM users WHERE id = %s", (user.id,)
    )
    (consented,) = await cur.fetchone()
    if not consented:
        raise HTTPException(409, "Set your consents first")
    return user


ConsentedUser = Annotated[User, Depends(consented_user)]
"""For every onboarding route except consents."""

# Mobile's ONBOARDING_STEPS, in order.
ONBOARDING_STEPS = (
    "consents",
    "basics",
    "location",
    "profile-photos",
    "interest-photos",
    "prompts",
    "quickfire",
    "dealbreakers",
    "share",
    "practice",
    "date-card",
)


async def advance_onboarding(conn: AsyncConnection, user_id: int, step: str) -> None:
    """Record `step` as done. `users.onboarding_step` is the furthest step done."""
    earlier = list(ONBOARDING_STEPS[: ONBOARDING_STEPS.index(step)])
    await conn.execute(
        "UPDATE users SET onboarding_step = %s "
        "WHERE id = %s AND (onboarding_step IS NULL OR onboarding_step = ANY(%s))",
        (step, user_id, earlier),
    )
