"""Fill the database with AI personas: `uv run python scripts/seed_synthetic.py --count 60 --seed 42`.

Then `--count 300 --seed 42` overnight. `--count` is the size of the pool wanted: personas
already there are kept and not generated again, so a stopped run can simply be started again.
Ollama must be running; bge-m3 and the entry-check models run on the CPU, from the snapshots
in `<data_dir>/models/hub`. Nothing is downloaded here: the models and the records file come
from `scripts/fetch_models.py`, which the owner runs.

The pool is half women and half men, spread evenly over the age groups 18-24, 25-29, 30-34
and 35-40, whatever the mix of the records. Every free text the model writes passes the same
entry checks as a real user's.

The records are from nvidia/Nemotron-Personas-India (CC BY 4.0, see CREDITS.md), split en_IN,
first of its 11 files (90,910 records, about 220 MB), kept in `<data_dir>/datasets`
(`fetch_models.py` fetches it). Columns:
- uuid: 32 hex characters, the record id
- sex ("Male" or "Female"), age (int), marital_status, occupation, education_level,
  education_degree, first_language, second_language, third_language, zone, state, district,
  country
- text about the person: persona, professional_persona, linguistic_persona, sports_persona,
  arts_persona, travel_persona, culinary_persona, cultural_background,
  linguistic_background, skills_and_expertise, skills_and_expertise_list,
  hobbies_and_interests, hobbies_and_interests_list, career_goals_and_ambitions
There is no name column: the name appears inside the text.

Used here: ages 18 to 40, and not "Currently Married".
"""

import argparse
import asyncio
import logging
import random
import sys
from collections import Counter
from collections.abc import Callable
from pathlib import Path

import httpx
import psycopg
import pyarrow.parquet as pq
from pgvector.psycopg import register_vector_async
from psycopg.rows import tuple_row

from pebblin_api.entry_guards import load_models
from pebblin_core.config import Settings
from pebblin_core.db import migrate
from pebblin_core.guards.entry import EntryResult, check_entry
from pebblin_core.llm.gateway import OllamaGateway
from pebblin_core.llm.retry import DEFAULT_BACKOFF, RetryingLLM, is_load_failure
from pebblin_core.llm.types import LLM, LLMOutputError
from pebblin_core.matching.synthetic import PersonaError, generate_persona, insert_synthetic
from pebblin_core.models import PERSONA_DATASET_DIR, PERSONA_DATASET_FILE, force_offline
from pebblin_core.persona import build
from pebblin_core.persona.vectors import BgeM3Embedder, Embedder, refresh_user_vectors
from pebblin_core.winloop import use_selector_loop

AGES = range(18, 41)
AGE_GROUPS = ((18, 24), (25, 29), (30, 34), (35, 40))
# The groups in the order places are handed out, so any pool size is as even as it can be.
GROUPS = [(sex, ages) for ages in AGE_GROUPS for sex in ("Female", "Male")]

log = logging.getLogger("seed_synthetic")


def dataset_file(data_dir: Path) -> Path:
    """The records file. Never downloaded here: exits with what to run if it is missing."""
    path = data_dir / PERSONA_DATASET_DIR / PERSONA_DATASET_FILE
    if not path.exists():
        raise SystemExit(
            f"{path} is missing. The owner fetches it with `uv run python scripts/fetch_models.py`."
        )
    return path


def load_records(path: Path, seed: int) -> list[dict]:
    """The usable records, in an order fixed by `seed`."""
    table = pq.read_table(
        path,
        filters=[
            ("age", ">=", AGES.start),
            ("age", "<", AGES.stop),
            ("marital_status", "!=", "Currently Married"),
        ],
    )
    records = table.to_pylist()
    random.Random(seed).shuffle(records)
    return records


def quotas(count: int) -> Counter:
    """How many personas of each (sex, age group) a pool of `count` holds."""
    return Counter(GROUPS[i % len(GROUPS)] for i in range(count))


def _group(sex: str, age: int) -> tuple:
    return sex, next((g for g in AGE_GROUPS if age <= g[1]), AGE_GROUPS[-1])


async def _stored(conn: psycopg.AsyncConnection) -> list[tuple]:
    """(user id, record id, gender, birth year, has vectors) of every persona there is."""
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "SELECT u.id, substr(u.username, 7), u.gender, u.birth_year, v.user_id IS NOT NULL "
        "FROM users u LEFT JOIN user_vectors v ON v.user_id = u.id "
        "WHERE u.is_synthetic ORDER BY u.id"
    )
    return await cur.fetchall()


async def seed(
    conn: psycopg.AsyncConnection,
    records: list[dict],
    count: int,
    seed: int,
    settings: Settings,
    llm: LLM,
    embedder: Embedder,
    check: Callable[[str], EntryResult],
) -> tuple[int, int]:
    """Bring the pool to `count` personas, balanced by sex and age.

    Returns (inserted now, already there). A group with no usable record left stays short.
    A call whose model would not load (`llm` has retried it already) passes the record over;
    a stored profile it was completing waits for the next run.
    """
    by_id = {r["uuid"]: r for r in records}
    inserted = existing = 0
    held: Counter = Counter()
    for user_id, record_id, gender, birth_year, complete in await _stored(conn):
        # By the record where there is one: it does not age between runs.
        if record := by_id.pop(record_id, None):
            held[_group(record["sex"], record["age"])] += 1
        else:
            sex = {"woman": "Female", "man": "Male"}.get(gender)
            held[_group(sex, build.today().year - birth_year)] += 1
        if complete:
            existing += 1
        else:  # a stopped run stored the profile: only the card and vectors are missing
            try:
                await build.build_date_card(conn, user_id, llm, provisional=False)
            except Exception as error:
                if not is_load_failure(error):
                    raise
                log.warning("left %s for the next run: %s", user_id, type(error).__name__)
                continue
            await refresh_user_vectors(conn, user_id, embedder)
            inserted += 1

    wanted = quotas(count)
    queues = {group: [] for group in GROUPS}
    for record in reversed(list(by_id.values())):  # reversed, so that pop() keeps the order
        queues[_group(record["sex"], record["age"])].append(record)
    while inserted + existing < count:
        short = [g for g in GROUPS if queues[g] and held[g] < wanted[g]]
        if not short:
            break
        # The group furthest behind, so that a stopped run leaves a balanced pool too.
        group = max(short, key=lambda g: wanted[g] - held[g])
        record = queues[group].pop()
        # Seeded per record, so what was skipped before does not change what comes after.
        rng = random.Random(f"{seed}:{record['uuid']}")
        try:
            persona = await generate_persona(record, llm, rng, check=check)
            await insert_synthetic(conn, persona, rng, settings, llm, embedder)
        except Exception as error:
            if not isinstance(error, (PersonaError, LLMOutputError)) and not is_load_failure(error):
                raise
            log.warning("passed over record %s: %s", record["uuid"], type(error).__name__)
            continue
        held[group] += 1
        inserted += 1
        log.info("persona %d of %d", inserted + existing, count)
    return inserted, existing


def make_llm(settings: Settings, http: httpx.AsyncClient) -> RetryingLLM:
    """The gateway, with a call whose model failed to load tried again after a back-off."""
    return RetryingLLM(OllamaGateway(settings, http), DEFAULT_BACKOFF)


def load_check() -> Callable[[str], EntryResult]:
    """`check_entry` for a profile answer, on the models the API uses, on the CPU."""
    models = load_models()
    return lambda text: check_entry(text, *models, kind="profile")


async def run(count: int, seed_value: int) -> int:
    settings = Settings()
    records = load_records(dataset_file(settings.data_dir), seed_value)
    embedder = BgeM3Embedder(data_dir=settings.data_dir)
    check = load_check()
    async with await psycopg.AsyncConnection.connect(
        settings.database_url, autocommit=True
    ) as conn:
        await migrate(conn)
        await register_vector_async(conn)
        async with httpx.AsyncClient() as http:
            inserted, existing = await seed(
                conn, records, count, seed_value, settings, make_llm(settings, http), embedder,
                check,
            )
    there = f" ({existing} already there)" if existing else ""
    print(f"{inserted} personas inserted{there}")
    return 0 if inserted + existing >= count else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="seed_synthetic.py")
    parser.add_argument("--count", type=int, default=60)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args(argv)
    force_offline(Settings().data_dir)  # before any model library is imported
    logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s")
    log.setLevel(logging.INFO)
    use_selector_loop()
    return asyncio.run(run(args.count, args.seed))


if __name__ == "__main__":
    sys.exit(main())
