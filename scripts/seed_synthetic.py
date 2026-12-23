"""Fill the database with AI personas: `uv run python scripts/seed_synthetic.py --count 60 --seed 42`.

Then `--count 300 --seed 42` overnight. `--count` is the size of the pool wanted: personas
already there are kept and not generated again, so a stopped run can simply be started again.
Ollama must be running; bge-m3 runs on the CPU.

The records are from nvidia/Nemotron-Personas-India (CC BY 4.0, see CREDITS.md), split en_IN,
first of its 11 files (90,910 records, about 220 MB), kept in `<data_dir>/datasets`. Columns:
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
from pathlib import Path

import httpx
import psycopg
import pyarrow.parquet as pq
from huggingface_hub import hf_hub_download
from pgvector.psycopg import register_vector_async
from psycopg.rows import tuple_row

from pebblin_core.config import Settings
from pebblin_core.db import migrate
from pebblin_core.llm.gateway import OllamaGateway
from pebblin_core.llm.types import LLM, LLMOutputError
from pebblin_core.matching.synthetic import PersonaError, generate_persona, insert_synthetic
from pebblin_core.persona.vectors import BgeM3Embedder, Embedder
from pebblin_core.winloop import use_selector_loop

DATASET = "nvidia/Nemotron-Personas-India"
REVISION = "adefeefcc0fc3f85726d20bed0e4ed8d66372a54"
DATA_FILE = "data/en_IN-00000-of-00011.parquet"
AGES = range(18, 41)

log = logging.getLogger("seed_synthetic")


def dataset_file(data_dir: Path) -> Path:
    """The records file, downloaded if it is not there yet."""
    folder = data_dir / "datasets" / "nemotron-personas-india"
    if (folder / DATA_FILE).exists():
        return folder / DATA_FILE
    return Path(
        hf_hub_download(
            DATASET, DATA_FILE, repo_type="dataset", revision=REVISION, local_dir=folder
        )
    )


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


async def _is_complete(conn: psycopg.AsyncConnection, record_id: str) -> bool:
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "SELECT 1 FROM users u JOIN user_vectors v ON v.user_id = u.id WHERE u.username = %s",
        (f"synth_{record_id}",),
    )
    return await cur.fetchone() is not None


async def seed(
    conn: psycopg.AsyncConnection,
    records: list[dict],
    count: int,
    seed: int,
    settings: Settings,
    llm: LLM,
    embedder: Embedder,
) -> tuple[int, int]:
    """Bring the pool to `count` personas. Returns (inserted now, already there)."""
    inserted = existing = 0
    for record in records:
        if inserted + existing == count:
            break
        if await _is_complete(conn, record["uuid"]):
            existing += 1
            continue
        # Seeded per record, so what was skipped before does not change what comes after.
        rng = random.Random(f"{seed}:{record['uuid']}")
        try:
            persona = await generate_persona(record, llm, rng)
            await insert_synthetic(conn, persona, rng, settings, llm, embedder)
        except (PersonaError, LLMOutputError) as error:
            log.warning("passed over record %s: %s", record["uuid"], type(error).__name__)
            continue
        inserted += 1
        log.info("persona %d of %d", inserted + existing, count)
    return inserted, existing


async def run(count: int, seed_value: int) -> int:
    settings = Settings()
    records = load_records(dataset_file(settings.data_dir), seed_value)
    embedder = BgeM3Embedder(data_dir=settings.data_dir)
    async with await psycopg.AsyncConnection.connect(
        settings.database_url, autocommit=True
    ) as conn:
        await migrate(conn)
        await register_vector_async(conn)
        async with httpx.AsyncClient() as http:
            llm = OllamaGateway(settings, http)
            inserted, existing = await seed(
                conn, records, count, seed_value, settings, llm, embedder
            )
    there = f" ({existing} already there)" if existing else ""
    print(f"{inserted} personas inserted{there}")
    return 0 if inserted + existing == count else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="seed_synthetic.py")
    parser.add_argument("--count", type=int, default=60)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args(argv)
    logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s")
    log.setLevel(logging.INFO)
    use_selector_loop()
    return asyncio.run(run(args.count, args.seed))


if __name__ == "__main__":
    sys.exit(main())
