"""The practice date: choose an AI persona, watch the agents' date, then say where your own
agent did not sound like you. Corrections are chips only, never free text."""

from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict, Field

from pebblin_api.deps import Conn, CurrentUser
from pebblin_core.dates.runner import start_date
from pebblin_core.geo import distance_band
from pebblin_core.persona import build
from pebblin_core.persona.refresh import request_style_notes
from pebblin_core.persona.style_notes import delete_style_note

PERSONAS_OFFERED = 3

router = APIRouter()


class Persona(BaseModel):
    id: int
    first_name: str
    age: int
    distance_band: str
    is_synthetic: bool
    """The app shows the "AI persona" badge."""
    avatar_seed: str | None


# AI personas of a gender and age the user asks for, and not blocked either way.
_SUITED = """
SELECT c.id, c.first_name, c.birth_date, c.is_synthetic, c.avatar_seed,
       coalesce(ST_Distance(me.geo, c.geo) / 1000, 0) AS km
FROM users me JOIN users c ON c.id <> me.id
WHERE me.id = %(user)s
  AND c.is_synthetic AND c.first_name IS NOT NULL
  AND c.gender = ANY(me.interested_in)
  AND (%(today)s - to_char(c.birth_date, 'YYYYMMDD')::int) / 10000
      BETWEEN me.age_min AND me.age_max
  AND NOT EXISTS (SELECT 1 FROM blocks b
                  WHERE (b.blocker_id, b.blocked_id) IN ((me.id, c.id), (c.id, me.id)))
  AND (%(persona)s::bigint IS NULL OR c.id = %(persona)s)
ORDER BY ST_Distance(me.geo, c.geo), c.id
LIMIT %(limit)s
"""


async def _suited(conn: AsyncConnection, user_id: int, persona_id: int | None = None) -> list[dict]:
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        _SUITED,
        {
            "user": user_id,
            "persona": persona_id,
            "today": int(build.today().strftime("%Y%m%d")),
            "limit": PERSONAS_OFFERED,
        },
    )
    return await cur.fetchall()


@router.get("/practice/personas")
async def personas(user: CurrentUser, conn: Conn) -> list[Persona]:
    return [
        Persona(
            id=row["id"],
            first_name=row["first_name"],
            age=build.age_on(row["birth_date"], build.today()),
            distance_band=distance_band(row["km"]),
            is_synthetic=row["is_synthetic"],
            avatar_seed=row["avatar_seed"],
        )
        for row in await _suited(conn, user.id)
    ]


class NewPractice(BaseModel):
    persona_id: int


class Practice(BaseModel):
    date_id: int


@router.post("/practice")
async def start_practice(body: NewPractice, user: CurrentUser, conn: Conn) -> Practice:
    # The lock makes a user's starts take turns, so a double tap finds the first one's date.
    cur = await conn.execute(
        "SELECT ai_mode, birth_date FROM users WHERE id = %s FOR NO KEY UPDATE", (user.id,)
    )
    ai_mode, birth_date = await cur.fetchone()
    if ai_mode == "off":
        raise HTTPException(409, "AI dates are turned off")
    if birth_date is None:  # a date card cannot be built without it
        raise HTTPException(409, "Finish your profile first")
    if not await _suited(conn, user.id, body.persona_id):
        raise HTTPException(404, "No such persona")
    cur = await conn.execute(
        "SELECT id FROM dates WHERE kind = 'practice' AND user_a = %s AND user_b = %s "
        "AND status IN ('queued', 'running') ORDER BY id DESC LIMIT 1",
        (user.id, body.persona_id),
    )
    if live := await cur.fetchone():
        (date_id,) = live
    else:
        # The user is side "a": readiness looks for their practice date there.
        date_id = await start_date(conn, "practice", user.id, body.persona_id)
    # The step is done when the date is (`GET /me`), so quitting now resumes on it.
    return Practice(date_id=date_id)


MAX_CORRECTIONS = 64
"""Corrections one request may send (final review C minor)."""


class Correction(BaseModel):
    # No free text, so nothing can be injected. Frozen, so repeats can be told apart.
    model_config = ConfigDict(extra="forbid", frozen=True)

    turn_idx: int
    reason: Literal[
        "too_formal", "too_keen", "too_jokey", "never_bring_up", "wrong_fact", "not_me", "so_me"
    ]


@router.post("/practice/{date_id}/corrections", status_code=202)
async def correct(
    date_id: int,
    body: Annotated[list[Correction], Field(max_length=MAX_CORRECTIONS)],
    user: CurrentUser,
    conn: Conn,
) -> None:
    body = list(dict.fromkeys(body))  # a repeat inside one request is one correction
    cur = await conn.execute(
        "SELECT 1 FROM dates WHERE id = %s AND kind = 'practice' AND user_a = %s", (date_id, user.id)
    )
    if await cur.fetchone() is None:
        raise HTTPException(404, "Date not found")
    # Corrections of one user take turns, so their ids follow the order they commit in.
    await conn.execute("SELECT 1 FROM users WHERE id = %s FOR NO KEY UPDATE", (user.id,))
    cur = await conn.execute(
        "SELECT idx FROM date_turns WHERE date_id = %s AND speaker = 'a'", (date_id,)
    )
    own = {idx for (idx,) in await cur.fetchall()}
    if not all(c.turn_idx in own for c in body):
        raise HTTPException(422, "You can only correct your own agent's lines")
    for c in body:
        await conn.execute(
            "INSERT INTO agent_corrections (user_id, date_id, turn_idx, reason) "
            "SELECT %(user)s, %(date)s, %(idx)s, %(reason)s WHERE NOT EXISTS "
            "(SELECT 1 FROM agent_corrections WHERE user_id = %(user)s AND date_id = %(date)s "
            "AND turn_idx = %(idx)s AND reason = %(reason)s)",
            {"user": user.id, "date": date_id, "idx": c.turn_idx, "reason": c.reason},
        )
        if c.reason == "wrong_fact":
            await conn.execute(
                "UPDATE date_turns SET flagged_invented = true WHERE date_id = %s AND idx = %s",
                (date_id, c.turn_idx),
            )
    if body:
        await request_style_notes(conn, user.id)


@router.delete("/me/style-notes/{i}", status_code=204)
async def delete_note(i: int, user: CurrentUser, conn: Conn) -> None:
    """`i` is the note's place in the date card's `style_notes`."""
    if not await delete_style_note(conn, user.id, i):
        raise HTTPException(404, "No such style note")
