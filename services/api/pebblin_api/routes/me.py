"""The signed-in user's own account. Coordinates are never logged."""

import re
from datetime import date, datetime, timedelta
from typing import Annotated, Literal, get_args

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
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
from pebblin_api.deps import BriefConsentedUser, Conn, ConsentedUser, CurrentUser, connection
from pebblin_api.entry_guards import EntryGuards, get_guards
from pebblin_core.geo import City, load_cities, snap
from pebblin_core.guards.entry import contact_refusal, removal_notice
from pebblin_core.guards.pii import CONTACT_KINDS, PiiSpan
from pebblin_core.jobs import Priority, enqueue
from pebblin_core.matching.modes import Consents, on_consent_change
from pebblin_core.persona.build import Readiness, age_on, readiness
from pebblin_core.persona.card import DateCard
from pebblin_core.persona.refresh import (
    profile_changed,
    request_card_build,
    request_vectors_refresh,
)
from pebblin_core.persona.store import (
    Choice,
    Pair,
    add_never_share,
    load_pet_peeves,
    load_prompts,
    load_quickfire,
    set_field,
    unlist_first_name,
)
from pebblin_core.taxonomy import Tag, load_taxonomy

LOCATION_CHANGES = 2  # in any LOCATION_WINDOW, outside dev mode
LOCATION_WINDOW = timedelta(hours=24)

router = APIRouter(prefix="/me")
cities_router = APIRouter()


class PracticePersona(BaseModel):
    """Who a running practice date is with: what the app shows beside their lines."""

    id: int
    first_name: str
    is_synthetic: bool
    """The app shows the "AI persona" badge."""
    avatar_seed: str | None


class Me(BaseModel):
    id: int
    username: str
    first_name: str | None
    ai_mode: str
    watch_together: bool
    photo_analysis: bool
    onboarding_step: str | None
    onboarding_complete: bool
    practice_date_id: int | None
    """Their practice date while it is queued or running, for the app to go back to."""
    practice_persona: PracticePersona | None
    """The AI persona of that date."""


@router.get("")
async def me(user: CurrentUser, conn: Conn) -> Me:
    """Also records the practice step once a practice date of theirs is done: here, as the
    worker that ends the date knows nothing of onboarding, and the app resumes from here."""
    cur = await conn.execute(
        "SELECT 1 FROM dates WHERE kind = 'practice' AND user_a = %s AND status = 'done' LIMIT 1",
        (user.id,),
    )
    if await cur.fetchone() is not None:
        await deps.advance_onboarding(conn, user.id, "practice")  # never back, never twice
    async with conn.cursor(row_factory=class_row(Me)) as cur:
        await cur.execute(
            "WITH live AS (SELECT d.id, d.user_b FROM dates d WHERE d.kind = 'practice' "
            "AND d.user_a = %(user)s AND d.status IN ('queued', 'running') "
            "ORDER BY d.id DESC LIMIT 1) "
            "SELECT id, username, first_name, ai_mode, watch_together, "
            "coalesce((consents->>'photo_analysis')::boolean, false) AS photo_analysis, "
            "onboarding_step, onboarding_complete, "
            "(SELECT live.id FROM live) AS practice_date_id, "
            "(SELECT jsonb_build_object('id', p.id, 'first_name', p.first_name, "
            "'is_synthetic', p.is_synthetic, 'avatar_seed', p.avatar_seed) "
            "FROM live JOIN users p ON p.id = live.user_b WHERE p.first_name IS NOT NULL) "
            "AS practice_persona FROM users WHERE id = %(user)s",
            {"user": user.id},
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


Guards = Annotated[EntryGuards, Depends(get_guards)]


class Saved(BaseModel):
    removed_notice: list[str]


class EntryRejected(Exception):
    """A text `check_entry` refused. The app answers 422 `{field, message}`."""

    def __init__(self, field: str, message: str):
        self.field, self.message = field, message


_REJECTIONS = {
    "instruction": "Describe yourself; don't give your agent instructions",
    "abuse": "Let's keep it kind",
}


class Checked:
    """Fields that passed the entry checks, and what was cut out of them."""

    def __init__(self, clean: dict[str, str], removed: list):
        self.clean, self.removed = clean, removed

    async def save_removed(self, conn, user_id: int) -> Saved:
        """Add what was cut out to the user's never-share list."""
        await add_never_share(conn, user_id, self.removed)
        return Saved(removed_notice=removal_notice(self.removed))


async def _check_texts(guards: EntryGuards, texts: dict[str, str]) -> Checked:
    """The clean text of each field. One refused field refuses them all. Every caller saves
    a profile answer, so the profile patterns apply (directives and role-play, A-I9).

    The routes that call this hold no pooled connection while it runs (final review
    C-I2): they read the session on a connection given back at once (`BriefConsentedUser`)
    and take another for their writes once the checks are done.
    """
    clean, removed = {}, []
    for field, result in zip(texts, await guards.check(list(texts.values()), kind="profile")):
        if result.rejected:
            raise EntryRejected(field, _REJECTIONS[result.rejected])
        if result.removed and not any(c.isalnum() for c in result.clean):
            if any(s.kind in CONTACT_KINDS for s in result.removed):
                raise EntryRejected(field, contact_refusal(texts[field], result.removed))
            raise EntryRejected(field, ". ".join(removal_notice(result.removed, refused=True)))
        clean[field] = result.clean
        removed += result.removed
    return Checked(clean, removed)


_JUST_THE_NAME = "Type just your first name."
_INTRODUCTION = re.compile(
    r"\b(?:call me|i'm|i am|my name is|this is|naam|with)\b", re.IGNORECASE
)

# Common first names the abuse model scores 0.4 to 0.99 on their own: it reads "shit" in
# "Rakshit". It scores real insults no differently, so they are named here, and the checks
# see another name in their place. Found by scoring some 470 Indian first names.
_NOT_ABUSE = re.compile(
    r"\b(?:prashanth?|vasant|hemant|parag|raman|naman|mayank|shashank|shubhra|shital(?:ben)?"
    r"|kshitija?|(?:a|i|la|ak|lak|rak|dik|ni|ri)shit)\b",
    re.IGNORECASE,
)


def _covers(span: PiiSpan, text: str) -> bool:
    return not any(c.isalnum() for c in text[: span.start] + text[span.end :])


async def _check_first_name(guards: EntryGuards, typed: str) -> str:
    """The first name as typed, bar its spacing. Nothing is picked out of a longer text,
    which could put a surname on the card: an introduction, a contact, or a name or
    employer beside other words is refused instead. The models may find a part of a name
    as well as the whole; the whole decides, and an emoji or a full stop is no other word."""
    name = " ".join(typed.split())
    checked = _NOT_ABUSE.sub("Ravi", name)
    [result] = await guards.check([checked], kind="profile")
    if result.rejected:
        raise EntryRejected("first_name", _REJECTIONS[result.rejected])
    names = [s for s in result.found if s.kind not in CONTACT_KINDS]
    if (
        len(names) < len(result.found)
        or _INTRODUCTION.search(checked.replace("\u2019", "'"))
        or (names and not any(_covers(s, checked) for s in names))
    ):
        raise EntryRejected("first_name", _JUST_THE_NAME)
    return name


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


@router.put("/basics")
async def put_basics(
    body: Basics, user: BriefConsentedUser, guards: Guards, request: Request
) -> Saved:
    if age_on(body.birth_date, deps.utcnow().date()) < 18:
        raise HTTPException(422, "You must be 18 or older")
    first_name = await _check_first_name(guards, body.first_name)
    async with connection(request) as conn:
        await unlist_first_name(conn, user.id, first_name)
        await conn.execute(
            "UPDATE users SET first_name = %s, birth_date = %s, gender = %s, "
            "interested_in = %s, age_min = %s, age_max = %s, max_km = %s WHERE id = %s",
            (
                first_name,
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
        await profile_changed(conn, user.id)
    return Saved(removed_notice=[])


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
        await profile_changed(conn, user.id)  # the card names the region
    await deps.advance_onboarding(conn, user.id, "location")


@cities_router.get("/cities")
async def cities(user: CurrentUser) -> list[City]:
    return list(load_cities().values())


# Profile answers. Each save replaces the whole answer and keeps the earlier version.


def _text(max_length: int):
    """Free text, as it will be checked. Postgres cannot store the NUL."""
    return StringConstraints(
        strip_whitespace=True, min_length=1, max_length=max_length, pattern=r"^[^\x00]*$"
    )


def _known_and_distinct(ids: list[str], bank: dict) -> None:
    if len(set(ids)) != len(ids) or not set(ids) <= bank.keys():
        raise HTTPException(422, "Unknown or repeated id")


async def _save(conn, user_id: int, path: str, value, step: str | None = None) -> None:
    await set_field(conn, user_id, path, value, "user")
    if step:
        await deps.advance_onboarding(conn, user_id, step)
    await profile_changed(conn, user_id)


class PromptAnswer(BaseModel):
    prompt_id: str
    answer: Annotated[str, _text(300)]


@router.put("/prompts")
async def put_prompts(
    body: Annotated[list[PromptAnswer], Field(min_length=3, max_length=8)],
    user: BriefConsentedUser,
    guards: Guards,
    request: Request,
) -> Saved:
    ids = [a.prompt_id for a in body]
    _known_and_distinct(ids, load_prompts())
    texts = {f"prompts.{a.prompt_id}": a.answer for a in body}
    checked = await _check_texts(guards, texts)
    answers = [{"prompt_id": i, "answer": checked.clean[f"prompts.{i}"]} for i in ids]
    async with connection(request) as conn:
        saved = await checked.save_removed(conn, user.id)
        await _save(conn, user.id, "prompts", answers, "prompts")
    return saved


class QuickfireAnswer(BaseModel):
    pair_id: str
    choice: Literal["left", "right"]


@router.put("/quickfire", status_code=204)
async def put_quickfire(
    body: Annotated[list[QuickfireAnswer], Field(min_length=15, max_length=15)],
    user: ConsentedUser,
    conn: Conn,
) -> None:
    _known_and_distinct([a.pair_id for a in body], load_quickfire())
    await _save(conn, user.id, "quickfire", [a.model_dump() for a in body], "quickfire")


@router.put("/pet-peeves", status_code=204)
async def put_pet_peeves(
    body: Annotated[list[str], Field(min_length=3, max_length=3)],
    user: ConsentedUser,
    conn: Conn,
) -> None:
    _known_and_distinct(body, load_pet_peeves())
    await _save(conn, user.id, "pet_peeves", body)


@router.put("/hot-takes")
async def put_hot_takes(
    body: Annotated[list[Annotated[str, _text(120)]], Field(max_length=2)],
    user: BriefConsentedUser,
    guards: Guards,
    request: Request,
) -> Saved:
    texts = {f"hot_takes.{i}": take for i, take in enumerate(body)}
    checked = await _check_texts(guards, texts)
    async with connection(request) as conn:
        saved = await checked.save_removed(conn, user.id)
        await _save(conn, user.id, "hot_takes", list(checked.clean.values()))
    return saved


class Dealbreakers(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kids: Literal["want", "dont_want", "open"]
    smoking: Literal["yes", "no", "sometimes"]
    intent: Literal["long_term", "casual", "figuring_out"]


@router.put("/dealbreakers", status_code=204)
async def put_dealbreakers(body: Dealbreakers, user: ConsentedUser, conn: Conn) -> None:
    await _save(conn, user.id, "dealbreakers", body.model_dump(), "dealbreakers")


class Topic(BaseModel):
    model_config = ConfigDict(extra="forbid")

    on: bool
    # May be blank, which means no line.
    line: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=120, pattern=r"^[^\x00]*$")
    ] | None


class Share(BaseModel):
    """What the agent may talk about. There is no religion topic, and no other key is taken."""

    model_config = ConfigDict(extra="forbid")

    work: Topic
    family: Topic
    past_relationships: Topic


@router.put("/share")
async def put_share(
    body: Share, user: BriefConsentedUser, guards: Guards, request: Request
) -> Saved:
    topics = body.model_dump()
    texts = {f"share.{name}.line": t["line"] for name, t in topics.items() if t["line"]}
    checked = await _check_texts(guards, texts)
    for name, topic in topics.items():
        topic["line"] = checked.clean.get(f"share.{name}.line")
    async with connection(request) as conn:
        saved = await checked.save_removed(conn, user.id)
        await _save(conn, user.id, "topics", topics, "share")
    return saved


# The fixed banks to choose from, served beside the cities.


@cities_router.get("/prompts")
async def prompts(user: CurrentUser) -> list[Choice]:
    return list(load_prompts().values())


@cities_router.get("/quickfire")
async def quickfire(user: CurrentUser) -> list[Pair]:
    return list(load_quickfire().values())


@cities_router.get("/pet-peeves")
async def pet_peeves(user: CurrentUser) -> list[Choice]:
    return list(load_pet_peeves().values())


# Interest tags. A user sees one chip per tag, however many photos showed it.


class MyTag(BaseModel):
    id: int
    tag_id: str
    label: str
    category: str
    status: Literal["suggested", "accepted", "rejected"]


async def _my_tags(conn: Conn, user_id: int) -> list[MyTag]:
    # A tag added by hand speaks for its chip: it outlives the photos.
    cur = await conn.execute(
        "SELECT DISTINCT ON (tag_id) id, tag_id, status FROM photo_tags WHERE user_id = %s "
        "ORDER BY tag_id, source <> 'manual', id",
        (user_id,),
    )
    taxonomy = load_taxonomy()
    return [
        MyTag(
            id=row_id,
            tag_id=tag_id,
            label=taxonomy[tag_id].label,
            category=taxonomy[tag_id].category,
            status=status,
        )
        for row_id, tag_id, status in await cur.fetchall()
        if tag_id in taxonomy
    ]


async def _lock_tags(conn: Conn, user_id: int) -> None:
    """Tag writes, tagging and consent changes take turns for one user."""
    await conn.execute("SELECT 1 FROM users WHERE id = %s FOR NO KEY UPDATE", (user_id,))


@cities_router.get("/taxonomy")
async def taxonomy(user: CurrentUser) -> list[Tag]:
    return list(load_taxonomy().values())


@router.get("/tags")
async def get_tags(user: CurrentUser, conn: Conn) -> list[MyTag]:
    return await _my_tags(conn, user.id)


class TagReview(BaseModel):
    status: Literal["accepted", "rejected"]


# CurrentUser: it only ever touches the caller's own rows.
@router.patch("/tags/{photo_tag_id}")
async def review_tag(photo_tag_id: int, body: TagReview, user: CurrentUser, conn: Conn) -> MyTag:
    await _lock_tags(conn, user.id)
    cur = await conn.execute(
        "UPDATE photo_tags SET status = %s WHERE user_id = %s AND tag_id = "
        "(SELECT tag_id FROM photo_tags WHERE id = %s AND user_id = %s) RETURNING tag_id",
        (body.status, user.id, photo_tag_id, user.id),
    )
    row = await cur.fetchone()
    if row is None:
        raise HTTPException(404, "No such tag")
    await profile_changed(conn, user.id)
    return next(tag for tag in await _my_tags(conn, user.id) if tag.tag_id == row[0])


class NewTag(BaseModel):
    tag_id: str


@router.post("/tags", status_code=201)
async def add_tag(body: NewTag, user: ConsentedUser, conn: Conn) -> MyTag:
    if body.tag_id not in load_taxonomy():
        raise HTTPException(422, "Unknown tag")
    await _lock_tags(conn, user.id)
    await conn.execute(
        "UPDATE photo_tags SET status = 'accepted' WHERE user_id = %s AND tag_id = %s",
        (user.id, body.tag_id),
    )
    await conn.execute(
        "INSERT INTO photo_tags (user_id, tag_id, status, source) "
        "SELECT %(user)s, %(tag)s, 'accepted', 'manual' WHERE NOT EXISTS "
        "(SELECT 1 FROM photo_tags WHERE user_id = %(user)s AND tag_id = %(tag)s "
        "AND source = 'manual')",
        {"user": user.id, "tag": body.tag_id},
    )
    await profile_changed(conn, user.id)
    return next(tag for tag in await _my_tags(conn, user.id) if tag.tag_id == body.tag_id)


# The date card. The worker builds it, because that takes a language model.


@router.get("/readiness")
async def get_readiness(user: CurrentUser, conn: Conn) -> Readiness:
    return await readiness(conn, user.id)


class CardBuild(BaseModel):
    provisional: bool


@router.post("/date-card/build", status_code=202)
async def build_card(body: CardBuild, user: ConsentedUser, conn: Conn) -> None:
    """409 before the basics are saved: the job would only die on them, after a 202."""
    if "basics" in (await readiness(conn, user.id)).missing:
        raise HTTPException(409, "Finish your basics first")
    await request_card_build(conn, user.id, provisional=body.provisional)


class CardFailed(BaseModel):
    detail: str = "We couldn't write your date card. Try again."
    state: Literal["failed"] = "failed"


LATEST_CARD = """
WITH builds AS (SELECT id, status, updated_at FROM jobs
                WHERE kind = 'card.build' AND payload->>'user_id' = %(user)s::text),
     latest AS (SELECT card, created_at FROM date_cards WHERE user_id = %(user)s
                ORDER BY version DESC LIMIT 1)
SELECT (SELECT card FROM latest),
       EXISTS (SELECT 1 FROM builds WHERE status IN ('queued', 'running')),
       (SELECT status = 'dead' AND NOT EXISTS (SELECT 1 FROM latest
               WHERE latest.created_at > builds.updated_at)
        FROM builds ORDER BY id DESC LIMIT 1)
"""
"""(the newest card, whether a build is on its way, whether the newest build died with no card
since). A dead job's `updated_at` is when it died. `jobs_card_builds` serves `builds`."""


@router.get("/date-card", response_model=DateCard, responses={409: {"model": CardFailed}})
async def get_card(user: CurrentUser, conn: Conn) -> DateCard | JSONResponse:
    """404 while a build is waiting or running, so a card about to be replaced is not shown.
    409 when the newest build died and no card has been written since: waiting would not
    help, asking for a new build would."""
    cur = await conn.execute(LATEST_CARD, {"user": user.id})
    card, building, failed = await cur.fetchone()
    if failed and not building:
        return JSONResponse(CardFailed().model_dump(), status_code=409)
    if card is None or building:
        raise HTTPException(404, "Your date card is not ready yet")
    return DateCard.model_validate(card)


@router.post("/date-card/confirm", status_code=204)
async def confirm_card(user: ConsentedUser, conn: Conn) -> None:
    if not (await readiness(conn, user.id)).ready:
        raise HTTPException(409, "Finish your profile first")
    await conn.execute("UPDATE users SET onboarding_complete = true WHERE id = %s", (user.id,))
    await deps.advance_onboarding(conn, user.id, "date-card")
    await request_vectors_refresh(conn, user.id)
    # Task 23 adds the handler.
    await enqueue(
        conn,
        "drop.first",
        {"user_id": user.id},
        Priority.DROP_PREP,
        dedupe_key=f"first-drop:{user.id}",
    )
