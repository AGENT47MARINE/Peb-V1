"""Plain helpers for the Date Drop tests: `from drops_helpers import ...`."""

from datetime import date, datetime, time, timedelta

from pgvector import Vector
from psycopg.types.json import Jsonb

from helpers import all_
from pebblin_core.config import Settings
from pebblin_core.dates.engine import TurnGuards
from pebblin_core.guards.output import OutputChecker
from pebblin_core.guards.pii import RegexPiiDetector
from pebblin_worker.handlers import Deps
from pebblin_worker.main import run_once

BORN = date(1997, 3, 2)
"""Everyone here is 29 in December 2026, inside everyone's age range."""
LAT, LON = 19.0760, 72.8777  # Mumbai


def axis(i: int) -> Vector:
    values = [0.0] * 1024
    values[i] = 1.0
    return Vector(values)


def at(hour: int, minute: int = 0, day: date | None = None) -> datetime:
    """A moment on the laptop's clock, today unless told: the drop hour is local time."""
    return datetime.combine(day or date.today(), time(hour, minute)).astimezone()


async def make_person(
    make_users,
    db,
    first_name: str,
    *,
    gender: str = "man",
    interested_in: tuple[str, ...] = ("woman",),
    km: float = 1.0,
    vectors: bool = True,
    **columns,
) -> int:
    """An onboarded user in Mumbai, aged 29, open to ages 20 to 40 within 50 km, in Scout
    mode unless told: someone the picks can suggest to anyone of a gender they want."""
    row = {
        "first_name": first_name,
        "gender": gender,
        "interested_in": list(interested_in),
        "birth_date": BORN,
        "age_min": 20,
        "age_max": 40,
        "max_km": 50,
        "geo": f"SRID=4326;POINT({LON} {LAT + km / 111})",
        "ai_mode": "scout",
        "onboarding_complete": True,
        **columns,
    }
    [user_id] = await make_users(1, **row)
    if vectors:
        await db.execute(
            "INSERT INTO user_vectors (user_id, self_vec, seek_vec) VALUES (%s, %s, %s)",
            (user_id, axis(0), axis(0)),
        )
    return user_id


class NoRisk:
    def score(self, text: str) -> float:
        return 0.0


def worker(llm) -> Deps:
    guards = TurnGuards(OutputChecker(RegexPiiDetector()), NoRisk(), NoRisk())
    return Deps(Settings(_env_file=None), llm=llm, turn_guards=guards)


async def run_due(pool, db, deps) -> int:
    """Run every job, skipping back-off waits, until none is left to run."""
    ran = 0
    while True:
        await db.execute("UPDATE jobs SET run_after = now() WHERE status = 'queued'")
        if not await run_once(pool, deps, "test"):
            return ran
        ran += 1


async def insert_drop(
    db, user_id: int, *, day: date | None = None, prepared: bool = True, delivered: bool = True
) -> int:
    [(drop_id,)] = await all_(
        db,
        "INSERT INTO drops (user_id, day, prepared_at, delivered_at) VALUES (%s, %s, "
        "CASE WHEN %s THEN now() END, CASE WHEN %s THEN now() END) RETURNING id",
        (user_id, day or date.today(), prepared, delivered),
    )
    return drop_id


async def insert_item(
    db,
    user: int,
    target: int,
    status: str = "plain",
    *,
    drop_id: int | None = None,
    date_id: int | None = None,
    expires_in: timedelta = timedelta(days=6),
) -> int:
    [(item_id,)] = await all_(
        db,
        "INSERT INTO drop_items (user_id, target_id, drop_id, status, date_id, expires_at) "
        "VALUES (%s, %s, %s, %s, %s, now() + %s) RETURNING id",
        (user, target, drop_id, status, date_id, expires_in),
    )
    return item_id


async def insert_date(db, a: int, b: int, *, status: str = "done") -> int:
    """A short date between `a` and `b`, without turns."""
    from random import Random

    from pebblin_core.dates.scenarios import make_spec

    spec = make_spec("short", Random(1), None, None)
    [(date_id,)] = await all_(
        db,
        "INSERT INTO dates (kind, user_a, user_b, scenario_id, spec, status) "
        "VALUES ('short', %s, %s, %s, %s, %s) RETURNING id",
        (a, b, spec.scenario_id, Jsonb(spec.model_dump(mode="json")), status),
    )
    return date_id


TRAILER_CONTENT = {
    "best_lines": [{"turn": 0, "speaker": "a", "text": "Line 0"}],
    "why_click": "You both mentioned kites.",
    "worth_knowing": None,
    "icebreaker": "Did the kite ever come down?",
}


async def insert_trailer(db, date_id: int) -> int:
    await db.execute(
        "INSERT INTO date_turns (date_id, idx, speaker, response, inner_thought) "
        "VALUES (%s, 0, 'a', 'Line 0', 'secret') ON CONFLICT DO NOTHING",
        (date_id,),
    )
    [(trailer_id,)] = await all_(
        db,
        "INSERT INTO trailers (date_id, content, signals) VALUES (%s, %s, %s) RETURNING id",
        (date_id, Jsonb(TRAILER_CONTENT), Jsonb({"reciprocity": 4, "overall": 3})),
    )
    return trailer_id


async def set_intent(db, actor: int, target: int, intent: str, *, days_ago: int = 0) -> None:
    await db.execute(
        "INSERT INTO pair_intents (actor_id, target_id, intent, updated_at) "
        "VALUES (%s, %s, %s, now() - make_interval(days => %s))",
        (actor, target, intent, days_ago),
    )


async def items_of(db, user_id: int) -> dict[int, tuple]:
    """The user's items by target: (status, drop_id, date_id)."""
    rows = await all_(
        db,
        "SELECT target_id, status, drop_id, date_id FROM drop_items WHERE user_id = %s",
        (user_id,),
    )
    return {target: (status, drop_id, date_id) for target, status, drop_id, date_id in rows}


async def item(db, item_id: int) -> tuple:
    """(status, date_id) of one item."""
    [row] = await all_(db, "SELECT status, date_id FROM drop_items WHERE id = %s", (item_id,))
    return row


async def drop_row(db, drop_id: int) -> tuple:
    """(prepared, delivered) of a drop."""
    [row] = await all_(
        db,
        "SELECT prepared_at IS NOT NULL, delivered_at IS NOT NULL FROM drops WHERE id = %s",
        (drop_id,),
    )
    return row


async def jobs_of(db, kind: str, status: tuple[str, ...] = ("queued", "running")) -> list[tuple]:
    return await all_(
        db,
        "SELECT payload, priority, dedupe_key FROM jobs WHERE kind = %s AND status = ANY(%s) "
        "ORDER BY id",
        (kind, list(status)),
    )


async def activity(db, user_id: int) -> list[tuple[str, dict]]:
    return await all_(
        db, "SELECT kind, payload FROM activity WHERE user_id = %s ORDER BY id", (user_id,)
    )


async def open_chat(db, a: int, b: int) -> int:
    [(match_id,)] = await all_(
        db,
        "INSERT INTO matches (user_a, user_b, status) VALUES (%s, %s, 'open') RETURNING id",
        (min(a, b), max(a, b)),
    )
    [(chat_id,)] = await all_(
        db, "INSERT INTO chats (match_id, status) VALUES (%s, 'open') RETURNING id", (match_id,)
    )
    return chat_id


async def blocked(db, conn, task) -> bool:
    """Whether `task`, running on `conn`, comes to wait on a lock (True) or ends first."""
    import asyncio

    for _ in range(250):
        if task.done():
            return False
        [(waiting,)] = await all_(
            db, "SELECT wait_event_type = 'Lock' FROM pg_stat_activity WHERE pid = %s",
            (conn.info.backend_pid,),
        )
        if waiting:
            return True
        await asyncio.sleep(0.02)
    raise AssertionError("the task neither ended nor waited on a lock")
