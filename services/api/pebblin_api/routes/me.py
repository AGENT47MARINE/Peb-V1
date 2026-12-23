"""The signed-in user's own account."""

from fastapi import APIRouter
from psycopg.rows import class_row
from pydantic import BaseModel

from pebblin_api import deps
from pebblin_api.deps import Conn, CurrentUser

router = APIRouter(prefix="/me")


class Me(BaseModel):
    id: int
    username: str
    first_name: str | None
    ai_mode: str
    watch_together: bool
    onboarding_step: str | None
    onboarding_complete: bool


@router.get("")
async def me(user: CurrentUser, conn: Conn) -> Me:
    async with conn.cursor(row_factory=class_row(Me)) as cur:
        await cur.execute(
            "SELECT id, username, first_name, ai_mode, watch_together, onboarding_step, "
            "onboarding_complete FROM users WHERE id = %s",
            (user.id,),
        )
        return await cur.fetchone()


@router.post("/heartbeat", status_code=204)
async def heartbeat(user: CurrentUser, conn: Conn) -> None:
    await conn.execute("UPDATE users SET last_seen = %s WHERE id = %s", (deps.utcnow(), user.id))
