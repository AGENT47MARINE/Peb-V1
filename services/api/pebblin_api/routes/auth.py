"""Sign-up and sign-in with a username and PIN. PINs are never logged."""

import asyncio
import math
import re
import secrets
from datetime import datetime, timedelta
from typing import Annotated

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from psycopg import AsyncConnection
from pydantic import BaseModel, StringConstraints

from pebblin_api import deps
from pebblin_api.deps import Conn

PIN_PATTERN = r"^[0-9]{4,6}$"  # not \d, which also matches other scripts' digits
MAX_WRONG_PINS = 5
LOCK = timedelta(minutes=15)  # both the window the wrong PINs fall in and the lock
SESSION_LIFETIME = timedelta(days=7)

_hasher = PasswordHasher()  # argon2id

router = APIRouter(prefix="/auth")


class Credentials(BaseModel):
    # Any Unicode, except the NUL that Postgres cannot store.
    username: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=32, pattern=r"^[^\x00]*$"
        ),
    ]
    pin: Annotated[str, StringConstraints(pattern=PIN_PATTERN)]


class Session(BaseModel):
    token: str


class Locked(BaseModel):
    retry_after_s: int


def valid_pin(pin: str) -> bool:
    return re.fullmatch(PIN_PATTERN, pin) is not None


def hash_pin(pin: str) -> str:
    return _hasher.hash(pin)


def _pin_matches(pin_hash: str, pin: str) -> bool:
    try:
        return _hasher.verify(pin_hash, pin)
    except (VerificationError, InvalidHashError):  # synthetic users have no real hash
        return False


async def _new_session(conn: AsyncConnection, user_id: int) -> Session:
    token = secrets.token_urlsafe(32)
    await conn.execute(
        "INSERT INTO sessions (token, user_id, expires_at) VALUES (%s, %s, %s)",
        (token, user_id, deps.utcnow() + SESSION_LIFETIME),
    )
    return Session(token=token)


async def _locked_until(conn: AsyncConnection, user_id: int, now: datetime) -> datetime | None:
    """When the account unlocks, or None if it is not locked."""
    cur = await conn.execute(
        "SELECT at FROM pin_attempts WHERE user_id = %s ORDER BY at DESC LIMIT %s",
        (user_id, MAX_WRONG_PINS),
    )
    latest = [at for (at,) in await cur.fetchall()]
    if len(latest) < MAX_WRONG_PINS or latest[0] - latest[-1] >= LOCK:
        return None
    until = latest[0] + LOCK
    return until if now < until else None


@router.post("/signup", status_code=201)
async def signup(body: Credentials, conn: Conn) -> Session:
    pin_hash = await asyncio.to_thread(hash_pin, body.pin)
    cur = await conn.execute(
        "INSERT INTO users (username, pin_hash) VALUES (%s, %s) "
        "ON CONFLICT (username) DO NOTHING RETURNING id",
        (body.username, pin_hash),
    )
    row = await cur.fetchone()
    if row is None:
        raise HTTPException(409, "That username is taken")
    return await _new_session(conn, row[0])


@router.post("/login", response_model=Session, responses={423: {"model": Locked}})
async def login(body: Credentials, conn: Conn):
    wrong = HTTPException(401, "Wrong username or PIN")
    # One transaction, committed before any 401, so the wrong attempt is kept.
    async with conn.transaction():
        cur = await conn.execute(
            # The row lock makes parallel guesses take turns, so none can slip past the limit.
            "SELECT id, pin_hash FROM users WHERE username = %s FOR NO KEY UPDATE",
            (body.username,),
        )
        row = await cur.fetchone()
        if row is None:
            raise wrong
        user_id, pin_hash = row
        now = deps.utcnow()
        until = await _locked_until(conn, user_id, now)
        if until:
            retry_after_s = math.ceil((until - now).total_seconds())
            return JSONResponse({"retry_after_s": retry_after_s}, status_code=423)
        if await asyncio.to_thread(_pin_matches, pin_hash, body.pin):
            await conn.execute("DELETE FROM pin_attempts WHERE user_id = %s", (user_id,))
            return await _new_session(conn, user_id)
        await conn.execute(
            "INSERT INTO pin_attempts (user_id, at) VALUES (%s, %s)", (user_id, now)
        )
    raise wrong
