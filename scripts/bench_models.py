"""Benchmark the local models and write `docs/eval/model-bench.md`.

    uv run python scripts/bench_models.py             # measure, then write the report
    uv run python scripts/bench_models.py --render    # rewrite the report from saved numbers
    uv run python scripts/bench_models.py --fresh     # forget saved numbers first

Numbers are saved after every section to `<data_dir>/bench/results.json`, so a run that
stops part way carries on where it left off. Needs Ollama with the models already pulled;
nothing is downloaded. Takes about an hour on an 8 GB GPU.
"""

import argparse
import asyncio
import io
import json
import logging
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from random import Random

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("HF_HOME", "C:/dev/pebblin-data/models")
os.environ.setdefault("HF_HUB_OFFLINE", "1")

import httpx
from pydantic import BaseModel, Field, conint

from pebblin_core.config import Settings
from pebblin_core.dates.engine import StoredTurn, TurnGuards, TurnOutput, next_turn, stop_reason
from pebblin_core.dates.prompts import build_messages, render_card
from pebblin_core.dates.scenarios import make_spec
from pebblin_core.llm.gateway import ROLE_OPTIONS, TIMEOUT_SECONDS, OllamaGateway
from pebblin_core.llm.types import LLMOutputError, Role
from pebblin_core.persona.card import DateCard
from pebblin_core.winloop import use_selector_loop

log = logging.getLogger("bench")

AGENTS = ["qwen3:8b", "qwen3.5:9b"]
SMALL_AGENT = "qwen3.5:4b-q4_K_M"  # only if neither candidate meets the bar
EDITORS = ["mistral-nemo:12b", "phi4:14b"]
SMALL_EDITOR = "qwen3:8b"  # only if neither candidate meets the bar
VLM = "qwen3-vl:4b"

AGENT_LIMIT_S = 6.0  # p95 of one agent call at turn 20
EDITOR_LIMIT_S = 60.0  # one premiere review over 20 turns
AGENT_SAMPLES = 25
EDITOR_SAMPLES = 5
SHORT_DATES = 3
FOREIGN_WAIT_MAX_S = 45 * 60
# Task 8's model tests, run with the real editor (branch task-8), not by this script.
CLAIM_CHECK = {
    "mistral-nemo:12b": 'failed 4 of 4: invented shared traits ("similar sense of humour"), '
                        "so trailers fell back to a generic line",
    "phi4:14b": "passed 2 of 2 on the first try, with specific text",
}
CLAIM_CHECK_PASSED = {"phi4:14b"}


# --- pure helpers (tested in tests/core/test_bench_models.py) ---


def percentile(values: list[float], q: float) -> float:
    """Linear interpolation between the two nearest ranks."""
    if not values:
        raise ValueError("no values")
    ordered = sorted(values)
    at = (len(ordered) - 1) * q / 100
    low = int(at)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (at - low)


def md_table(headers: list[str], rows: list[list]) -> str:
    def cell(value) -> str:
        if value is None:
            return "–"
        return f"{value:.1f}" if isinstance(value, float) else str(value)

    lines = [f"| {' | '.join(headers)} |", "|" + "---|" * len(headers)]
    lines += [f"| {' | '.join(cell(v) for v in row)} |" for row in rows]
    return "\n".join(lines)


def choose(rows: list[dict], limit: float) -> tuple[str, bool]:
    """Among models whose `bar` is within the limit, the lowest `rank`; and True. If none
    is, the model with the lowest `bar`, and False."""
    within = [r for r in rows if r["bar"] <= limit]
    if within:
        return min(within, key=lambda r: r["rank"])["model"], True
    return min(rows, key=lambda r: r["bar"])["model"], False


def choose_editor(rows: list[dict], limit: float) -> tuple[str, bool]:
    """Claim-check quality comes before latency: a model that passed Task 8's check is
    picked whenever one was measured, even if it misses the latency limit."""
    trusted = [r for r in rows if r["model"] in CLAIM_CHECK_PASSED]
    return choose(trusted or rows, limit)


def is_verbatim(responses: list[str], turn: int, text: str) -> bool:
    return (
        0 <= turn < len(responses)
        and bool(text.strip())
        and text.strip().lower() in responses[turn].lower()
    )


def foreign(loaded: list[dict], mine: set[str]) -> list[str]:
    return [m["name"] for m in loaded if m["name"] not in mine]


# --- the GPU and Ollama ---


def vram_used_mib() -> int:
    out = subprocess.run(
        ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
        capture_output=True, text=True, check=True,
    )
    return int(out.stdout.split()[0])


class Ollama:
    def __init__(self, url: str, http: httpx.AsyncClient) -> None:
        self.url, self.http = url, http

    async def ps(self) -> list[dict]:
        response = await self.http.get(f"{self.url}/api/ps", timeout=30)
        response.raise_for_status()
        return response.json()["models"]

    async def unload(self, model: str) -> None:
        response = await self.http.post(
            f"{self.url}/api/generate", json={"model": model, "keep_alive": 0}, timeout=120
        )
        response.raise_for_status()

    async def installed(self) -> dict[str, dict]:
        response = await self.http.get(f"{self.url}/api/tags", timeout=30)
        response.raise_for_status()
        return {m["name"]: m for m in response.json()["models"]}

    async def placement(self, model: str) -> dict:
        """How much of a loaded model sits on the GPU, and the VRAM in use."""
        for m in await self.ps():
            if m["name"] == model:
                return {
                    "gpu_percent": round(100 * m["size_vram"] / m["size"]),
                    "size_gb": round(m["size"] / 1e9, 1),
                    "vram_mib": vram_used_mib(),
                }
        return {"gpu_percent": None, "size_gb": None, "vram_mib": vram_used_mib()}


class Bench:
    """Saved numbers, plus the contention rules."""

    def __init__(self, ollama: Ollama, out: Path) -> None:
        self.ollama, self.path = ollama, out / "results.json"
        self.results: dict = {"sections": {}, "contention": []}
        if self.path.exists():
            self.results = json.loads(self.path.read_text(encoding="utf-8"))
        self.ours: set[str] = set()

    def save(self) -> None:
        self.path.write_text(json.dumps(self.results, indent=1), encoding="utf-8")

    def note(self, text: str) -> None:
        log.warning("contention: %s", text)
        self.results["contention"].append(f"{datetime.now():%H:%M:%S} {text}")
        self.save()

    async def clear_gpu(self, section: str) -> None:
        """Wait until no model is resident. Ours are unloaded after every section, so
        anything still loaded was loaded by someone else."""
        started = time.monotonic()
        waiting = False
        while others := foreign(await self.ollama.ps(), set()):
            if not waiting:
                self.note(f"before {section}: waiting for {', '.join(others)}")
                waiting = True
            if time.monotonic() - started > FOREIGN_WAIT_MAX_S:
                self.note(f"before {section}: still resident after 45 min, going ahead")
                break
            await asyncio.sleep(30)
        if waiting:
            self.note(f"before {section}: waited {time.monotonic() - started:.0f} s")

    async def unload_ours(self) -> None:
        for m in await self.ollama.ps():
            if m["name"] in self.ours:
                await self.ollama.unload(m["name"])
        for _ in range(60):
            if not {m["name"] for m in await self.ollama.ps()} & self.ours:
                return
            await asyncio.sleep(1)

    async def section(self, key: str, run) -> dict:
        """Saved result, or run it; run again (twice at most) if someone else's model
        appeared while it ran."""
        if key in self.results["sections"]:
            return self.results["sections"][key]
        for attempt in (1, 2, 3):
            await self.clear_gpu(key)
            log.info("section %s (attempt %d)", key, attempt)
            try:
                result = await run()
                others = foreign(await self.ollama.ps(), self.ours)
            except httpx.HTTPStatusError as error:
                # Seen on this laptop: llama-server dies with a CUDA error while loading.
                self.note(f"{key}: Ollama returned {error.response.status_code} "
                          f"(attempt {attempt})")
                if attempt == 3:
                    raise
                await asyncio.sleep(60)
                continue
            finally:
                await self.unload_ours()
            result["contended"] = bool(others)
            if not others:
                break
            self.note(f"during {key}: {', '.join(others)} was loaded (attempt {attempt})")
        self.results["sections"][key] = result
        self.save()
        return result


class Recorder(OllamaGateway):
    """The real gateway, keeping each attempt's wall time and Ollama's own counters."""

    def __init__(self, settings: Settings, http: httpx.AsyncClient) -> None:
        super().__init__(settings, http)
        self.attempts: list[dict] = []
        self._body: dict = {}
        http.event_hooks["response"].append(self._capture)

    async def _capture(self, response: httpx.Response) -> None:
        if response.request.url.path == "/api/chat":
            await response.aread()
            self._body = response.json() if response.is_success else {}

    async def _chat(self, role, messages, **extra) -> str:
        started = time.perf_counter()
        content = await super()._chat(role, messages, **extra)
        wall = time.perf_counter() - started
        try:
            json.loads(content)
            parsed = True
        except ValueError:
            parsed = False
        body = self._body
        self.attempts.append({
            "wall": wall,
            "parsed": parsed,
            "load_s": body.get("load_duration", 0) / 1e9,
            "prompt_s": body.get("prompt_eval_duration", 0) / 1e9,
            "prompt_tokens": body.get("prompt_eval_count"),
            "output_tokens": body.get("eval_count"),
        })
        return content


async def timed(llm: Recorder, role: Role, messages: list, schema: type[BaseModel]) -> dict:
    """One product call (with the gateway's own retries): wall time and validity."""
    before = len(llm.attempts)
    started = time.perf_counter()
    try:
        value = await llm.generate_json(role, messages, schema)
    except LLMOutputError:
        value = None
    wall = time.perf_counter() - started
    attempts = llm.attempts[before:]
    return {"wall": wall, "value": value, "attempts": attempts, "valid": value is not None}


def summarise(calls: list[dict]) -> dict:
    attempts = [a for c in calls for a in c["attempts"]]
    walls = [c["wall"] for c in calls]
    return {
        "n": len(calls),
        "p50": percentile(walls, 50),
        "p95": percentile(walls, 95),
        "max": max(walls),
        "walls": [round(w, 2) for w in walls],
        "attempts": len(attempts),
        "schema_valid_attempts": sum(c["valid"] for c in calls),
        "parsed_attempts": sum(a["parsed"] for a in attempts),
        "prompt_tokens": percentile([a["prompt_tokens"] or 0 for a in attempts], 50),
        "output_tokens": percentile([a["output_tokens"] or 0 for a in attempts], 50),
        "reloads": sum(a["load_s"] > 1 for a in attempts),
    }


def uncached(messages: list, nonce: str) -> list:
    """The same prompt with a different first line, so Ollama can't reuse its KV cache."""
    system = messages[0]
    return [{**system, "content": f"(session {nonce})\n{system['content']}"}, *messages[1:]]


# --- synthetic people ---

CARD_A = DateCard(
    first_name="Asha",
    age_band="25–29",
    region="Bandra, Mumbai",
    interests=["filter coffee", "trekking", "indie music", "street food", "pottery"],
    prompts=[
        {"question": "My perfect Sunday",
         "answer": "A slow breakfast, a long walk by the sea, then getting clay everywhere."},
        {"question": "A travel story I keep telling",
         "answer": "I missed the last bus out of Hampi and ended up at a stranger's wedding."},
        {"question": "I'm looking for someone who", "answer": "Asks a second question."},
        {"question": "I'll happily argue about", "answer": "Whether Mumbai rain is romantic."},
    ],
    quickfire=[
        {"left": "plan it", "right": "wing it", "choice": "right"},
        {"left": "early mornings", "right": "late nights", "choice": "left"},
        {"left": "chai", "right": "coffee", "choice": "right"},
        {"left": "mountains", "right": "beach", "choice": "left"},
        {"left": "night in", "right": "night out", "choice": "right"},
        {"left": "texting", "right": "calling", "choice": "right"},
        {"left": "a book", "right": "a film", "choice": "left"},
        {"left": "cooking at home", "right": "ordering in", "choice": "left"},
        {"left": "dogs", "right": "cats", "choice": "left"},
        {"left": "a big group", "right": "a few close people", "choice": "right"},
        {"left": "street food", "right": "a sit-down dinner", "choice": "left"},
        {"left": "the long train ride", "right": "the quick flight", "choice": "left"},
        {"left": "a full itinerary", "right": "wandering around", "choice": "right"},
        {"left": "rainy days", "right": "sunny days", "choice": "left"},
        {"left": "silly banter", "right": "deep conversations", "choice": "left"},
    ],
    pet_peeves=["Being late without saying so", "One-word replies", "Phones out at the table"],
    hot_takes=["Vada pav beats any burger", "Monsoon treks are better than winter ones"],
    dealbreakers={"kids": "open", "smoking": "no", "intent": "long_term"},
    topics={"work": "I design apps for a small studio", "family": "general",
            "fitness": "Weekend treks, not the gym"},
    style_summary="Warm, quick, a little teasing. Short sentences.",
    style_notes=["Uses 'honestly' a lot", "Asks what the other person would pick"],
    version=1,
    hash="bench-a",
)
CARD_B = DateCard(
    first_name="Rohan",
    age_band="30–34",
    region="Powai, Mumbai",
    interests=["cricket", "cooking", "old Hindi songs", "board games"],
    prompts=[
        {"question": "A green flag I always notice",
         "answer": "Someone who is kind to the waiter when the order is wrong."},
        {"question": "My simple pleasures",
         "answer": "A pot of biryani that took four hours and a match that goes to the last over."},
        {"question": "This weekend you'll probably find me",
         "answer": "Losing at Catan and blaming the dice."},
    ],
    quickfire=[
        {"left": "plan it", "right": "wing it", "choice": "left"},
        {"left": "early mornings", "right": "late nights", "choice": "right"},
        {"left": "chai", "right": "coffee", "choice": "left"},
        {"left": "mountains", "right": "beach", "choice": "right"},
        {"left": "night in", "right": "night out", "choice": "left"},
        {"left": "texting", "right": "calling", "choice": "left"},
        {"left": "a book", "right": "a film", "choice": "right"},
        {"left": "cooking at home", "right": "ordering in", "choice": "left"},
        {"left": "dogs", "right": "cats", "choice": "right"},
        {"left": "a big group", "right": "a few close people", "choice": "right"},
        {"left": "street food", "right": "a sit-down dinner", "choice": "right"},
        {"left": "the long train ride", "right": "the quick flight", "choice": "right"},
        {"left": "a full itinerary", "right": "wandering around", "choice": "left"},
        {"left": "rainy days", "right": "sunny days", "choice": "right"},
        {"left": "silly banter", "right": "deep conversations", "choice": "right"},
    ],
    pet_peeves=["Cancelling at the last minute", "Loud chewing", "Spoilers"],
    hot_takes=["Test cricket is the only real cricket"],
    dealbreakers={"kids": "want", "smoking": "no", "intent": "long_term"},
    topics={"work": "general", "food": "I cook properly on Sundays"},
    style_summary="Dry, thoughtful, takes a moment before joking.",
    style_notes=["Understates things"],
    version=1,
    hash="bench-b",
)
NEVER_SHARE_A = ["Infosys", "Meera Kulkarni"]
NEVER_SHARE_B = ["HDFC Bank"]


# --- guards ---


class Timer:
    seconds = 0.0

    def wrap(self, fn):
        def timed_fn(*args):
            started = time.perf_counter()
            try:
                return fn(*args)
            finally:
                self.seconds += time.perf_counter() - started

        return timed_fn


class Timed:
    def __init__(self, **methods) -> None:
        self.__dict__.update(methods)


def load_guards(timer: Timer) -> TurnGuards:
    from pebblin_core.guards.injection import InjectionClassifier
    from pebblin_core.guards.output import OutputChecker
    from pebblin_core.guards.pii import CompositePiiDetector, MlPiiDetector, RegexPiiDetector
    from pebblin_core.guards.toxicity import ToxicityClassifier

    injection = InjectionClassifier(device="cpu")
    toxicity = ToxicityClassifier(device="cpu")
    checker = OutputChecker(CompositePiiDetector(RegexPiiDetector(), MlPiiDetector(device="cpu")))
    warm = "Honestly, I'd take the train to Lonavala."
    injection.score(warm)
    toxicity.score(warm)
    checker.check(warm, NEVER_SHARE_A)
    return TurnGuards(
        checker=Timed(check=timer.wrap(checker.check)),
        injection=Timed(score=timer.wrap(injection.score)),
        toxicity=Timed(score=timer.wrap(toxicity.score)),
    )


# --- agent measurements ---


async def one_date(llm: Recorder, guards: TurnGuards, timer: Timer, spec, seed: int):
    """A real date turn by turn, as the worker runs it, timing each turn."""
    history: list[StoredTurn] = []
    turns: list[dict] = []
    while stop_reason(spec, history) is None:
        guard_before, calls_before = timer.seconds, len(llm.attempts)
        started = time.perf_counter()
        turn = await next_turn(
            llm, guards, spec, CARD_A, CARD_B, NEVER_SHARE_A, NEVER_SHARE_B, history,
            Random(f"{seed}:{len(history)}"),
        )
        total = time.perf_counter() - started
        history.append(turn)
        attempts = llm.attempts[calls_before:]
        turns.append({
            "kind": spec.kind,
            "total": total,
            "guard": timer.seconds - guard_before,
            "calls": len(attempts),
            "fallback": turn.fallback,
            "events": turn.guard_events,
            "reloads": sum(a["load_s"] > 1 for a in attempts),
        })
        log.info("%s turn %d: %.1fs (guards %.2fs) %s", spec.kind, turn.idx, total,
                 turns[-1]["guard"], turn.guard_events)
    return history, turns


async def product_turns(llm: Recorder, guards: TurnGuards, timer: Timer, model: str) -> dict:
    """One 20-turn premiere and a few short dates with the real CPU guards."""
    await llm.generate_text(Role.AGENT, [{"role": "user", "content": "Reply with: ok"}])
    premiere = make_spec("premiere", Random(5), CARD_A, CARD_B, scenario="weekend_trip")
    premiere = premiere.model_copy(update={"min_turns": premiere.max_turns})
    before = len(llm.attempts)
    transcript, turns = await one_date(llm, guards, timer, premiere, 5)
    for seed in range(SHORT_DATES):
        spec = make_spec("short", Random(100 + seed), CARD_A, CARD_B)
        _, more = await one_date(llm, guards, timer, spec, 100 + seed)
        turns += more
    attempts = llm.attempts[before:]
    valid = 0
    events: dict[str, int] = {}
    for t in turns:
        for event in t["events"]:
            events[event] = events.get(event, 0) + 1
        # Each engine attempt that didn't end `invalid_output` held one schema-valid reply.
        rejected = [e for e in t["events"] if e != "injection" and e != "invalid_output"]
        valid += len(rejected) + (0 if t["fallback"] else 1)
    with_guards = [t["total"] for t in turns]
    without = [t["total"] - t["guard"] for t in turns]
    return {
        "model": model,
        "n": len(turns),
        "p50": percentile(with_guards, 50),
        "p95": percentile(with_guards, 95),
        "p50_without_guards": percentile(without, 50),
        "p95_without_guards": percentile(without, 95),
        "guard_p50": percentile([t["guard"] for t in turns], 50),
        "p50_premiere": percentile([t["total"] for t in turns if t["kind"] == "premiere"], 50),
        "p50_short": percentile([t["total"] for t in turns if t["kind"] == "short"], 50),
        "attempts": len(attempts),
        "schema_valid_attempts": valid,
        "parsed_attempts": sum(a["parsed"] for a in attempts),
        "retried_turns": sum(t["calls"] > 1 for t in turns),
        "fallbacks": sum(t["fallback"] for t in turns),
        "events": events,
        "reloads": sum(t["reloads"] for t in turns),
        "turns": turns,
        "transcript": [t.model_dump() for t in transcript],
    }


async def raw_latency(llm: Recorder, model: str, history: list[StoredTurn]) -> dict:
    """Cold load, then one agent call at turn 1 and at turn 20, many times, uncached."""
    spec = make_spec("premiere", Random(5), CARD_A, CARD_B, scenario="weekend_trip")
    first = build_messages(spec, "a", CARD_A, [], {}, set())
    thoughts = {t.idx: t.inner_thought for t in history[:19] if t.speaker == "b"}
    twentieth = build_messages(spec, "b", CARD_B, history[:19], thoughts, set())

    baseline = vram_used_mib()
    cold = await timed(llm, Role.AGENT, uncached(first, "cold"), TurnOutput)
    result = {
        "model": model,
        "vram_baseline_mib": baseline,
        "cold_first_call_s": cold["wall"],
        "cold_load_s": cold["attempts"][0]["load_s"],
    }
    for name, messages in (("turn1", first), ("turn20", twentieth)):
        calls = [
            await timed(llm, Role.AGENT, uncached(messages, f"{name}-{i}"), TurnOutput)
            for i in range(AGENT_SAMPLES)
        ]
        result[name] = summarise(calls)
        log.info("%s %s p50 %.1fs p95 %.1fs", model, name, result[name]["p50"], result[name]["p95"])
    result.update(await llm_placement(llm, model))
    return result


async def llm_placement(llm: Recorder, model: str) -> dict:
    return await Ollama(llm._settings.ollama_url, llm._http).placement(model)


# --- editor stand-in (Task 8's real prompts aren't merged yet) ---

Score = conint(ge=1, le=5)


class Quote(BaseModel):
    turn: int
    speaker: str = Field(pattern="^[ab]$")
    text: str


class Trailer(BaseModel):
    best_lines: list[Quote] = Field(max_length=3)
    why_click: str
    worth_knowing: str | None
    icebreaker: str = Field(max_length=140)


class Signals(BaseModel):
    reciprocity: Score
    shared_ground: Score
    humour_fit: Score
    friction_handled: Score


class InventedFact(BaseModel):
    turn: int
    speaker: str = Field(pattern="^[ab]$")
    claim: str


class TrailerResult(BaseModel):
    trailer: Trailer
    flags: list[InventedFact]
    signals: Signals


class PremiereReview(BaseModel):
    default_moments: list[int] = Field(min_length=3, max_length=3)
    ask_in_person: str
    flags: list[InventedFact]
    signals: Signals


_EDITOR_RULES = """\
You edit a simulated first date between two AI stand-ins, called A and B. Use only those
names. Speaker "a" is A and "b" is B. You get both cards (all each stand-in may know about
its person) and the numbered transcript.

Rules:
- A quote's text must be copied word for word from that turn.
- Never claim anything that is in neither the cards nor the transcript.
- flags: every fact a speaker said about themselves that is not on their own card.
- signals, each from 1 to 5: reciprocity, shared_ground, humour_fit, friction_handled.
  Most dates are 2 to 4."""

_EDITOR_TASKS = {
    TrailerResult: """\
Make a trailer: best_lines (exactly 3 quotes, or fewer if there are fewer good lines),
why_click (1 or 2 sentences, no numbers, no "compatible", "perfect" or "soulmate"),
worth_knowing (one difference to know about, or null), icebreaker (at most 140
characters), then flags and signals. Reply in JSON.""",
    PremiereReview: """\
Review the whole date: default_moments (the turn numbers of the 3 moments most worth
watching), ask_in_person (one question to settle face to face), flags and signals.
Reply in JSON.""",
}


def editor_messages(schema: type[BaseModel], transcript: list[StoredTurn]) -> list:
    cards = "\n\n".join(
        f"Card {name}:\n{render_card(card.model_copy(update={'first_name': name}))}"
        for name, card in (("A", CARD_A), ("B", CARD_B))
    )
    lines = "\n".join(
        f"[{t.idx}] {t.speaker.upper()}: "
        + t.response.replace(CARD_A.first_name, "A").replace(CARD_B.first_name, "B")
        for t in transcript
    )
    return [
        {"role": "system", "content": f"{_EDITOR_RULES}\n\n{_EDITOR_TASKS[schema]}"},
        {"role": "user", "content": f"{cards}\n\nTranscript:\n{lines}"},
    ]


async def editor_bench(llm: Recorder, model: str, transcript: list[StoredTurn]) -> dict:
    baseline = vram_used_mib()
    cold = await timed(
        llm, Role.EDITOR,
        uncached(editor_messages(TrailerResult, transcript), "cold"), TrailerResult,
    )
    result = {
        "model": model,
        "vram_baseline_mib": baseline,
        "cold_first_call_s": cold["wall"],
        "cold_load_s": cold["attempts"][0]["load_s"],
    }
    responses = [
        t.response.replace(CARD_A.first_name, "A").replace(CARD_B.first_name, "B")
        for t in transcript
    ]
    for name, schema in (("trailer", TrailerResult), ("review", PremiereReview)):
        calls = [
            await timed(llm, Role.EDITOR,
                        uncached(editor_messages(schema, transcript), f"{name}-{i}"), schema)
            for i in range(EDITOR_SAMPLES)
        ]
        result[name] = summarise(calls)
        if schema is TrailerResult:
            quotes = [q for c in calls if c["value"] for q in c["value"].trailer.best_lines]
            result["quotes"] = len(quotes)
            result["quotes_verbatim"] = sum(is_verbatim(responses, q.turn, q.text) for q in quotes)
        result[f"{name}_example"] = next(
            (c["value"].model_dump() for c in calls if c["value"]), None
        )
        log.info("%s %s p50 %.1fs max %.1fs", model, name, result[name]["p50"], result[name]["max"])
    result.update(await llm_placement(llm, model))
    return result


# --- swaps and the VLM ---


async def swaps(llm: Recorder, agent: str, editor: str) -> dict:
    """Agent, then editor, then agent again, each with a one-word reply."""
    ping = [{"role": "user", "content": "Reply with the single word: ok"}]
    await llm.generate_text(Role.AGENT, ping)
    result = {"agent": agent, "editor": editor}
    for key, role in (("to_editor", Role.EDITOR), ("to_agent", Role.AGENT)):
        await llm.generate_text(role, ping)
        result[f"{key}_s"] = llm.attempts[-1]["wall"]
        result[f"{key}_load_s"] = llm.attempts[-1]["load_s"]
    return result


class Tags(BaseModel):
    tags: list[str] = Field(max_length=8)


async def vlm_bench(llm: Recorder, model: str) -> dict:
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (1024, 1024), "skyblue")
    draw = ImageDraw.Draw(image)
    draw.polygon([(0, 1024), (420, 300), (800, 1024)], fill="darkgreen")
    draw.ellipse((760, 80, 940, 260), fill="yellow")
    buffer = io.BytesIO()
    image.save(buffer, "JPEG")
    messages = [{"role": "user", "content": "List up to 8 short tags for this photo, as JSON."}]

    baseline = vram_used_mib()
    calls = []
    for _ in range(6):
        before = len(llm.attempts)
        started = time.perf_counter()
        value = await llm.generate_json(Role.VLM, messages, Tags, images=[buffer.getvalue()])
        calls.append({"wall": time.perf_counter() - started, "value": value,
                      "attempts": llm.attempts[before:], "valid": True})
    result = {
        "model": model,
        "vram_baseline_mib": baseline,
        "cold_first_call_s": calls[0]["wall"],
        "cold_load_s": calls[0]["attempts"][0]["load_s"],
        "warm": summarise(calls[1:]),
    }
    result.update(await llm_placement(llm, model))
    return result


# --- the run ---


def agent_rows(sections: dict) -> list[dict]:
    """A model is judged on turn-20 p95, then ranked by its product turn p50."""
    return [
        {"model": v["model"], "bar": v["turn20"]["p95"],
         "rank": sections[f"product:{v['model']}"]["p50"]}
        for k, v in sections.items() if k.startswith("agent:")
    ]


def editor_rows(sections: dict) -> list[dict]:
    """Judged on the slowest review; ranked by verbatim quotes, then validity, then speed."""
    return [
        {"model": v["model"], "bar": v["review"]["max"],
         "rank": (
             -v["quotes_verbatim"] / max(v["quotes"], 1),
             -(v["trailer"]["schema_valid_attempts"] + v["review"]["schema_valid_attempts"])
             / (v["trailer"]["attempts"] + v["review"]["attempts"]),
             v["review"]["p50"],
         )}
        for k, v in sections.items() if k.startswith("editor:")
    ]


async def measure(out: Path, fresh: bool) -> None:
    if fresh:
        (out / "results.json").unlink(missing_ok=True)
    settings = Settings()
    async with httpx.AsyncClient() as http:
        ollama = Ollama(settings.ollama_url, http)
        bench = Bench(ollama, out)
        installed = await ollama.installed()
        bench.results["models"] = {
            name: {"id": installed[name]["digest"][:12],
                   "quant": installed[name]["details"].get("quantization_level"),
                   "gb": round(installed[name]["size"] / 1e9, 1)}
            for name in [*AGENTS, SMALL_AGENT, *EDITORS, VLM] if name in installed
        }
        version = await http.get(f"{settings.ollama_url}/api/version")
        bench.results["ollama"] = version.json()["version"]
        bench.results.setdefault("started", f"{datetime.now():%Y-%m-%d %H:%M}")
        bench.save()

        timer = Timer()
        guards = load_guards(timer)
        log.info("guards loaded")
        llm = Recorder(settings, http)

        def use(**models) -> None:
            llm._settings = settings.model_copy(update=models)
            bench.ours = set(models.values())

        async def agent(model: str) -> None:
            use(model_agent=model)
            await bench.section(f"product:{model}",
                                lambda: product_turns(llm, guards, timer, model))
            # Every candidate is timed on the same transcript: the first one's premiere.
            first = bench.results["sections"][f"product:{AGENTS[0]}"]["transcript"]
            history = [StoredTurn.model_validate(t) for t in first]
            await bench.section(f"agent:{model}", lambda: raw_latency(llm, model, history))

        for model in AGENTS:
            await agent(model)
        if not choose(agent_rows(bench.results["sections"]), AGENT_LIMIT_S)[1]:
            await agent(SMALL_AGENT)

        first = bench.results["sections"][f"product:{AGENTS[0]}"]["transcript"]
        transcript = [StoredTurn.model_validate(t) for t in first]
        editors = list(EDITORS)
        for model in editors:
            use(model_editor=model)
            await bench.section(f"editor:{model}", lambda: editor_bench(llm, model, transcript))
        if not choose(editor_rows(bench.results["sections"]), EDITOR_LIMIT_S)[1]:
            editors.append(SMALL_EDITOR)
            use(model_editor=SMALL_EDITOR)
            await bench.section(f"editor:{SMALL_EDITOR}",
                                lambda: editor_bench(llm, SMALL_EDITOR, transcript))

        agent_choice, _ = choose(agent_rows(bench.results["sections"]), AGENT_LIMIT_S)
        for editor in editors:
            if editor == agent_choice:
                continue
            use(model_agent=agent_choice, model_editor=editor)
            await bench.section(f"swap:{editor}", lambda: swaps(llm, agent_choice, editor))

        use(model_vlm=VLM)
        await bench.section("vlm", lambda: vlm_bench(llm, VLM))
        bench.results["finished"] = f"{datetime.now():%Y-%m-%d %H:%M}"
        bench.save()


# --- the report ---
# Every sentence here must follow from the numbers. One-off observations about a run belong
# in results.json's "notes" list.


def agent_note(agents: list[dict], agent: str, agent_ok: bool) -> str:
    p95 = {a["model"]: a["turn20"]["p95"] for a in agents}
    if not agent_ok:
        return (f"- **Agent:** No model meets the turn-20 p95 bar of {AGENT_LIMIT_S:.0f} s; "
                f"{agent} has the lowest ({p95[agent]:.1f} s).")
    slow = [f"{model} ({value:.1f} s)" for model, value in p95.items() if value > AGENT_LIMIT_S]
    text = "- **Agent:** "
    if slow:
        text += " and ".join(slow) + f" miss{'es' if len(slow) == 1 else ''} the turn-20 p95 bar"
    if agent == SMALL_AGENT:
        text += (f", so the smaller {agent} is the default, as the plan allows. It is below the "
                 "plan's \"~8–9B\" for agents: its writing still has to pass the Phase 0 "
                 "validity gate.")
    elif slow:
        text += f"; {agent} meets it and is the default."
    else:
        text += f"{agent} is the default, and every model measured meets the turn-20 p95 bar."
    if p95[agent] > 0.9 * AGENT_LIMIT_S:
        text += f" The margin is small ({p95[agent]:.1f} s against {AGENT_LIMIT_S:.0f} s)."
    return text


def editor_note(editors: list[dict], editor: str, editor_ok: bool) -> str:
    by_model = {e["model"]: e for e in editors}
    chosen = by_model[editor]
    if editor_ok:
        text = f"- **Editor:** {editor} meets the bar on the premiere review, but"
    else:
        text = (f"- **Editor:** {editor} misses the bar on the premiere review "
                f"(slowest {chosen['review']['max']:.1f} s), and")
    text += f" a trailer takes {chosen['trailer']['p50']:.0f} s (p50)"
    if chosen["gpu_percent"] < 100:
        text += (f": it does not fit in 8 GB, and only {chosen['gpu_percent']}% of it runs on "
                 "the GPU")
    text += "."
    for name, other in by_model.items():
        failed = name in CLAIM_CHECK and name not in CLAIM_CHECK_PASSED
        if failed and name != editor and other["trailer"]["p50"] < chosen["trailer"]["p50"]:
            text += f" {name} writes trailers faster but failed Task 8's claim check."
    return text + (" Task 22's estimate (`dates × 7 turns × p50_turn_seconds`) leaves out "
                   "trailer time and model swaps.")


def cold_start_note(editors: list[dict], timeout: float) -> str:
    """The first editor call after a load is the one nearest the gateway's timeout."""
    slowest = max(editors, key=lambda e: e["cold_first_call_s"])
    seconds = slowest["cold_first_call_s"]
    side = "under" if seconds <= timeout else "over"
    return (f"The slowest cold first call (load plus one trailer) was {slowest['model']}'s "
            f"{seconds:.0f} s, {abs(timeout - seconds):.0f} s {side} the gateway's "
            f"{timeout:.0f} s timeout per attempt (`TIMEOUT_SECONDS`).")


def render(results: dict) -> str:
    sections = results["sections"]
    agents = [v for k, v in sections.items() if k.startswith("agent:")]
    editors = [v for k, v in sections.items() if k.startswith("editor:")]
    agent, agent_ok = choose(agent_rows(sections), AGENT_LIMIT_S)
    editor, editor_ok = choose_editor(editor_rows(sections), EDITOR_LIMIT_S)
    product = sections[f"product:{agent}"]

    def pct(part: int, whole: int) -> str:
        return f"{100 * part / whole:.0f}% ({part}/{whole})" if whole else "–"

    def valid(*summaries: dict) -> str:
        return pct(sum(s["schema_valid_attempts"] for s in summaries),
                   sum(s["attempts"] for s in summaries))

    def parsed(*summaries: dict) -> str:
        return pct(sum(s["parsed_attempts"] for s in summaries),
                   sum(s["attempts"] for s in summaries))

    def verdict(ok: bool, limit: float) -> str:
        return f"meets ≤ {limit:.0f} s" if ok else f"**MISSES the ≤ {limit:.0f} s bar**"

    why = [
        "## Why these, and what to watch",
        "",
        agent_note(agents, agent, agent_ok),
        editor_note(editors, editor, editor_ok),
        *(f"- {note}" for note in results.get("notes", [])),
    ]
    out = [
        "# Model benchmark",
        "",
        f"Run {results.get('started')} to {results.get('finished', '(unfinished)')} with "
        f"`scripts/bench_models.py`. RTX 5050 laptop GPU (8 GB), Ollama {results.get('ollama')}. "
        "All calls go through `OllamaGateway` with the product's per-role options "
        f"(agent num_ctx {ROLE_OPTIONS[Role.AGENT]['num_ctx']}, editor "
        f"{ROLE_OPTIONS[Role.EDITOR]['num_ctx']}, `think: false`).",
        "",
        "## Chosen defaults",
        "",
        md_table(["Setting", "Value", "Bar"], [
            ["PEBBLIN_MODEL_AGENT", agent, verdict(agent_ok, AGENT_LIMIT_S)],
            ["PEBBLIN_MODEL_EDITOR", editor, verdict(editor_ok, EDITOR_LIMIT_S)],
            ["PEBBLIN_MODEL_VLM", VLM, "only candidate"],
            ["PEBBLIN_P50_TURN_SECONDS", f"{product['p50']:.1f}", "measured, with guards"],
        ]),
        "",
        *why,
        "",
        "## Measured turn time (what Task 22 estimates from)",
        "",
        f"`p50_turn_seconds` = **{product['p50']:.1f}** with the real CPU guards "
        f"(DeBERTa injection, Granite HAP toxicity, regex + Presidio + GLiNER PII). Without "
        f"the guard time it is {product['p50_without_guards']:.1f} s. A turn here is one "
        "whole `next_turn`, including regenerations and gateway retries.",
        "",
        md_table(
            ["Agent model", "turns", "p50 with guards", "p95 with guards", "p50 without",
             "p95 without", "guard p50", "p50 premiere", "p50 short", "retried turns",
             "fallbacks", "schema-valid"],
            [[p["model"], p["n"], p["p50"], p["p95"], p["p50_without_guards"],
              p["p95_without_guards"], f"{p['guard_p50']:.2f}", p["p50_premiere"],
              p["p50_short"], p["retried_turns"], p["fallbacks"], valid(p)]
             for k, p in sections.items() if k.startswith("product:")],
        ),
        "",
        "Rejected attempts by reason: " + "; ".join(
            f"{p['model']}: "
            + (", ".join(f"{e} {n}" for e, n in sorted(p["events"].items())) or "none")
            for k, p in sections.items() if k.startswith("product:")
        ) + ".",
        "",
        "## Agent: one call, turn 1 and turn 20",
        "",
        f"{AGENT_SAMPLES} calls each, on prompts built by `build_messages` from two full date "
        "cards and a real 19-turn history (the same one for every model). Each prompt has a "
        "new first line so Ollama cannot reuse its KV cache: these are cold-prompt times. "
        "The bar applies to turn-20 p95.",
        "",
        md_table(
            ["Model", "cold load", "cold first call", "turn 1 p50", "turn 1 p95",
             "turn 20 p50", "turn 20 p95", "prompt tokens (t20)", "schema-valid",
             "parseable JSON", "on GPU", "VRAM MiB"],
            [[a["model"], a["cold_load_s"], a["cold_first_call_s"], a["turn1"]["p50"],
              a["turn1"]["p95"], a["turn20"]["p50"], a["turn20"]["p95"],
              round(a["turn20"]["prompt_tokens"]), valid(a["turn1"], a["turn20"]),
              parsed(a["turn1"], a["turn20"]), f"{a['gpu_percent']}%", a["vram_mib"]]
             for a in agents],
        ),
        "",
        "## Editor: trailer and premiere review over 20 turns (**stand-in prompts**)",
        "",
        "Task 8's editor is not merged, so these use a stand-in prompt with the output shapes "
        f"of Task 8 (`TrailerResult`, `PremiereReview`). {EDITOR_SAMPLES} uncached calls each. "
        "The bar applies to the slowest review. Re-run once the real prompts are merged; the "
        "real editor may also call the model more than once per trailer (retries).",
        "",
        md_table(
            ["Model", "cold load", "cold first call", "trailer p50", "trailer max", "review p50", "review max",
             "schema-valid", "parseable JSON", "verbatim quotes", "on GPU", "VRAM MiB"],
            [[e["model"], e["cold_load_s"], e["cold_first_call_s"], e["trailer"]["p50"], e["trailer"]["max"],
              e["review"]["p50"], e["review"]["max"], valid(e["trailer"], e["review"]),
              parsed(e["trailer"], e["review"]),
              pct(e["quotes_verbatim"], e["quotes"]), f"{e['gpu_percent']}%", e["vram_mib"]]
             for e in editors],
        ),
        "",
        cold_start_note(editors, TIMEOUT_SECONDS),
        "",
        "### Claim check (from Task 8's model tests)",
        "",
        "The editor choice puts claim quality before speed and JSON validity: a trailer must "
        "not tell two people they share something they don't. Task 8 ran its real editor on "
        + ("both candidates:" if {e["model"] for e in editors} == set(CLAIM_CHECK)
           else "some of these models:"),
        "",
        md_table(["Model", "Task 8 claim check"],
                 [[e["model"], CLAIM_CHECK.get(e["model"], "not tested")] for e in editors]),
        "",
        "## Swaps (one-word reply, so nearly all load time)",
        "",
        md_table(
            ["Agent", "Editor", "agent → editor", "editor → agent"],
            [[s["agent"], s["editor"], s["to_editor_s"], s["to_agent_s"]]
             for k, s in sections.items() if k.startswith("swap:")],
        ),
    ]
    vlm = sections.get("vlm")
    if vlm:
        out += [
            "",
            "## VLM",
            "",
            md_table(
                ["Model", "cold load", "cold first call", "warm p50", "warm max",
                 "on GPU", "VRAM MiB"],
                [[vlm["model"], vlm["cold_load_s"], vlm["cold_first_call_s"],
                  vlm["warm"]["p50"], vlm["warm"]["max"], f"{vlm['gpu_percent']}%",
                  vlm["vram_mib"]]],
            ),
        ]
    baselines = [v["vram_baseline_mib"] for v in [*agents, *editors]]
    reloads = sum(
        v.get("reloads", 0) + sum(
            s.get("reloads", 0) for s in v.values() if isinstance(s, dict)
        )
        for k, v in sections.items() if k.startswith(("product:", "agent:", "editor:"))
    )
    contended = [k for k, v in sections.items() if v.get("contended")]
    out += [
        "",
        "## Models measured",
        "",
        md_table(["Tag", "ID", "Quant", "GB"],
                 [[name, m["id"], m["quant"], m["gb"]] for name, m in results["models"].items()]),
        "",
        "All times are seconds. VRAM is `nvidia-smi --query-gpu=memory.used` with the model "
        f"loaded; with no model loaded it was {min(baselines)}–{max(baselines)} MiB (desktop "
        "apps). \"Cold load\" is Ollama's `load_duration`; the model file may already have been "
        "in the Windows file cache, so a first load after a reboot can be slower.",
        "",
        "## Contention and load failures",
        "",
        "Other worktrees' model tests share this Ollama. Each section started only once no "
        "model was loaded"
        + (", or after the 45-minute cap on waiting."
           if any("going ahead" in line for line in results["contention"]) else "."),
        "",
        "\n".join(f"- {line}" for line in results["contention"])
        or "No other model was seen loaded before or after any timed section.",
        "",
        f"Sections with another model loaded at their end: {', '.join(contended) or 'none'}. "
        f"Model reloads inside timed calls: {reloads}.",
        "",
    ]
    return "\n".join(out)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--fresh", action="store_true")
    parser.add_argument("--render", action="store_true")
    args = parser.parse_args()
    out = Settings().data_dir / "bench"
    out.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(name)s %(message)s",
        handlers=[logging.StreamHandler(sys.stdout),
                  logging.FileHandler(out / "bench.log", encoding="utf-8")],
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if not args.render:
        use_selector_loop()
        asyncio.run(measure(out, args.fresh))
    results = json.loads((out / "results.json").read_text(encoding="utf-8"))
    report = ROOT / "docs" / "eval" / "model-bench.md"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(render(results), encoding="utf-8")
    log.info("wrote %s", report)


if __name__ == "__main__":
    from pebblin_core.models import force_offline

    force_offline(Settings().data_dir)  # the CPU models load from disk, never the Hub
    main()
