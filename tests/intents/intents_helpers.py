"""Plain helpers for the intents tests: `from intents_helpers import ...`."""

from random import Random

from pgvector import Vector
from psycopg.types.json import Jsonb

from helpers import all_
from pebblin_core.config import Settings
from pebblin_core.dates.engine import TurnGuards, TurnOutput
from pebblin_core.dates.scenarios import make_spec
from pebblin_core.guards.output import OutputChecker
from pebblin_core.guards.pii import RegexPiiDetector
from pebblin_core.matching.intents import act
from pebblin_core.matching.modes import Consents
from pebblin_worker.handlers import Deps

NOUNS = (
    "tea coffee rain mangoes trains cricket hiking novels jazz biryani monsoon sunsets "
    "kites lassi chess podcasts museums bicycles samosas puppies gardens rooftops"
).split()
TRAILER_ICEBREAKER = "Did the kite on Juhu beach ever come down?"


def axis(i: int) -> Vector:
    """The unit vector along axis `i`."""
    values = [0.0] * 1024
    values[i] = 1.0
    return Vector(values)


def line(i: int) -> TurnOutput:
    """A date line that passes every guard and never repeats another."""
    return TurnOutput(
        inner_thought=f"private thought {i}",
        response=f"Honestly, {NOUNS[i % len(NOUNS)]} beats {NOUNS[(i + 7) % len(NOUNS)]} any day.",
        interest_delta=1,
        wants_to_end=False,
    )


class NoRisk:
    def score(self, text: str) -> float:
        return 0.0


def worker(llm) -> Deps:
    guards = TurnGuards(OutputChecker(RegexPiiDetector()), NoRisk(), NoRisk())
    return Deps(Settings(_env_file=None), llm=llm, turn_guards=guards)


def consents(mode: str, photo_analysis: bool = False) -> Consents:
    return Consents(photo_analysis=photo_analysis, ai_mode=mode, watch_together=False)


async def act_in(pool, actor: int, target: int, action: str, **kwargs):
    """`act` in its own committed transaction, as a route would run it."""
    async with pool.connection() as conn:
        return await act(conn, actor, target, action, **kwargs)


async def insert_date(
    db, kind: str, a: int, b: int, *, status: str = "done", turns: int = 6,
    chat_id: int | None = None,
) -> int:
    """A date with `turns` saved turns, as the runner leaves them."""
    spec = make_spec(kind, Random(1), None, None)
    [(date_id,)] = await all_(
        db,
        "INSERT INTO dates (kind, user_a, user_b, scenario_id, spec, status, chat_id) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (kind, a, b, spec.scenario_id, Jsonb(spec.model_dump(mode="json")), status, chat_id),
    )
    for idx in range(turns):
        await db.execute(
            "INSERT INTO date_turns (date_id, idx, speaker, response) VALUES (%s, %s, %s, %s)",
            (date_id, idx, "ab"[idx % 2], f"Line {idx}"),
        )
    return date_id


async def insert_trailer(db, date_id: int, icebreaker: str = TRAILER_ICEBREAKER) -> int:
    content = {
        "best_lines": [{"turn": 0, "speaker": "a", "text": "Line 0"}],
        "why_click": "You both mentioned kites.",
        "worth_knowing": None,
        "icebreaker": icebreaker,
    }
    [(trailer_id,)] = await all_(
        db,
        "INSERT INTO trailers (date_id, content, signals) VALUES (%s, %s, %s) RETURNING id",
        (date_id, Jsonb(content), Jsonb({"reciprocity": 4})),
    )
    return trailer_id


async def insert_item(
    db, user: int, target: int, status: str = "plain", date_id: int | None = None
) -> int:
    [(item_id,)] = await all_(
        db,
        "INSERT INTO drop_items (user_id, target_id, status, date_id, expires_at) "
        "VALUES (%s, %s, %s, %s, now() + interval '7 days') RETURNING id",
        (user, target, status, date_id),
    )
    return item_id


async def item_of(db, item_id: int) -> tuple[str, int | None]:
    [row] = await all_(db, "SELECT status, date_id FROM drop_items WHERE id = %s", (item_id,))
    return row


async def open_chat(db, a: int, b: int) -> int:
    """A match and its open chat, as `act` leaves them."""
    [(match_id,)] = await all_(
        db,
        "INSERT INTO matches (user_a, user_b, status) VALUES (%s, %s, 'open') RETURNING id",
        (a, b),
    )
    [(chat_id,)] = await all_(
        db, "INSERT INTO chats (match_id, status) VALUES (%s, 'open') RETURNING id", (match_id,)
    )
    return chat_id


async def intents(db) -> dict[tuple[int, int], str]:
    rows = await all_(db, "SELECT actor_id, target_id, intent FROM pair_intents")
    return {(actor, target): intent for actor, target, intent in rows}


async def activity(db, user_id: int) -> list[tuple[str, dict]]:
    return await all_(
        db, "SELECT kind, payload FROM activity WHERE user_id = %s ORDER BY id", (user_id,)
    )


async def chats(db) -> list[tuple]:
    """(chat id, the pair, match status, chat status, icebreaker) for every chat."""
    return await all_(
        db,
        "SELECT c.id, least(m.user_a, m.user_b), greatest(m.user_a, m.user_b), m.status, "
        "c.status, c.icebreaker FROM chats c JOIN matches m ON m.id = c.match_id ORDER BY c.id",
    )


async def jobs_of(db, kind: str) -> list[tuple]:
    return await all_(
        db,
        "SELECT payload, priority, dedupe_key, run_after FROM jobs "
        "WHERE kind = %s AND status IN ('queued', 'running') ORDER BY id",
        (kind,),
    )


async def date_status(db, date_id: int) -> tuple[str, str | None]:
    [row] = await all_(db, "SELECT status, end_reason FROM dates WHERE id = %s", (date_id,))
    return row


async def turn_count(db, date_id: int) -> int:
    [(n,)] = await all_(db, "SELECT count(*) FROM date_turns WHERE date_id = %s", (date_id,))
    return n


async def trailer_count(db, date_id: int) -> int:
    [(n,)] = await all_(db, "SELECT count(*) FROM trailers WHERE date_id = %s", (date_id,))
    return n
