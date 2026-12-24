"""What the acceptance evals share (spec 10): the report, resumable results, model retries
and the eval database.

- **The report.** Each eval appends one PASS/FAIL line to `docs/eval/<date>-acceptance.md`,
  where `<date>` is the day of the run: a re-run on another day starts a new file. A new
  file starts from a template with the Phase 0b result and the blanks of the two-tester
  manual run (plan Task 30, Step 5).
- **Resumable results.** A GPU eval writes each item's result as soon as it has it, to a
  JSONL file named after the eval and the models it ran on. A re-run skips what is there;
  a run on other models writes another file, so results never mix.
- **Offline models.** Importing this module sets `HF_HUB_OFFLINE=1` (unless already set),
  so the CPU models load from the cache and nothing is downloaded.
- **Retries.** Ollama's llama-server has crashed under RAM pressure ("CUDA error: shared
  object initialization failed"). A model call that fails to connect, or gets HTTP 500 or
  above, is tried again, 6 attempts in all, with a growing wait.
"""

import asyncio
import json
import logging
import os
import re
import sys
import time
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Any

import httpx

from pebblin_core.config import Settings

# Models come from the local cache only. Online, transformers would fetch a safetensors
# conversion of bge-m3 (about 2.3 GB) from a Hub pull request on first load; an eval must
# never download anything. A model missing from the cache fails loudly instead.
os.environ.setdefault("HF_HUB_OFFLINE", "1")

ROOT = Path(__file__).resolve().parents[1]
EVAL_DIR = ROOT / "docs" / "eval"
FIXTURES = ROOT / "tests" / "fixtures"

ATTEMPTS = 6
FIRST_WAIT_SECONDS = 5.0

log = logging.getLogger("eval")


# --- the acceptance report ---


def report_path(day: date, eval_dir: Path = EVAL_DIR) -> Path:
    return eval_dir / f"{day.isoformat()}-acceptance.md"


_SELFREC = re.compile(r"^## Self-recognition, (\S+)$", re.MULTILINE)


def phase0b_line(eval_dir: Path = EVAL_DIR) -> str:
    """The latest self-recognition result (Task 27 Step 6, `validity_selfrec.py`), copied
    from `phase0-*.md`, or PENDING when it has not run."""
    latest = None
    for path in sorted(eval_dir.glob("phase0-*.md")):
        text = path.read_text(encoding="utf-8")
        for match in _SELFREC.finditer(text):
            section = text[match.start():]
            nxt = section.find("\n## ", 3)
            latest = (match[1], section if nxt < 0 else section[:nxt], path.name)
    if latest is None:
        return "Phase 0b: PENDING (owner decision; not run)"
    day, section, name = latest
    counts = re.search(r"^(\d+ of \d+) picked their own", section, re.MULTILINE)
    verdict = re.search(r"^\*\*(PASS|FAIL|No verdict)", section, re.MULTILINE)
    outcome = verdict[1] if verdict else "see file"
    picked = f", {counts[1]} picked their own" if counts else ""
    return f"Phase 0b: {outcome}{picked} (self-recognition {day}, from {name})"


def _template(day: date, eval_dir: Path) -> str:
    blank = "______"
    return f"""# Acceptance, {day.isoformat()}

Spec §10. The eval scripts append their result lines at the end of this file. Re-runs on
another day write a new file.

## Phase 0b (self-recognition, spec §9)

{phase0b_line(eval_dir)}

## Step 5: two-tester manual run (spec §10.1–10.3)

Filled in by hand by the owner. Leave a blank where something was not measured.

| What | Tester 1 | Tester 2 |
|---|---|---|
| Onboarding plus practice date (target about 12 min) | {blank} | {blank} |
| First drop ready after onboarding (target about 10 min) | {blank} | {blank} |
| Interested on a trailer, persona interested back, chat opens (no other step) | {blank} | {blank} |
| Same premiere line on both phones within 1 s | {blank} | {blank} |
| Reaction shown on the other phone within about 2 s | {blank} | {blank} |
| After 10 s without Wi-Fi: rejoined at the current line, nothing duplicated | {blank} | {blank} |

Observations:

- {blank}

## Eval results
"""


def append_result(line: str, *, day: date | None = None, eval_dir: Path = EVAL_DIR) -> Path:
    """Append one result line to the day's report, creating it from the template."""
    day = day or date.today()
    path = report_path(day, eval_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(_template(day, eval_dir), encoding="utf-8")
    with path.open("a", encoding="utf-8") as file:
        file.write(f"\n- {line}\n")
    return path


# --- resumable results ---


def model_key(settings: Settings, roles: list[str]) -> str:
    """The models an eval runs on, e.g. `agent-qwen3.5-4b-q4_K_M+editor-phi4-14b`."""
    parts = [f"{role}-{getattr(settings, f'model_{role}')}" for role in roles]
    return re.sub(r"[^A-Za-z0-9._+-]", "-", "+".join(parts))


class Results:
    """One JSON object per line, each with an `item` id and a `stage`. Written as it goes.

    A run killed mid-write can leave a partial last line: it is dropped from the file, with
    a note, and that item is simply run again. A broken line anywhere else stops the run.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._rows: dict[tuple[str, str], dict] = {}
        self.dropped_partial_line = False
        if path.exists():
            self._load(path.read_bytes())
        self._from_disk = set(self._rows)

    def _load(self, data: bytes) -> None:
        lines = data.splitlines(keepends=True)
        kept = 0
        for n, line in enumerate(lines):
            if line.strip():
                try:
                    row = json.loads(line.decode("utf-8"))
                except ValueError:  # JSONDecodeError and UnicodeDecodeError both
                    if n < len(lines) - 1:
                        raise
                    with self.path.open("r+b") as file:
                        file.truncate(kept)
                    self.dropped_partial_line = True
                    print(f"Dropped a partial last line from {self.path} (a run stopped "
                          "mid-write); that item runs again.", file=sys.stderr)
                    return
                self._rows[(str(row["item"]), row["stage"])] = row
            kept += len(line)
        if data and not data.endswith(b"\n"):
            with self.path.open("ab") as file:  # so the next row starts on its own line
                file.write(b"\n")

    @classmethod
    def for_eval(cls, name: str, key: str, results_dir: Path | None = None) -> "Results":
        folder = results_dir or Settings().data_dir / "eval"
        return cls(folder / f"{name}--{key}.jsonl")

    def get(self, item, stage: str) -> dict | None:
        return self._rows.get((str(item), stage))

    def has(self, item, stage: str) -> bool:
        return (str(item), stage) in self._rows

    def put(self, item, stage: str, data: dict) -> dict:
        row = {"item": str(item), "stage": stage, **data}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(row, ensure_ascii=False) + "\n")
        self._rows[(str(item), stage)] = row
        return row

    def stage(self, stage: str) -> dict[str, dict]:
        return {item: row for (item, s), row in self._rows.items() if s == stage}

    def reused(self, items, stage: str | None = None) -> int:
        """How many of `items` had a result (of `stage`, or of any stage) on disk when this
        run started: work an earlier run did and this one did not repeat."""
        return sum(1 for item in items if any(
            k[0] == str(item) and (stage is None or k[1] == stage) for k in self._from_disk))

    def reuse_note(self, items, stage: str | None = None) -> str:
        items = list(items)
        return f"{self.reused(items, stage)} of {len(items)} items reused from earlier results"


# --- model calls that survive a crashed llama-server ---


def is_load_failure(exc: BaseException) -> bool:
    """A model that could not be reached or loaded: retry. Anything else is not."""
    if isinstance(exc, httpx.TransportError):
        return True
    return isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code >= 500


async def with_retries[T](
    call: Callable[[], Awaitable[T]],
    *,
    attempts: int = ATTEMPTS,
    first_wait: float = FIRST_WAIT_SECONDS,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    on_retry: Callable[[int, BaseException], None] | None = None,
) -> T:
    """`call()`, tried again after a load failure: waits of 5, 10, 20, 40 and 80 s."""
    for attempt in range(1, attempts + 1):
        try:
            return await call()
        except Exception as exc:
            if attempt == attempts or not is_load_failure(exc):
                raise
            if on_retry:
                on_retry(attempt, exc)
            log.warning("model call failed (%s), attempt %d of %d", type(exc).__name__,
                        attempt, attempts)
            await sleep(first_wait * 2 ** (attempt - 1))
    raise AssertionError("unreachable")


class RetryingLLM:
    """An `LLM` that retries each call on a load failure. `retries` counts the retries."""

    def __init__(self, llm, *, attempts: int = ATTEMPTS, first_wait: float = FIRST_WAIT_SECONDS,
                 sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep) -> None:
        self._llm = llm
        self._kw = {"attempts": attempts, "first_wait": first_wait, "sleep": sleep,
                    "on_retry": self._count}
        self.retries = 0

    def _count(self, attempt: int, exc: BaseException) -> None:
        self.retries += 1

    async def generate_json(self, role, messages, schema, *, images=None):
        return await with_retries(
            lambda: self._llm.generate_json(role, messages, schema, images=images), **self._kw
        )

    async def generate_text(self, role, messages):
        return await with_retries(lambda: self._llm.generate_text(role, messages), **self._kw)


@asynccontextmanager
async def gateway(settings: Settings):
    """The real Ollama gateway, with retries."""
    from pebblin_core.llm.gateway import OllamaGateway

    async with httpx.AsyncClient() as http:
        yield RetryingLLM(OllamaGateway(settings, http))


# --- the eval database ---


def eval_dsn(settings: Settings, name: str = "pebblin_eval") -> str:
    """The eval database on the same server as the app's, never the app's own."""
    from psycopg.conninfo import make_conninfo

    return make_conninfo(settings.database_url, dbname=name)


async def prepare_eval_database(dsn: str) -> None:
    """Create the database if missing, migrate it, and empty every table. Only a database
    named `pebblin_eval...` or `pebblin_test...` is ever emptied."""
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    from pebblin_core.db import migrate

    name = conninfo_to_dict(dsn)["dbname"]
    if not re.match(r"^pebblin_(eval|test)", name):
        raise SystemExit(f"refusing to empty database {name!r}: not an eval or test database")
    maintenance = make_conninfo(dsn, dbname="postgres")
    async with await psycopg.AsyncConnection.connect(maintenance, autocommit=True) as conn:
        cur = await conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,))
        if not await cur.fetchone():
            await conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
        await migrate(conn)
        cur = await conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
            "AND tablename NOT IN ('schema_migrations', 'spatial_ref_sys')"
        )
        tables = sql.SQL(", ").join(sql.Identifier(n) for (n,) in await cur.fetchall())
        await conn.execute(sql.SQL("TRUNCATE {} RESTART IDENTITY CASCADE").format(tables))


# --- small things ---


def load_yaml(path: Path):
    import yaml

    return yaml.safe_load(path.read_text(encoding="utf-8"))


def verdict_line(name: str, passed: bool | None, detail: str) -> str:
    word = {True: "PASS", False: "FAIL", None: "NO VERDICT"}[passed]
    return f"{name}: {word}: {detail}"


class Clock:
    """Wall time in seconds, replaceable in tests."""

    def __init__(self, now: Callable[[], float] = time.monotonic) -> None:
        self.now = now
