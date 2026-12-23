"""Build a user's date card and say whether their onboarding is complete.

The card is the only thing an agent is given, so every never-share value is filtered out of
it here (A31). Free text that holds one is left out whole. Photo captions are never read.
The API imports this module, so `pebblin_core.llm` is imported only inside functions.
"""

import hashlib
import json
import re
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Literal

import h3
from psycopg import AsyncConnection
from psycopg.rows import dict_row, tuple_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from pebblin_core.geo import load_cities
from pebblin_core.guards.output import mentions
from pebblin_core.persona.card import AgeBand, DateCard, PromptAnswer, QuickfireAnswer
from pebblin_core.persona.store import (
    current_fields,
    load_pet_peeves,
    load_prompts,
    load_quickfire,
    never_share_for,
)
from pebblin_core.taxonomy import load_taxonomy

if TYPE_CHECKING:
    from pebblin_core.llm.types import LLM

SUMMARY_WORDS = 60
MAX_STYLE_NOTES = 5
MIN_PROMPTS = 3
QUICKFIRE_ANSWERS = 15

STYLE_PROMPT = (
    "You describe how one person comes across, so that someone can speak in their style. "
    f"Write at most {SUMMARY_WORDS} words about their tone and temperament, from their answers "
    "only. Do not add facts, names or places. Reply with the description alone."
)


def today() -> date:
    """The date ages are counted on: UTC, like the API's clock. Tests replace this function."""
    return datetime.now(UTC).date()


def age_on(born: date, day: date) -> int:
    """Whole years. Someone born on 29 February has their birthday on 1 March in other years."""
    return day.year - born.year - ((day.month, day.day) < (born.month, born.day))


def _age_band(age: int) -> AgeBand:
    for last, band in ((24, "18–24"), (29, "25–29"), (34, "30–34"), (40, "35–40")):
        if age <= last:
            return band
    return "40+"


def _region(h3_cell: str | None) -> str:
    """The city nearest the cell's centre."""
    if h3_cell is None:
        return ""
    centre = h3.cell_to_latlng(h3_cell)
    cities = load_cities().values()
    return min(cities, key=lambda c: h3.great_circle_distance(centre, (c.lat, c.lon))).name


def leaks(text: str, never_share: list[str]) -> bool:
    """The output checker's match, plus whole words for the values too short for it."""
    line = text.casefold()
    values = [value.casefold() for value in never_share]
    return mentions(line, values) or any(
        re.search(rf"(?<!\w){re.escape(value)}(?!\w)", line) for value in values
    )


async def card_inputs(conn: AsyncConnection, user_id: int) -> tuple[dict, list[str]]:
    """The card's fields, apart from the summary, version and hash; and the never-share list."""
    async with conn.transaction():
        cur = conn.cursor(row_factory=tuple_row)
        await cur.execute(
            "SELECT first_name, birth_date, h3_cell FROM users WHERE id = %s", (user_id,)
        )
        first_name, birth_date, h3_cell = await cur.fetchone()
        fields = await current_fields(conn, user_id)
        never_share = await never_share_for(conn, user_id)
        await cur.execute(
            "SELECT tag_id FROM photo_tags WHERE user_id = %s AND status = 'accepted'", (user_id,)
        )
        accepted = {tag_id for (tag_id,) in await cur.fetchall()}

    def shareable(text: str) -> bool:
        return not leaks(text, never_share)

    prompts, pairs, peeves = load_prompts(), load_quickfire(), load_pet_peeves()
    inputs = {
        "first_name": first_name,  # their own name, which their agent says (A31)
        "age_band": _age_band(age_on(birth_date, today())),
        "region": _region(h3_cell),
        "interests": [tag.label for tag_id, tag in load_taxonomy().items() if tag_id in accepted],
        "prompts": [
            PromptAnswer(question=prompts[a["prompt_id"]].text, answer=a["answer"])
            for a in fields.get("prompts", [])
            if a["prompt_id"] in prompts and shareable(a["answer"])
        ],
        "quickfire": [
            QuickfireAnswer(
                left=pairs[a["pair_id"]].left, right=pairs[a["pair_id"]].right, choice=a["choice"]
            )
            for a in fields.get("quickfire", [])
            if a["pair_id"] in pairs
        ],
        "pet_peeves": [peeves[i].text for i in fields.get("pet_peeves", []) if i in peeves],
        "hot_takes": [take for take in fields.get("hot_takes", []) if shareable(take)],
        "dealbreakers": fields.get("dealbreakers", {}),
        "topics": {
            name: topic["line"] if topic["line"] and shareable(topic["line"]) else "general"
            for name, topic in fields.get("topics", {}).items()
            if topic["on"]
        },
        "style_notes": [n for n in fields.get("style_notes", []) if shareable(n)][:MAX_STYLE_NOTES],
    }
    return inputs, never_share


def _input_hash(inputs: dict, never_share: list[str]) -> str:
    # The never-share list counts too: a new value must rewrite a summary that may hold it.
    data = json.dumps(
        [inputs, never_share], sort_keys=True, default=lambda model: model.model_dump()
    )
    return hashlib.sha256(data.encode()).hexdigest()


async def current_input_hash(conn: AsyncConnection, user_id: int) -> str:
    """The hash a card built now would carry. No model call. A card with another is stale."""
    return _input_hash(*await card_inputs(conn, user_id))


async def _style_summary(llm: "LLM", inputs: dict, never_share: list[str]) -> str:
    from pebblin_core.llm.types import Role

    answers = [f"{p.question}: {p.answer}" for p in inputs["prompts"]]
    answers += [f"Quick-fire: {q.as_text()}" for q in inputs["quickfire"]]
    answers += [f"Hot take: {take}" for take in inputs["hot_takes"]]
    reply = await llm.generate_text(
        Role.AGENT,
        [
            {"role": "system", "content": STYLE_PROMPT},
            {"role": "user", "content": "\n".join(answers)},
        ],
    )
    summary = " ".join(reply.split()[:SUMMARY_WORDS])
    return "" if leaks(summary, never_share) else summary


async def _reuse_latest(
    conn: AsyncConnection, user_id: int, input_hash: str, provisional: bool
) -> DateCard | None:
    """The latest card if it was built from the same inputs. A final build makes it final."""
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        "SELECT id, card, hash, provisional FROM date_cards WHERE user_id = %s "
        "ORDER BY version DESC LIMIT 1",
        (user_id,),
    )
    row = await cur.fetchone()
    if row is None or row["hash"] != input_hash:
        return None
    if row["provisional"] and not provisional:
        await conn.execute("UPDATE date_cards SET provisional = false WHERE id = %s", (row["id"],))
    return DateCard.model_validate(row["card"])


async def build_date_card(
    conn: AsyncConnection, user_id: int, llm: "LLM", *, provisional: bool
) -> DateCard:
    """The user's card, saved as a new version unless nothing has changed. Worker only."""
    inputs, never_share = await card_inputs(conn, user_id)
    input_hash = _input_hash(inputs, never_share)
    async with conn.transaction():
        if card := await _reuse_latest(conn, user_id, input_hash, provisional):
            return card
    # No transaction is open while the model runs.
    summary = await _style_summary(llm, inputs, never_share)
    async with conn.transaction():
        # Parallel builds take turns, so versions never collide.
        await conn.execute("SELECT 1 FROM users WHERE id = %s FOR NO KEY UPDATE", (user_id,))
        if card := await _reuse_latest(conn, user_id, input_hash, provisional):
            return card
        cur = conn.cursor(row_factory=tuple_row)
        await cur.execute(
            "SELECT coalesce(max(version), 0) + 1 FROM date_cards WHERE user_id = %s", (user_id,)
        )
        (version,) = await cur.fetchone()
        card = DateCard(**inputs, style_summary=summary, version=version, hash=input_hash)
        await conn.execute(
            "INSERT INTO date_cards (user_id, version, provisional, card, hash) "
            "VALUES (%s, %s, %s, %s, %s)",
            (user_id, version, provisional, Jsonb(card.model_dump()), input_hash),
        )
    return card


Step = Literal[
    "consents", "basics", "location", "prompts", "quickfire", "dealbreakers", "practice"
]


class Readiness(BaseModel):
    ready: bool
    missing: list[Step]


async def readiness(conn: AsyncConnection, user_id: int) -> Readiness:
    """What is still to do before the date card can be confirmed."""
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "SELECT consents ? 'photo_analysis', "
        "num_nulls(first_name, birth_date, gender, interested_in, age_min, age_max, max_km) = 0, "
        "h3_cell IS NOT NULL, ai_mode, EXISTS (SELECT 1 FROM dates "
        "WHERE kind = 'practice' AND user_a = users.id AND status = 'done') "
        "FROM users WHERE id = %s",
        (user_id,),
    )
    consented, basics, location, ai_mode, practised = await cur.fetchone()
    fields = await current_fields(conn, user_id)
    done: dict[Step, bool] = {
        "consents": consented,
        "basics": basics,
        "location": location,
        "prompts": len(fields.get("prompts", [])) >= MIN_PROMPTS,
        "quickfire": len(fields.get("quickfire", [])) >= QUICKFIRE_ANSWERS,
        "dealbreakers": "dealbreakers" in fields,
        "practice": ai_mode == "off" or practised,
    }
    missing = [step for step, ok in done.items() if not ok]
    return Readiness(ready=not missing, missing=missing)
