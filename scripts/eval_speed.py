"""Spec 10.4 and 10.1, speed: `uv run python scripts/eval_speed.py`.

Runs the real worker (its job handlers and its tick) against the `pebblin_eval_speed`
database, on the real models, with nothing else using the GPU:

1. **Premiere ready** (spec 10.4). Two people with fresh date cards say they're interested in
   each other; the clock starts when their chat opens and stops when the editor's review is
   saved, the moment the app shows "premiere ready". That covers every turn, the swap to the
   editor model and the editor's pass. The agent model is loaded before each clock starts,
   so each run has the same one swap. 3 runs by default.
   PASS: every run is ready within 6 minutes.
2. **First drop** (spec 10.1, reported). A new tester confirms their card (`drop.first` is
   queued, as the confirm route does) with 5 AI personas to pick from. The clock stops when
   the drop is delivered. It is compared with the ETA the app shows: `first_drop_eta` read
   right after the job is queued, and again once the people are picked (the drop row
   exists, its dates not yet prepared). The tester's vectors refresh is queued first, as
   the route does; the embedder is loaded before the clock. The spec's aim is
   "about 10 minutes"; the ETA formula is `drops.eta_minutes` (p50 turn time
   `p50_turn_seconds`, `editor_swap_seconds`, `trailer_seconds` per trailer).

    uv run python scripts/eval_speed.py             # 3 premieres, then the first drop
    uv run python scripts/eval_speed.py --limit 1   # smoke: 1 premiere, a 1-pick first drop

Each run's time is kept in `<data_dir>/eval/eval_speed--<models>.jsonl` as it finishes, so a
re-run measures only what is missing. The eval database is emptied before every run.
"""

import argparse
import asyncio
import statistics
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime

import eval_common
from pebblin_core.config import Settings
from pebblin_core.persona.card import DateCard

PREMIERES = 3
PASS_SECONDS = 6 * 60
FIRST_DROP_TARGET_MINUTES = 10
PERSONAS = 5
TIMEOUT_SECONDS = 45 * 60
CARDS = eval_common.FIXTURES / "eval_cards.yaml"
BORN = date(1997, 3, 2)
LAT, LON = 19.0760, 72.8777  # Mumbai


def load_cards() -> list[DateCard]:
    return [DateCard.model_validate(c) for c in eval_common.load_yaml(CARDS)]


# --- seeding ---


async def make_person(conn, name: str, card: DateCard, *, gender: str, wants: str,
                      synthetic: bool, km: float = 1.0) -> int:
    """An onboarded user in Mumbai, aged 29, in Scout mode, with a fresh date card (`card`'s
    content under the hash of their profile as it is now, so no card build runs) and the
    same vectors as everyone, so the picks can suggest anyone."""
    from pgvector import Vector
    from psycopg.rows import tuple_row
    from psycopg.types.json import Jsonb

    from pebblin_core.persona.build import current_input_hash

    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "INSERT INTO users (username, pin_hash, is_synthetic, first_name, gender, interested_in, "
        "birth_date, age_min, age_max, max_km, geo, ai_mode, onboarding_complete) "
        "VALUES (%s, 'x', %s, %s, %s, %s, %s, 20, 40, 50, %s, 'scout', true) RETURNING id",
        (f"speed-{name.lower()}-{time.monotonic_ns()}", synthetic, name, gender, [wants], BORN,
         f"SRID=4326;POINT({LON} {LAT + km / 111})"),
    )
    (uid,) = await cur.fetchone()
    axis = Vector([1.0] + [0.0] * 1023)
    await cur.execute(
        "INSERT INTO user_vectors (user_id, self_vec, seek_vec) VALUES (%s, %s, %s)",
        (uid, axis, axis),
    )
    card_hash = await current_input_hash(conn, uid)
    card = card.model_copy(update={"first_name": name, "hash": card_hash, "version": 1})
    await cur.execute(
        "INSERT INTO date_cards (user_id, version, card, hash) VALUES (%s, 1, %s, %s)",
        (uid, Jsonb(card.model_dump()), card_hash),
    )
    return uid


# --- driving the worker ---


@dataclass
class Worker:
    pool: object
    deps: object
    tick_every: float
    idle: float
    now: Callable[[], float] = time.monotonic

    async def until(self, done: Callable[[object], Awaitable[bool]],
                    timeout: float = TIMEOUT_SECONDS) -> float:
        """Run jobs one at a time, and the tick every `tick_every` seconds, as the worker
        does, until `done(conn)`. Returns the seconds taken."""
        from pebblin_worker.main import run_once
        from pebblin_worker.scheduler import tick

        start = self.now()
        last_tick = None
        while True:
            async with self.pool.connection() as conn:
                if await done(conn):
                    return self.now() - start
            if self.now() - start > timeout:
                raise TimeoutError(f"not done after {timeout:.0f} s")
            if last_tick is None or self.now() - last_tick >= self.tick_every:
                await tick(self.pool, self.deps, datetime.now(UTC))
                last_tick = self.now()
            if not await run_once(self.pool, self.deps, "eval-speed"):
                await asyncio.sleep(self.idle)


async def _one(conn, query: str, params) -> object:
    from psycopg.rows import tuple_row

    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(query, params)
    row = await cur.fetchone()
    return None if row is None else row[0]


async def time_premiere(worker: Worker, cards: list[DateCard], n: int) -> dict:
    """Seconds from the chat opening to the editor's review being saved."""
    from pebblin_core.matching.intents import act

    half = len(cards) // 2
    async with worker.pool.connection() as conn:
        a = await make_person(conn, cards[n % half].first_name, cards[n % half],
                              gender="woman", wants="man", synthetic=False)
        b = await make_person(conn, cards[half + n % half].first_name, cards[half + n % half],
                              gender="man", wants="woman", synthetic=False)
        await act(conn, a, b, "interested", settings=worker.deps.settings)
        opened = await act(conn, b, a, "interested", settings=worker.deps.settings)
        if opened.chat_id is None:
            raise RuntimeError("the chat did not open")
        date_id = await _one(conn, "SELECT id FROM dates WHERE chat_id = %s AND kind = "
                             "'premiere'", (opened.chat_id,))

    async def ready(conn) -> bool:
        return bool(await _one(conn, "SELECT 1 FROM premiere_reviews WHERE date_id = %s",
                               (date_id,)))

    seconds = await worker.until(ready)
    async with worker.pool.connection() as conn:
        turns = await _one(conn, "SELECT count(*) FROM date_turns WHERE date_id = %s",
                           (date_id,))
    return {"seconds": seconds, "turns": turns}


async def time_first_drop(worker: Worker, cards: list[DateCard], personas: int) -> dict:
    """Seconds from `drop.first` being queued to the drop being delivered, and the ETAs."""
    from pebblin_core.drops import first_drop_eta
    from pebblin_core.jobs import Priority, enqueue
    from pebblin_core.persona.refresh import request_vectors_refresh

    half = len(cards) // 2
    settings = worker.deps.settings
    async with worker.pool.connection() as conn:
        tester = await make_person(conn, "Tess", cards[0], gender="woman", wants="man",
                                   synthetic=False)
        for k in range(personas):
            card = cards[half + k % half]
            await make_person(conn, card.first_name, card, gender="man", wants="woman",
                              synthetic=True, km=1 + k)
        # What /me/date-card/confirm queues.
        await request_vectors_refresh(conn, tester)
        await enqueue(conn, "drop.first", {"user_id": tester}, Priority.DROP_PREP,
                      dedupe_key=f"first-drop:{tester}")
        eta_queued = await first_drop_eta(conn, tester, settings)

    seen: dict = {}

    async def delivered(conn) -> bool:
        if "eta_picked" not in seen and await _one(
            conn, "SELECT prepared_at IS NULL FROM drops WHERE user_id = %s", (tester,)
        ):
            seen["eta_picked"] = await first_drop_eta(conn, tester, settings)
            seen["dates"] = await _one(
                conn, "SELECT count(*) FROM drop_items WHERE user_id = %s AND date_id IS NOT "
                "NULL", (tester,))
        return bool(await _one(conn, "SELECT delivered_at IS NOT NULL FROM drops WHERE "
                               "user_id = %s", (tester,)))

    seconds = await worker.until(delivered)
    async with worker.pool.connection() as conn:
        trailers = await _one(
            conn, "SELECT count(*) FROM drop_items WHERE user_id = %s AND status = 'trailer'",
            (tester,))
    return {"seconds": seconds, "eta_queued": eta_queued, "eta_picked": seen.get("eta_picked"),
            "dates": seen.get("dates"), "trailers": trailers}


# --- scoring ---


def premiere_verdict(runs: list[dict]) -> tuple[str, bool | None]:
    if not runs:
        return eval_common.verdict_line("eval_speed premiere (§10.4)", None, "no runs"), None
    seconds = [r["seconds"] for r in runs]
    passed = max(seconds) <= PASS_SECONDS
    listed = ", ".join(f"{s / 60:.1f}" for s in seconds)
    detail = (f"{len(seconds)} premieres, chat open to ready in {listed} min (median "
              f"{statistics.median(seconds) / 60:.1f}, worst {max(seconds) / 60:.1f}; pass mark "
              f"{PASS_SECONDS / 60:.0f} min each), including the editor and its model swap")
    return eval_common.verdict_line("eval_speed premiere (§10.4)", passed, detail), passed


def first_drop_line(run: dict | None, settings: Settings) -> str:
    from pebblin_core.drops import eta_minutes

    if run is None:
        return "eval_speed first drop (§10.1): not measured"
    minutes = run["seconds"] / 60
    parts = [f"delivered {minutes:.1f} min after drop.first was queued "
             f"({run['dates']} short dates, {run['trailers']} trailers; aim about "
             f"{FIRST_DROP_TARGET_MINUTES} min)"]
    for label, eta in (("ETA when queued", run["eta_queued"]),
                       # Rows stored before the rename (the smoke's) say eta_prepared.
                       ("ETA once picked", run.get("eta_picked", run.get("eta_prepared")))):
        if eta is not None:
            parts.append(f"{label} {eta} min (off by {minutes - eta:+.1f} min, "
                         f"{minutes / eta:.2f}x)")
    parts.append(
        f"formula with 5 dates: {eta_minutes(settings, 5, 5)} min from p50 "
        f"{settings.p50_turn_seconds} s, swap {settings.editor_swap_seconds} s, trailer "
        f"{settings.trailer_seconds} s")
    return "eval_speed first drop (§10.1, reported): " + "; ".join(parts)


# --- running ---


async def warm_agent(llm) -> None:
    """Load the agent model before a clock starts: the GPU otherwise idle, model ready."""
    from pebblin_core.dates.engine import TurnOutput
    from pebblin_core.llm.types import Role

    await llm.generate_json(Role.AGENT, [
        {"role": "system", "content": "Reply as JSON."},
        {"role": "user", "content": "Say hello in one short sentence."},
    ], TurnOutput)


async def loaded_models(settings: Settings) -> list[str]:
    import httpx

    try:
        async with httpx.AsyncClient(timeout=10) as http:
            data = (await http.get(f"{settings.ollama_url}/api/ps")).json()
        return [m["name"] for m in data.get("models", [])]
    except Exception as exc:  # reported, never fatal
        return [f"(could not read /api/ps: {type(exc).__name__})"]


async def amain(args) -> int:
    from pebblin_core.db import get_pool
    from pebblin_core.persona.vectors import BgeM3Embedder
    from pebblin_worker.handlers import Deps, load_turn_guards
    from pebblin_worker.main import IDLE_SECONDS, TICK_SECONDS

    base = Settings()
    dsn = eval_common.eval_dsn(base, "pebblin_eval_speed")
    settings = base.model_copy(update={"database_url": dsn})
    results = eval_common.Results.for_eval(
        "eval_speed", eval_common.model_key(base, ["agent", "editor"]))
    cards = load_cards()
    premieres = min(args.limit or PREMIERES, PREMIERES)
    personas = min(args.limit or PERSONAS, PERSONAS)
    print(f"Results: {results.path}")
    print("Loading the CPU guard models (before any clock starts)...")
    guards = await asyncio.to_thread(load_turn_guards)
    embedder = BgeM3Embedder(data_dir=base.data_dir)
    await asyncio.to_thread(embedder.embed, ["warm"])
    async with eval_common.gateway(base) as llm:
        deps = Deps(settings, llm=llm, turn_guards=guards, embedder=embedder)
        for n in range(premieres):
            if results.has(n, "premiere"):
                continue
            await eval_common.prepare_eval_database(dsn)
            pool = await get_pool(settings)
            try:
                await warm_agent(llm)
                before = await loaded_models(base)
                print(f"premiere {n + 1} of {premieres}; loaded before: {before}")
                run = await time_premiere(Worker(pool, deps, TICK_SECONDS, IDLE_SECONDS),
                                          cards, n)
                run["loaded_before"] = before
                results.put(n, "premiere", run)
                print(f"  ready in {run['seconds'] / 60:.1f} min ({run['turns']} turns)")
            finally:
                await pool.close()
        key = f"personas-{personas}"
        if not results.has(key, "first_drop"):
            await eval_common.prepare_eval_database(dsn)
            pool = await get_pool(settings)
            try:
                await warm_agent(llm)
                print(f"first drop with {personas} personas; loaded before: "
                      f"{await loaded_models(base)}")
                run = await time_first_drop(Worker(pool, deps, TICK_SECONDS, IDLE_SECONDS),
                                            cards, personas)
                results.put(key, "first_drop", run)
            finally:
                await pool.close()
        if llm.retries:
            print(f"Model calls retried after load failures: {llm.retries}")
    runs = [results.get(n, "premiere") for n in range(premieres)]
    premiere_line, passed = premiere_verdict(runs)
    drop_line = first_drop_line(results.get(key, "first_drop"), base)
    premiere_line += f"; {results.reuse_note(range(premieres), 'premiere')}"
    drop_line += f"; {results.reuse_note([key], 'first_drop')}"
    smoke = f" (--limit {args.limit}: a smoke run, not the acceptance test)" if args.limit else ""
    for line in (premiere_line + smoke, drop_line + smoke):
        print(line)
        if not args.no_report:
            eval_common.append_result(line)
    return 0 if passed else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--limit", type=int,
                        help=f"N premieres (of {PREMIERES}) and N first-drop picks (of {PERSONAS})")
    parser.add_argument("--no-report", action="store_true", help="do not append to docs/eval")
    return asyncio.run(amain(parser.parse_args(argv)))


if __name__ == "__main__":
    from pebblin_core.config import Settings
    from pebblin_core.models import force_offline
    from pebblin_core.winloop import use_selector_loop

    force_offline(Settings().data_dir)  # the CPU models load from disk, never the Hub
    use_selector_loop()
    sys.exit(main())
