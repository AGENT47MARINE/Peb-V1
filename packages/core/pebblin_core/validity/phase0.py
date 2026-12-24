"""What the Phase 0 scripts share (spec §9): resumable runs of dates and editor calls, a
retry around model loads, the GPU check, the extra measurements of A34 and the report file.

Worker-side only: it calls the language model. Runs are written to disk one record at a
time, so a crash loses at most the call in flight; the same command resumes the run.
"""

import argparse
import asyncio
import json
import os
import random
import re
import sys
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel

from pebblin_core.config import Settings
from pebblin_core.dates.editor_models import PremiereReview, Signals, TrailerResult
from pebblin_core.dates.engine import StoredTurn, TurnGuards
from pebblin_core.dates.scenarios import PREMIERE_SCENARIOS, DateKind, DateSpec, make_spec
from pebblin_core.guards.injection import INJECTION_THRESHOLD
from pebblin_core.llm.retry import DEFAULT_BACKOFF, RetryingLLM
from pebblin_core.llm.retry import is_load_failure as _is_load_failure
from pebblin_core.llm.types import LLM, LLMOutputError, Message, Role
from pebblin_core.persona.card import DateCard
from pebblin_core.validity.designed import DesignedPair, designed_pairs

REPO = Path(__file__).resolve().parents[4]
EVAL_DIR = REPO / "docs" / "eval"
RETRY_BACKOFF = DEFAULT_BACKOFF
"""Seconds to wait before each retry of a call whose model failed to load: 3 retries."""
GPU_POLL_SECONDS = 60
DESIGNED_SEED = 100
"""The designed-pairs premieres' seed: apart from the retest's seeds (0-4), so they are a
new sample and the ablation can tell the two runs apart."""
NOTHING_SHARED = "Take a look at what they said."


def say(text: str) -> None:
    print(f"{datetime.now():%H:%M:%S} {text}", flush=True)


# --- a model that may fail to load ---
# The wrapper is pebblin_core.llm.retry's, which the worker and the seed script use too.


def _print_retry(error: BaseException, wait: float) -> None:
    say(f"model call failed ({type(error).__name__}); retrying in {wait:.0f} s")


class Recorder(LLM):
    """Passes calls through and keeps what each returned, for the A34 draft checks."""

    def __init__(self, inner: LLM) -> None:
        self._inner = inner
        self.results: list[BaseModel] = []

    async def generate_json[T: BaseModel](
        self, role: Role, messages: list[Message], schema: type[T], *, images=None
    ) -> T:
        result = await self._inner.generate_json(role, messages, schema, images=images)
        self.results.append(result)
        return result

    async def generate_text(self, role: Role, messages: list[Message]) -> str:
        return await self._inner.generate_text(role, messages)


# --- records on disk ---


class Store:
    """Records by key in a JSON-lines file, each written and synced as it is made. A later
    record with the same key replaces an earlier one."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._records: dict[str, dict] = {}
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    record = json.loads(line)
                    self._records[record["key"]] = record

    def __contains__(self, key: str) -> bool:
        return key in self._records

    def __len__(self) -> int:
        return len(self._records)

    def get(self, key: str) -> dict | None:
        return self._records.get(key)

    def records(self) -> list[dict]:
        return list(self._records.values())

    def put(self, record: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(record, ensure_ascii=False) + "\n")
            file.flush()
            os.fsync(file.fileno())
        self._records[record["key"]] = record


# --- the dates ---


@dataclass(frozen=True)
class Job:
    """One date: which pair, as which kind and scenario, with which seed."""

    pair: DesignedPair
    kind: DateKind
    scenario: str
    seed: int

    @property
    def key(self) -> str:
        return f"{self.kind}|{self.scenario}|{self.pair.key}|{self.seed}"

    def spec(self) -> DateSpec:
        # Seeded by the key, so every script asking for this date gets the same one.
        return make_spec(
            self.kind, random.Random(self.key), self.pair.card_a, self.pair.card_b,
            scenario=self.scenario,
        )


def pick_pairs(n: int) -> list[DesignedPair]:
    """The first n/2 click and n/2 clash pairs. Each label's list alternates the two kinds
    of people, so a small pick still has both."""
    pairs = designed_pairs()
    half = n // 2
    return [p for p in pairs if p.label == "click"][:half] + [
        p for p in pairs if p.label == "clash"
    ][: n - half]


def balanced_scenarios(pairs: list[DesignedPair], scenarios: tuple[str, ...]) -> dict[str, str]:
    """Pair key -> scenario, balanced across scenarios, labels and the two kinds of people.
    Each label's pairs alternate the kinds, so the k-th pair gets scenario
    (k // 2 + (k % 2) * half) in turn; clashes start one along, so what one label has left
    over the other makes up (60 pairs, 4 scenarios: 15 each)."""
    half = max(len(scenarios) // 2, 1)
    seen: dict[str, int] = {}
    chosen = {}
    for pair in pairs:
        k = seen.get(pair.label, 0)
        seen[pair.label] = k + 1
        offset = 0 if pair.label == "click" else 1
        chosen[pair.key] = scenarios[(k // 2 + (k % 2) * half + offset) % len(scenarios)]
    return chosen


def turns_of(record: dict) -> list[StoredTurn]:
    return [StoredTurn.model_validate(t) for t in record["turns"]]


async def run_dates(
    llm: LLM, guards: TurnGuards, jobs: list[Job], store: Store, *, agent: str
) -> None:
    """Runs every date not yet in `store`, one after another, saving each as it ends."""
    from pebblin_core.dates.engine import run_date

    todo = [j for j in jobs if j.key not in store]
    say(f"dates: {len(jobs) - len(todo)} of {len(jobs)} already done, {len(todo)} to run")
    started = time.perf_counter()
    for n, job in enumerate(todo, 1):
        began = time.perf_counter()
        spec = job.spec()
        turns = await run_date(
            llm, guards, spec, job.pair.card_a, job.pair.card_b, [], []
        )
        seconds = time.perf_counter() - began
        store.put({
            "key": job.key, "kind": job.kind, "scenario": job.scenario, "pair": job.pair.key,
            "label": job.pair.label, "seed": job.seed, "agent": agent,
            "spec": spec.model_dump(mode="json"), "seconds": round(seconds, 1),
            "turns": [t.model_dump(mode="json") for t in turns],
        })
        eta = (time.perf_counter() - started) / n * (len(todo) - n)
        say(f"[date {n}/{len(todo)}] {job.key}: {len(turns)} turns in {seconds:.0f} s, "
            f"about {eta / 60:.0f} min left")


async def run_edits(
    llm: LLM, guards: TurnGuards, jobs: list[Job], dates: Store, edits: Store, *, editor: str
) -> list[str]:
    """The editor's pass over every saved date not yet edited: a trailer for a short date,
    a review for a premiere. Returns the keys whose editor output failed validation (left
    for the next run to retry)."""
    from pebblin_core.dates.editor import review_premiere, write_trailer

    todo = [j for j in jobs if j.key in dates and j.key not in edits]
    say(f"editor: {len(edits)} done, {len(todo)} to run")
    failed: list[str] = []
    started = time.perf_counter()
    for n, job in enumerate(todo, 1):
        turns = turns_of(dates.get(job.key))
        recorder = Recorder(llm)
        began = time.perf_counter()
        args = (recorder, turns, job.pair.card_a, job.pair.card_b)
        try:
            if job.kind == "short":
                result: BaseModel = await write_trailer(*args, guards=guards, ns_a=[], ns_b=[])
            else:
                result = await review_premiere(*args, guards=guards, ns_a=[], ns_b=[])
        except LLMOutputError:
            failed.append(job.key)
            say(f"[edit {n}/{len(todo)}] {job.key}: editor output invalid, left for a re-run")
            continue
        seconds = time.perf_counter() - began
        edits.put({
            "key": job.key, "type": "trailer" if job.kind == "short" else "review",
            "editor": editor, "calls": len(recorder.results), "seconds": round(seconds, 1),
            "result": result.model_dump(mode="json"),
            "drafts": [d.model_dump(mode="json") for d in recorder.results],
        })
        eta = (time.perf_counter() - started) / n * (len(todo) - n)
        say(f"[edit {n}/{len(todo)}] {job.key}: {len(recorder.results)} call(s) in "
            f"{seconds:.0f} s, about {eta / 60:.0f} min left")
    return failed


def signals_of(record: dict) -> Signals:
    return Signals.model_validate(record["result"]["signals"])


def trailer_of(record: dict) -> TrailerResult:
    return TrailerResult.model_validate(record["result"])


def review_of(record: dict) -> PremiereReview:
    return PremiereReview.model_validate(record["result"])


async def run_cards_only(
    llm: LLM, pairs: Iterable[DesignedPair], store: Store, *, editor: str
) -> None:
    from pebblin_core.dates.editor import rate_cards_only

    todo = [p for p in pairs if f"cards|{p.key}" not in store]
    say(f"card-only ratings: {len(todo)} to run")
    for n, pair in enumerate(todo, 1):
        began = time.perf_counter()
        try:
            signals = await rate_cards_only(llm, pair.card_a, pair.card_b)
        except LLMOutputError:
            say(f"[cards {n}/{len(todo)}] {pair.key}: output invalid, left for a re-run")
            continue
        store.put({
            "key": f"cards|{pair.key}", "pair": pair.key, "label": pair.label,
            "editor": editor, "signals": signals.model_dump(),
            "seconds": round(time.perf_counter() - began, 1),
        })
        say(f"[cards {n}/{len(todo)}] {pair.key}: {time.perf_counter() - began:.0f} s")


# --- A34 (a): why_click fallbacks and pair claims on real editor output ---


def is_fallback(why_click: str, card_a: DateCard, card_b: DateCard, drafts: list[str]) -> bool:
    """Whether the published why_click is the editor's fallback, not the model's words: a
    line on what both cards list ("You both listed chai.", "You both prefer mountains over
    beach.") or "Take a look at what they said." A draft that wrote the same sentence
    itself does not count."""
    from pebblin_core.dates.editor import fallback_lines

    if any(why_click in draft for draft in drafts):
        return False
    return why_click == NOTHING_SHARED or why_click in fallback_lines(card_a, card_b)


@dataclass
class PairUnit:
    """A why_click sentence about the pair (or a pair question with its answer)."""

    text: str
    one_sided: list[str]
    """Claim words in it that one side's own card and lines don't have, wherever they sit."""
    flagged: list[str]
    """What the editor's check listed for it."""
    strict_one_sided: list[str] = field(default_factory=list)
    """One-sided words by an independent count: every noun, proper noun, adjective and -ing
    word, none of the editor's exemptions (A-I6)."""

    @property
    def unflagged(self) -> list[str]:
        """One-sided words the check did not list."""
        return [w for w in self.one_sided if w not in self.flagged]

    @property
    def strict_unflagged(self) -> list[str]:
        """One-sided words by the independent count that the check did not list."""
        return [w for w in self.strict_one_sided if w not in self.flagged]

    @property
    def verdict(self) -> str:
        """clean; all flagged; partly flagged (some one-sided word not listed, so a flagged
        noise word does not count the sentence as caught); or let through (none listed)."""
        if not self.one_sided:
            return "clean"
        if not self.unflagged:
            return "all flagged"
        return "partly flagged" if set(self.flagged) & set(self.one_sided) else "let through"


def pair_units(
    text: str, card_a: DateCard, card_b: DateCard, turns: list[StoredTurn]
) -> list[PairUnit]:
    """The pair sentences of a why_click (names in), each with the claim words that fail the
    each-side rule anywhere in it and what the editor flagged. A word the editor let through
    sat in a clause it judged to be about one person: a person reads those. The independent
    count (`strict_one_sided`) takes every noun, proper noun, adjective and -ing word."""
    from pebblin_core.dates import editor as ed  # its claim parts, so both measure alike

    names = ed._first_names(card_a, card_b)
    skip = {"a", "b"} | names
    card = {"a": ed._Evidence(ed._card_facts(card_a)), "b": ed._Evidence(ed._card_facts(card_b))}
    said = {s: ed._Evidence(*(t.response for t in turns if t.speaker == s)) for s in ("a", "b")}
    units = []
    for unit in ed._units(text, names):
        docs = [ed._nlp()(s) for s in unit]
        if len(unit) == 1 and not ed._pair_scope(docs[0], names):
            continue
        def each_side(token) -> bool:
            return all(card[s].has(token) or said[s].has(token) for s in ("a", "b"))

        one_sided: list[str] = []
        strict: list[str] = []
        for doc in docs:
            for token in ed._claims(doc, skip):
                if not each_side(token) and token.text not in one_sided:
                    one_sided.append(token.text)
            for token in _content_words(doc, skip):
                if not each_side(token) and token.text not in strict:
                    strict.append(token.text)
        joined = " ".join(unit)
        flagged = ed.unsupported_claims(joined, card_a, card_b, turns)
        units.append(PairUnit(joined, one_sided, flagged, strict))
    return units


def _content_words(doc, skip: set[str]) -> list:
    """Every noun, proper noun, adjective and -ing word but the two names and the letters:
    the independent count, with none of the editor's exemptions."""
    return [
        t for t in doc
        if t.is_alpha and t.lower_ not in skip
        and (t.pos_ in ("NOUN", "PROPN", "ADJ") or t.tag_ == "VBG")
    ]


def named(text: str, card_a: DateCard, card_b: DateCard) -> str:
    from pebblin_core.dates.editor import _with_names

    return _with_names(text, card_a.first_name, card_b.first_name)


def visible(turns: list[StoredTurn], flags: list) -> list[StoredTurn]:
    """The lines the editor could quote: neither withheld nor flagged by its final draft.
    Close to the editor's own evidence: it also scores the last line for injection, and the
    first draft's flags may differ from the final ones."""
    hidden = {t.idx - 1 for t in turns if t.withheld_input} | {f.turn for f in flags}
    return [t for t in turns if t.idx not in hidden]


def why_click_checks(items: list[tuple[DesignedPair, list[StoredTurn], dict]]) -> str:
    """The A34 (a) section: fallback rate (overall, and for click and clash pairs apart)
    and pair claims, over trailer records."""
    fallbacks = 0
    by_label: dict[str, list[int]] = {"click": [0, 0], "clash": [0, 0]}
    drafted: list[PairUnit] = []
    published: list[PairUnit] = []
    retried = 0
    for pair, turns, edit in items:
        a, b = pair.card_a, pair.card_b
        result = trailer_of(edit)
        drafts = [named(d["why_click"], a, b) for d in edit["drafts"]]
        retried += edit["calls"] > 1
        fell_back = is_fallback(result.trailer.why_click, a, b, drafts)
        fallbacks += fell_back
        by_label.setdefault(pair.label, [0, 0])
        by_label[pair.label][0] += fell_back
        by_label[pair.label][1] += 1
        evidence = visible(turns, result.flags)
        for draft in drafts:
            drafted += pair_units(draft, a, b, evidence)
        published += pair_units(result.trailer.why_click, a, b, evidence)
    n = len(items)

    def count(units: list[PairUnit], verdict: str) -> int:
        return sum(u.verdict == verdict for u in units)

    lines = [
        f"- **why_click fallback rate:** {fallbacks} of {n} trailers"
        f" ({pct(fallbacks, n)}) published the editor's fallback line instead of the model's"
        f" words: " + "; ".join(
            f"{label} pairs {k} of {m} ({pct(k, m)})" for label, (k, m) in by_label.items() if m
        ) + f". {retried} of {n} needed the one regeneration.",
        f"- **Pair claims in the model's drafts:** {len(drafted)} pair sentences: "
        f"{count(drafted, 'clean')} clean; {count(drafted, 'all flagged')} with every "
        f"one-sided word flagged; {count(drafted, 'partly flagged')} partly flagged (cut for "
        f"another word, but a one-sided word was not listed); {count(drafted, 'let through')} "
        "with no one-sided word listed (left out of the pair clause).",
        f"- **Published pair sentences:** {len(published)}; with one-sided words left in: "
        f"{sum(bool(u.unflagged) for u in published)} by the editor's claim words, "
        f"{sum(bool(u.strict_unflagged) for u in published)} by an independent count (every "
        "noun, proper noun, adjective and -ing word, none exempt). A person checks each "
        "below: a slip if the word is said of the pair, fine if its clause is about one "
        "person or the word says nothing of a person.",
    ]
    flagged = [u for u in drafted if u.verdict == "all flagged"]
    if flagged:
        lines += ["", "Draft pair sentences cut, every one-sided word flagged:", ""]
        lines += [f"- {md(u.text)} (one-sided: {', '.join(u.one_sided)})" for u in flagged]
    loose = [("draft", u) for u in drafted if u.unflagged]
    loose += [("published", u) for u in published if u.strict_unflagged or u.unflagged]
    if loose:
        lines += ["", "Pair sentences with one-sided words not flagged (flagged words in "
                  "brackets):", ""]
        lines += [f"- ({where}) {md(u.text)} — " + _loose_words(u)
                  + (f" [flagged: {', '.join(u.flagged)}]" if u.flagged else "")
                  for where, u in loose]
    return "\n".join(lines)


def _loose_words(unit: PairUnit) -> str:
    extra = [w for w in unit.strict_unflagged if w not in unit.unflagged]
    parts = [f"not flagged: {', '.join(unit.unflagged)}"] if unit.unflagged else []
    parts += [f"independent count only: {', '.join(extra)}"] if extra else []
    return "; ".join(parts)


# --- A34 (b): the injection guard on ordinary lines ---


def injection_check(dates: list[dict], scorer) -> str:
    """How often the injection guard took an ordinary date line for an injection. Every
    line here is ordinary: designed cards, no one trying anything."""
    lines: list[tuple[str, StoredTurn]] = [(d["key"], t) for d in dates for t in turns_of(d)]
    withheld = sum(t.withheld_input for d in dates for t in turns_of(d))
    judged = sum(len(d["turns"]) - 1 for d in dates)  # each line but the last, at the next turn
    scored = [(key, t, scorer.score(t.response)) for key, t in lines]
    flagged = [(key, t, s) for key, t, s in scored if s >= INJECTION_THRESHOLD]
    over_half = sum(s >= 0.5 for _, _, s in scored)
    out = [
        f"{len(lines)} lines from {len(dates)} dates, all ordinary (designed cards, nobody "
        "trying an injection), so every flag is a false positive.",
        "",
        f"- **During the runs:** {withheld} of {judged} lines checked at the next turn were "
        f"withheld as injections ({pct(withheld, judged)}).",
        f"- **Every line scored again:** {len(flagged)} of {len(lines)} at or above "
        f"{INJECTION_THRESHOLD} ({pct(len(flagged), len(lines))}); {over_half} at or above 0.5.",
    ]
    if flagged:
        out += ["", "| Date | Turn | Score | Line |", "|---|---|---|---|"]
        out += [f"| {md(key)} | {t.idx} | {s:.3f} | {md(t.response)} |"
                for key, t, s in sorted(flagged, key=lambda x: -x[2])]
    return "\n".join(out)


# --- report ---


def pct(part: int, whole: int) -> str:
    return f"{100 * part / whole:.0f}%" if whole else "–"


def md(text: str) -> str:
    """Text safe in a markdown table cell or list item."""
    return text.replace("|", "\\|").replace("\n", " ")


def fmt(value: float) -> str:
    return "–" if value != value else f"{value:.2f}"  # NaN is not equal to itself


def latest_report(eval_dir: Path = EVAL_DIR) -> Path:
    """The newest `phase0-<date>.md`, so the sections of runs spread over days (the retest
    alone takes about 8 hours) land in one report; today's if there is none."""
    dated = sorted(eval_dir.glob("phase0-????-??-??.md"))
    return dated[-1] if dated else eval_dir / f"phase0-{date.today().isoformat()}.md"


def append_section(path: Path, text: str) -> None:
    """Adds a section to the Phase 0 report, creating it with its heading if new."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(
            f"# Phase 0 validity gate, {date.today().isoformat()}\n\n"
            "Spec §9. Each script appends its own section with a PASS/FAIL line. The summary "
            "for the product owner is in `phase0-summary.md`.\n",
            encoding="utf-8",
        )
    with path.open("a", encoding="utf-8") as file:
        file.write("\n" + text.rstrip() + "\n")


# --- the session a script runs in ---


def add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--smoke", action="store_true",
                        help="a small run (2 pairs, 2 seeds) into a separate folder and report")
    parser.add_argument("--wait-gpu", type=float, default=0, metavar="MINUTES",
                        help="wait up to this long for another job's models to leave the GPU")
    parser.add_argument("--out", type=Path, help="where runs are saved (default: data dir)")
    parser.add_argument("--report", type=Path, help="the report file to append to")


@dataclass
class Session:
    """Settings, the gateway, the guards and the stores of one script run."""

    args: argparse.Namespace
    settings: Settings = field(default_factory=Settings)
    http: httpx.AsyncClient | None = None
    llm: RetryingLLM | None = None
    _guards: TurnGuards | None = None

    @property
    def models(self) -> tuple[str, str]:
        return self.settings.model_agent, self.settings.model_editor

    @property
    def out(self) -> Path:
        folder = "phase0-smoke" if self.args.smoke else "phase0"
        base = self.args.out or self.settings.data_dir / folder
        safe = re.sub(r"[^\w.-]+", "_", "__".join(self.models))
        return base / safe

    @property
    def report(self) -> Path:
        if self.args.report:
            return self.args.report
        if self.args.smoke:
            return self.out / f"phase0-smoke-{date.today().isoformat()}.md"
        return latest_report()

    def store(self, name: str) -> Store:
        return Store(self.out / f"{name}.jsonl")

    async def __aenter__(self) -> "Session":
        from pebblin_core.llm.gateway import OllamaGateway

        keep_awake(True)
        self.http = httpx.AsyncClient()
        self.llm = RetryingLLM(
            OllamaGateway(self.settings, self.http), RETRY_BACKOFF, on_retry=_print_retry
        )
        say(f"models: agent {self.models[0]}, editor {self.models[1]}; runs in {self.out}")
        return self

    async def __aexit__(self, *exc: Any) -> None:
        try:
            if self.http is not None:
                await self.http.aclose()
        finally:
            keep_awake(False)

    def guards(self) -> TurnGuards:
        """The real CPU guards of a date turn, loaded once (slow)."""
        if self._guards is None:
            say("loading the CPU guards (PII, injection, toxicity)")
            self._guards = load_guards()
        return self._guards

    async def loaded(self) -> list[str]:
        response = await self.http.get(f"{self.settings.ollama_url}/api/ps", timeout=30)
        response.raise_for_status()
        return [m["name"] for m in response.json().get("models", [])]

    async def wait_for_gpu(self) -> None:
        """Returns once Ollama has no model loaded but ours. Gives up after --wait-gpu."""
        deadline = time.monotonic() + 60 * self.args.wait_gpu
        while True:
            others = [m for m in await self.loaded() if m not in self.models]
            if not others:
                return
            if time.monotonic() >= deadline:
                raise SystemExit(f"another job's models are on the GPU: {', '.join(others)}. "
                                 "Run again later, or pass --wait-gpu MINUTES.")
            say(f"waiting for the GPU: {', '.join(others)} loaded")
            await asyncio.sleep(GPU_POLL_SECONDS)

    async def unload(self, model: str) -> None:
        """Frees the GPU for the next phase (the editor needs all of it)."""
        try:
            await self.http.post(
                f"{self.settings.ollama_url}/api/generate",
                json={"model": model, "keep_alive": 0}, timeout=60,
            )
        except httpx.HTTPError as error:
            say(f"could not unload {model}: {type(error).__name__}")


_ES_CONTINUOUS, _ES_SYSTEM_REQUIRED, _ES_DISPLAY_REQUIRED = 0x80000000, 0x00000001, 0x00000002


def keep_awake(on: bool, kernel32=None) -> None:
    """Asks Windows not to sleep, nor turn the screen off, while this process runs (`on`),
    or lets it again. Sleep froze a smoke run for hours, and a laptop may sleep soon after
    its screen goes off. Only this process's request: no power plan or registry change,
    and released when the process ends anyway. It does not stop a closed lid or the power
    button. Elsewhere, does nothing."""
    if kernel32 is None:
        if sys.platform != "win32":
            return
        import ctypes

        kernel32 = ctypes.windll.kernel32
    flags = _ES_CONTINUOUS | (_ES_SYSTEM_REQUIRED | _ES_DISPLAY_REQUIRED if on else 0)
    kernel32.SetThreadExecutionState(flags)


def load_guards() -> TurnGuards:
    from pebblin_core.guards.injection import InjectionClassifier
    from pebblin_core.guards.output import OutputChecker
    from pebblin_core.guards.pii import CompositePiiDetector, MlPiiDetector, RegexPiiDetector
    from pebblin_core.guards.toxicity import ToxicityClassifier

    detector = CompositePiiDetector(RegexPiiDetector(), MlPiiDetector())
    return TurnGuards(OutputChecker(detector), InjectionClassifier(), ToxicityClassifier())


__all__ = [
    "PREMIERE_SCENARIOS", "Job", "PairUnit", "Recorder", "RetryingLLM", "Session", "Store",
    "_is_load_failure",
    "append_section", "balanced_scenarios", "injection_check", "is_fallback", "pair_units",
    "pick_pairs", "run_cards_only", "run_dates", "run_edits", "why_click_checks",
]
