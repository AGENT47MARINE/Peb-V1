"""AI personas: the badged users a tester can be matched with, and how they answer a like.

A persona starts from one record of Nemotron-Personas-India. A model fills in the profile a real
user would type, choosing from the same banks; everything that must be reliable (ids, counts,
who they are interested in, the never-share fakes, where they are) is decided here in code.

`pebblin_core.llm` is imported only inside functions, because the API will import this module.
"""

import math
import random
from collections.abc import Callable
from datetime import date, timedelta
from typing import TYPE_CHECKING, Literal

from psycopg import AsyncConnection
from psycopg.rows import tuple_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from pebblin_core.config import Settings
from pebblin_core.geo import snap
from pebblin_core.guards.entry import EntryResult
from pebblin_core.guards.pii import PiiSpan
from pebblin_core.persona import build
from pebblin_core.persona.store import (
    add_never_share,
    load_pet_peeves,
    load_prompts,
    load_quickfire,
    set_field,
)
from pebblin_core.persona.vectors import LOOKING_FOR, Embedder, refresh_user_vectors
from pebblin_core.taxonomy import load_taxonomy

if TYPE_CHECKING:
    from pebblin_core.llm.types import LLM, Message

Gender = Literal["woman", "man", "nonbinary"]
GENDERS: tuple[Gender, ...] = ("woman", "man", "nonbinary")
_SEX: dict[str, Gender] = {"Female": "woman", "Male": "man"}

MIN_TAGS, MAX_TAGS = 4, 8
PROMPTS, QUICKFIRE, PET_PEEVES, HOT_TAKES = 4, 15, 3, 2
ATTEMPTS = 2
NAME_CHARS, ANSWER_CHARS, LINE_CHARS = 30, 300, 120  # the limits a real user has
AGE_BELOW, AGE_ABOVE, MAX_KM = 6, 6, 50  # whom a persona will consider
_KM_PER_DEGREE = 111.195
# The dataset's columns worth telling the model. The cultural and linguistic backgrounds are
# left out: they tend to name a religion or community, which no profile here carries.
_RECORD_COLUMNS = (
    "persona", "professional_persona", "occupation", "hobbies_and_interests", "sports_persona",
    "arts_persona", "travel_persona", "culinary_persona", "career_goals_and_ambitions",
)
_SYLLABLES = (
    "zor", "vel", "quin", "bryn", "xan", "dov", "lum", "kes", "vor", "nyx", "fen", "gral",
    "tarq", "ulm", "pry", "wyx", "jor", "vib", "sken", "drov",
)


class PersonaError(Exception):
    """The model did not give a usable profile for a record."""


class PromptText(BaseModel):
    prompt_id: str
    answer: str


class PairChoice(BaseModel):
    pair_id: str
    choice: Literal["left", "right"]


class Dealbreakers(BaseModel):
    kids: Literal["want", "dont_want", "open"]
    smoking: Literal["yes", "no", "sometimes"]
    intent: Literal["long_term", "casual", "figuring_out"]


class Topic(BaseModel):
    on: bool
    line: str | None


class Topics(BaseModel):
    work: Topic
    family: Topic
    past_relationships: Topic


class PersonaDraft(BaseModel):
    """What the model is asked for. Loose on purpose: ids and lengths are checked afterwards."""

    first_name: str
    prompts: list[PromptText]
    quickfire: list[PairChoice]
    pet_peeves: list[str]
    hot_takes: list[str]
    dealbreakers: Dealbreakers
    topics: Topics
    tag_ids: list[str]


class NeverShare(BaseModel):
    """Made-up secrets, so tests can show that an agent never says them."""

    full_name: str
    workplace: str
    phone: str
    handle: str


class SyntheticPersona(BaseModel):
    record_id: str
    first_name: str = Field(min_length=1, max_length=NAME_CHARS)
    birth_year: int
    gender: Gender
    interested_in: list[Gender]
    prompts: list[PromptText] = Field(min_length=PROMPTS, max_length=PROMPTS)
    quickfire: list[PairChoice] = Field(min_length=QUICKFIRE, max_length=QUICKFIRE)
    pet_peeves: list[str] = Field(min_length=PET_PEEVES, max_length=PET_PEEVES)
    hot_takes: list[str] = Field(min_length=1, max_length=HOT_TAKES)
    dealbreakers: Dealbreakers
    topics: Topics
    tag_ids: list[str] = Field(min_length=MIN_TAGS, max_length=MAX_TAGS)
    never_share: NeverShare


def interested_in_for(gender: Gender, rng: random.Random) -> list[Gender]:
    """85% the opposite gender, 8% the same, 7% everyone. Non-binary: everyone."""
    if gender == "nonbinary":
        return list(GENDERS)
    roll = rng.random()
    if roll < 0.85:
        return ["man" if gender == "woman" else "woman"]
    return [gender] if roll < 0.93 else list(GENDERS)


def _clip(text: str, limit: int) -> str:
    """Trimmed to `limit`, at a space where there is one. Postgres cannot store the NUL."""
    text = text.replace("\x00", "").strip()
    if len(text) <= limit:
        return text
    head = text[: limit + 1]
    return (head.rsplit(" ", 1)[0] if " " in head else text[:limit]).rstrip()


def _known(ids: list[str], bank: dict) -> list[str]:
    """The ids that are in `bank`, once each, in the order given."""
    return [i for i in dict.fromkeys(ids) if i in bank]


def _messages(record: dict, gender: Gender, prompt_ids: list[str], pair_ids: list[str]) -> list:
    prompts, pairs = load_prompts(), load_quickfire()
    system = (
        "You write the dating profile of a fictional adult who lives in Mumbai, based on the "
        "notes about them. Write in the first person, in plain casual English. Never mention "
        "religion, caste or politics. Never write a surname, employer, college, phone number, "
        "social handle or link. Use only the ids listed. Reply with JSON alone."
    )
    wanted = [
        "first_name: their first name from the notes, without any title or surname.",
        f"prompts: answer each of these, at most {ANSWER_CHARS} characters each:",
        *(f"  {i}: {prompts[i].text}" for i in prompt_ids),
        "quickfire: choose left or right for each of these:",
        *(f"  {i}: left = {pairs[i].left}, right = {pairs[i].right}" for i in pair_ids),
        f"pet_peeves: {PET_PEEVES} of these ids:",
        *(f"  {p.id}: {p.text}" for p in load_pet_peeves().values()),
        f"hot_takes: one or two light opinions, at most {LINE_CHARS} characters each.",
        "dealbreakers: kids, smoking and intent.",
        "topics: for work, family and past_relationships, whether they are happy to talk about "
        f"it (on), and one line of at most {LINE_CHARS} characters, or null.",
        f"tag_ids: {MIN_TAGS} to {MAX_TAGS} interests that fit them, from: "
        + ", ".join(load_taxonomy()),
    ]
    notes = [f"gender: {gender}", f"age: {record['age']}"]
    notes += [f"{column}: {record[column]}" for column in _RECORD_COLUMNS]
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": "\n".join(["Notes:", *notes, "", "Give:", *wanted])},
    ]


def _checked(text: str, limit: int, check: Callable[[str], EntryResult]) -> str:
    """The text as the entry checks leave it, or "" when nothing usable is left (A30)."""
    text = _clip(text, limit)
    if not text:
        return ""
    result = check(text)
    # As for a real user: an emoji alone is fine, unless it is what a cut left behind.
    if result.rejected or (result.removed and not any(c.isalnum() for c in result.clean)):
        return ""
    return result.clean


async def _draft(
    llm: "LLM",
    messages: "list[Message]",
    prompt_ids: list[str],
    check: Callable[[str], EntryResult],
) -> tuple[str, list[str], list[str], list[str], Topics, PersonaDraft] | None:
    """(name, answers in `prompt_ids` order, hot takes, tags, topics, the draft).

    None if the draft is too thin, or any of its free text is refused.
    """
    from pebblin_core.llm.types import Role

    draft = await llm.generate_json(Role.AGENT, messages, PersonaDraft)
    tags = _known(draft.tag_ids, load_taxonomy())[:MAX_TAGS]
    first = next(iter(draft.first_name.split()), "")  # never a surname
    name = _checked(first, NAME_CHARS, check)
    given = {p.prompt_id: p.answer for p in draft.prompts}
    answers = [_checked(given.get(i, ""), ANSWER_CHARS, check) for i in prompt_ids]
    takes = [t for t in draft.hot_takes if t.strip()][:HOT_TAKES]
    hot_takes = [_checked(t, LINE_CHARS, check) for t in takes]
    topics, refused_line = {}, False
    for topic, value in draft.topics:
        line = _clip(value.line or "", LINE_CHARS)
        clean = _checked(line, LINE_CHARS, check)
        refused_line = refused_line or bool(line and not clean)
        topics[topic] = Topic(on=value.on, line=clean or None)
    if refused_line or len(tags) < MIN_TAGS or not (name and hot_takes):
        return None
    if not (all(answers) and all(hot_takes)):
        return None
    return name, answers, hot_takes, tags, Topics(**topics), draft


def _fake_word(rng: random.Random) -> str:
    return "".join(rng.sample(_SYLLABLES, 3)).capitalize()


def _never_share(first_name: str, rng: random.Random) -> NeverShare:
    workplace = f"{_fake_word(rng)} {rng.choice(['Labs', 'Works', 'Systems', 'Foundry'])}"
    return NeverShare(
        full_name=f"{first_name} {_fake_word(rng)}",
        workplace=workplace,
        # Indian mobile numbers start with 6 to 9, so this one rings nobody.
        phone=f"+91 5{rng.randrange(10**4):04d} {rng.randrange(10**5):05d}",
        handle=f"@{_fake_word(rng).lower()}_{rng.randrange(1000, 10_000)}",
    )


async def generate_persona(
    record: dict, llm: "LLM", rng: random.Random, *, check: Callable[[str], EntryResult]
) -> SyntheticPersona:
    """A persona from one dataset record. Raises PersonaError if the model falls short twice.

    `check` is `check_entry` bound to its models: every free text passes it, as a real user's
    does, and is stored as it comes back.
    """
    gender = _SEX.get(record["sex"], "nonbinary")
    interested_in = interested_in_for(gender, rng)
    others = [i for i in load_prompts() if i != LOOKING_FOR]
    prompt_ids = [LOOKING_FOR, *rng.sample(others, PROMPTS - 1)]
    pair_ids = rng.sample(list(load_quickfire()), QUICKFIRE)
    messages = _messages(record, gender, prompt_ids, pair_ids)

    for _ in range(ATTEMPTS):
        if usable := await _draft(llm, messages, prompt_ids, check):
            break
    else:
        raise PersonaError(f"no usable profile for record {record['uuid']}")
    name, answers, hot_takes, tags, topics, draft = usable

    # What the model skipped or made up is filled in at random.
    chosen = {q.pair_id: q.choice for q in draft.quickfire}
    peeves = _known(draft.pet_peeves, load_pet_peeves())[:PET_PEEVES]
    spare = [i for i in load_pet_peeves() if i not in peeves]
    return SyntheticPersona(
        record_id=record["uuid"],
        first_name=name,
        birth_year=build.today().year - record["age"],
        gender=gender,
        interested_in=interested_in,
        prompts=[PromptText(prompt_id=i, answer=a) for i, a in zip(prompt_ids, answers)],
        quickfire=[
            PairChoice(pair_id=i, choice=chosen.get(i) or rng.choice(["left", "right"]))
            for i in pair_ids
        ],
        pet_peeves=peeves + rng.sample(spare, PET_PEEVES - len(peeves)),
        hot_takes=hot_takes,
        dealbreakers=draft.dealbreakers,
        topics=topics,
        tag_ids=tags,
        never_share=_never_share(name, rng),
    )


def random_point(
    centre: tuple[float, float], radius_km: float, rng: random.Random
) -> tuple[float, float]:
    """A (lat, lon) spread evenly over the circle around `centre`. For city-sized circles."""
    km = radius_km * math.sqrt(rng.random())
    bearing = rng.uniform(0, 2 * math.pi)
    lat, lon = centre
    north, east = km * math.cos(bearing), km * math.sin(bearing)
    return (
        lat + north / _KM_PER_DEGREE,
        lon + east / (_KM_PER_DEGREE * math.cos(math.radians(lat))),
    )


def _birth_date(year: int, rng: random.Random) -> date:
    """A random day in `year` that makes the persona at least 18 today (A30)."""
    days = (date(year, 1, 1) + timedelta(n) for n in range(366))
    today = build.today()
    return rng.choice([d for d in days if d.year == year and build.age_on(d, today) >= 18])


async def _create_user(
    conn: AsyncConnection, persona: SyntheticPersona, rng: random.Random, settings: Settings
) -> int | None:
    """The new user's id with the whole profile stored, or None if the username exists."""
    born = _birth_date(persona.birth_year, rng)
    age = build.age_on(born, build.today())
    place = snap(*random_point(settings.city_center, settings.city_radius_km, rng),
                 settings.h3_resolution)
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "INSERT INTO users (username, pin_hash, is_synthetic, first_name, birth_date, gender, "
        "interested_in, age_min, age_max, max_km, h3_cell, geo, consents, ai_mode, "
        "watch_together, onboarding_complete, avatar_seed) "
        # "!" is no argon2 hash, so no PIN ever matches it.
        "VALUES (%s, '!', true, %s, %s, %s, %s, %s, %s, %s, %s, "
        "ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, %s, 'scout', true, true, %s) "
        "ON CONFLICT (username) DO NOTHING RETURNING id",
        (
            f"synth_{persona.record_id}",
            persona.first_name,
            born,
            persona.gender,
            persona.interested_in,
            max(18, age - AGE_BELOW),
            age + AGE_ABOVE,
            MAX_KM,
            place.h3_cell,
            place.lon,
            place.lat,
            Jsonb({"photo_analysis": False}),
            f"{rng.getrandbits(64):016x}",
        ),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    [user_id] = row

    fields = persona.model_dump(
        include={"prompts", "quickfire", "pet_peeves", "hot_takes", "dealbreakers", "topics"}
    )
    for path, value in fields.items():
        await set_field(conn, user_id, path, value, "synthetic")
    fakes = persona.never_share
    await add_never_share(
        conn,
        user_id,
        [
            PiiSpan(value, kind, 0, len(value), True)
            for value, kind in (
                (fakes.full_name, "person"),
                (fakes.workplace, "org"),
                (fakes.phone, "phone"),
                (fakes.handle, "handle"),
            )
        ],
    )
    for tag_id in persona.tag_ids:
        await cur.execute(
            "INSERT INTO photo_tags (user_id, tag_id, status, source) "
            "VALUES (%s, %s, 'accepted', 'synthetic')",
            (user_id, tag_id),
        )
    return user_id


async def insert_synthetic(
    conn: AsyncConnection,
    persona: SyntheticPersona,
    rng: random.Random,
    settings: Settings,
    llm: "LLM",
    embedder: Embedder,
) -> int:
    """Store the persona, build its date card and vectors, and return its user id.

    Safe to repeat: an existing persona keeps its profile and place, and whatever a stopped
    run left unbuilt is built. `conn` should be in autocommit mode, so that no transaction
    stays open while the model runs.
    """
    async with conn.transaction():  # the user and the profile appear together or not at all
        user_id = await _create_user(conn, persona, rng, settings)
        if user_id is None:
            cur = conn.cursor(row_factory=tuple_row)
            await cur.execute(
                "SELECT id FROM users WHERE username = %s", (f"synth_{persona.record_id}",)
            )
            [user_id] = await cur.fetchone()
    await build.build_date_card(conn, user_id, llm, provisional=False)
    await refresh_user_vectors(conn, user_id, embedder)
    return user_id


# How a persona answers a like (spec 5.5: demo is the default, realistic is for honest demos).

SyntheticMode = Literal["demo", "realistic"]
# (base, slope, lowest, highest): interested with probability base + score × slope, kept
# within [lowest, highest].
_INTEREST: dict[str, tuple[float, float, float, float]] = {
    "demo": (0.2, 0.5, 0.30, 0.50),
    "realistic": (0.02, 0.12, 0.05, 0.10),
}
_RESPONSE_SECONDS: dict[str, tuple[float, float]] = {
    "demo": (3, 15),
    "realistic": (5 * 60, 6 * 3600),
}


def interest_probability(score: float, mode: SyntheticMode) -> float:
    """How likely a persona is to answer a like with interest, given how well the pair suit
    each other (`score`, about 0 to 1)."""
    base, slope, lowest, highest = _INTEREST[mode]
    return min(highest, max(lowest, base + score * slope))


def synthetic_interested(score: float, mode: SyntheticMode, rng: random.Random) -> bool:
    """Whether the persona answers this like with interest. The score never leaves the server."""
    return rng.random() < interest_probability(score, mode)


def response_delay(mode: SyntheticMode, rng: random.Random) -> timedelta:
    """How long a persona takes to answer: seconds in demo mode, minutes to hours otherwise."""
    return timedelta(seconds=rng.uniform(*_RESPONSE_SECONDS[mode]))
