"""Reports and blocks, on every chat and profile.

Every AI-written line can be reported as what it is: a persona's reply (`persona_reply`, a
message id), a date turn (`turn`, the turn row's id), a trailer (`trailer`, its id) or a
premiere's recap (`recap`, the premiere's date id). The app labels these "Report this AI
message". A reason is stored, never logged.
"""

from typing import Annotated

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, StringConstraints

from pebblin_api.deps import Conn, CurrentUser
from pebblin_core.matching.intents import ReportKind, block, report

router = APIRouter()

MAX_BIGINT = 2**63 - 1


class NewReport(BaseModel):
    target_kind: ReportKind
    target_id: Annotated[int, Field(ge=1, le=MAX_BIGINT)]
    reason: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=500, pattern=r"^[^\x00]*$"
        ),
    ]


class Reported(BaseModel):
    id: int


@router.post("/reports", status_code=201)
async def post_report(body: NewReport, user: CurrentUser, conn: Conn) -> Reported:
    """404 for anything the caller was never shown."""
    try:
        report_id = await report(conn, user.id, body.target_kind, body.target_id, body.reason)
    except LookupError:
        raise HTTPException(404, "Nothing to report there") from None
    return Reported(id=report_id)


@router.post("/users/{user_id}/block", status_code=204)
async def block_user(user_id: int, user: CurrentUser, conn: Conn) -> None:
    """Open to any signed-in user (A25): anyone may block anyone, from a chat or a profile.
    It works both ways, and nobody is told."""
    if user_id == user.id:
        raise HTTPException(422, "You can't block yourself")
    cur = await conn.execute("SELECT 1 FROM users WHERE id = %s", (user_id,))
    if await cur.fetchone() is None:
        raise HTTPException(404, "No such user")
    await block(conn, user.id, user_id)
