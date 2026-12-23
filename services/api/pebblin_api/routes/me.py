"""The signed-in user's own account. Coordinates are never logged."""

import re
from datetime import date, datetime, timedelta
from typing import Annotated, Literal, get_args

from fastapi import APIRouter, HTTPException, Request
from psycopg.rows import class_row
from psycopg.types.json import Jsonb
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from pebblin_api import deps
from pebblin_api.deps import Conn, ConsentedUser, CurrentUser
from pebblin_core.geo import City, load_cities, snap
from pebblin_core.matching.modes import Consents, on_consent_change

LOCATION_CHANGES = 2  # in any LOCATION_WINDOW, outside dev mode
LOCATION_WINDOW = timedelta(hours=24)

router = APIRouter(prefix="/me")
cities_router = APIRouter()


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


@router.put("/consents")
async def put_consents(body: Consents, user: CurrentUser, conn: Conn) -> Consents:
    if body.ai_mode == "off":
        body = body.model_copy(update={"watch_together": False})
    # The row lock makes concurrent saves take turns, so handlers see every change.
    cur = await conn.execute(
        "SELECT consents, ai_mode, watch_together FROM users WHERE id = %s FOR NO KEY UPDATE",
        (user.id,),
    )
    consents, ai_mode, watch_together = await cur.fetchone()
    old = Consents(
        photo_analysis=consents.get("photo_analysis", False),
        ai_mode=ai_mode,
        watch_together=watch_together,
    )
    await conn.execute(
        "UPDATE users SET consents = consents || %s, ai_mode = %s, watch_together = %s "
        "WHERE id = %s",
        (
            Jsonb({"photo_analysis": body.photo_analysis}),
            body.ai_mode,
            body.watch_together,
            user.id,
        ),
    )
    await deps.advance_onboarding(conn, user.id, "consents")
    if body != old:
        await on_consent_change(conn, user.id, old, body)
    return body


Gender = Literal["woman", "man", "nonbinary"]


def _iso_date(value):
    """Only `YYYY-MM-DD`: pydantic alone would also take timestamps and midnight datetimes."""
    if not (isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value)):
        raise ValueError("expected YYYY-MM-DD")
    return value


def _age(born: date, today: date) -> int:
    """Whole years. Someone born on 29 February has their birthday on 1 March in other years."""
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


class Basics(BaseModel):
    first_name: Annotated[
        str,
        # Any Unicode, except the NUL that Postgres cannot store.
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=30, pattern=r"^[^\x00]*$"
        ),
    ]
    birth_date: Annotated[date, BeforeValidator(_iso_date), Field(ge=date(1900, 1, 1))]
    gender: Gender
    interested_in: Annotated[set[Gender], Field(min_length=1)]
    age_min: Annotated[int, Field(ge=18, le=99)]
    age_max: Annotated[int, Field(ge=18, le=99)]
    max_km: Annotated[int, Field(ge=1, le=100)]

    @model_validator(mode="after")
    def _age_range(self):
        if self.age_min > self.age_max:
            raise ValueError("age_min is above age_max")
        return self


@router.put("/basics", status_code=204)
async def put_basics(body: Basics, user: ConsentedUser, conn: Conn) -> None:
    if _age(body.birth_date, deps.utcnow().date()) < 18:
        raise HTTPException(422, "You must be 18 or older")
    await conn.execute(
        "UPDATE users SET first_name = %s, birth_date = %s, gender = %s, interested_in = %s, "
        "age_min = %s, age_max = %s, max_km = %s WHERE id = %s",
        (
            body.first_name,
            body.birth_date,
            body.gender,
            [g for g in get_args(Gender) if g in body.interested_in],
            body.age_min,
            body.age_max,
            body.max_km,
            user.id,
        ),
    )
    await deps.advance_onboarding(conn, user.id, "basics")


class GpsLocation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lat: Annotated[float, Field(ge=-90, le=90)]
    lon: Annotated[float, Field(ge=-180, le=180)]


class CityLocation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    city_id: str


@router.put("/location", status_code=204)
async def put_location(
    body: GpsLocation | CityLocation, user: ConsentedUser, conn: Conn, request: Request
) -> None:
    settings = request.app.state.settings
    if isinstance(body, CityLocation):
        place = load_cities().get(body.city_id)
        if place is None:
            raise HTTPException(422, "Unknown city")
    else:
        place = body
    snapped = snap(place.lat, place.lon, settings.h3_resolution)

    # The row lock stops parallel requests from all passing the limit.
    cur = await conn.execute(
        "SELECT h3_cell, location_changes FROM users WHERE id = %s FOR NO KEY UPDATE",
        (user.id,),
    )
    cell, changes = await cur.fetchone()
    if snapped.h3_cell != cell:  # sending the same place again changes nothing
        now = deps.utcnow()
        recent = [at for at in changes if now - datetime.fromisoformat(at) < LOCATION_WINDOW]
        if len(recent) >= LOCATION_CHANGES and not settings.dev_mode:
            raise HTTPException(429, "You can change your location twice a day")
        await conn.execute(
            "UPDATE users SET h3_cell = %s, "
            "geo = ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, location_changes = %s "
            "WHERE id = %s",
            (
                snapped.h3_cell,
                snapped.lon,
                snapped.lat,
                Jsonb([*recent, now.isoformat()]),
                user.id,
            ),
        )
    await deps.advance_onboarding(conn, user.id, "location")


@cities_router.get("/cities")
async def cities(user: CurrentUser) -> list[City]:
    return list(load_cities().values())
