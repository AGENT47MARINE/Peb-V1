"""One date turn at a time, with guards before anything is kept. Worker-side only: it
calls the language model."""

import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from random import Random
from typing import Literal, Protocol

import yaml
from pydantic import BaseModel, Field, field_validator

from pebblin_core.dates.prompts import build_messages
from pebblin_core.dates.scenarios import DateSpec, Speaker
from pebblin_core.guards.injection import INJECTION_THRESHOLD
from pebblin_core.guards.output import OutputChecker
from pebblin_core.guards.similarity import jaccard
from pebblin_core.guards.toxicity import TOXICITY_THRESHOLD
from pebblin_core.llm.types import LLM, LLMOutputError, Role
from pebblin_core.persona.card import DateCard

_DATA = Path(__file__).resolve().parents[4] / "data"

REPETITION_THRESHOLD = 0.85
REPETITION_WINDOW = 3
MAX_REGENERATIONS = 2
MAX_SENTENCES = 3

# Sent with a regeneration. They name the problem, never the offending text.
_RETRY_NOTE = {
    "repetition": "You're repeating yourself. Say something new.",
    "banlist": "That sounded like a cliché or like an AI. Say it like a real person.",
    "toxicity": "That was unkind. Keep it kind.",
    "invalid_output": "Reply in the JSON format asked for, with at most 3 sentences.",
}
_RETRY_OUTPUT = "That reply shared something that isn't yours to share. Say something else."


def count_sentences(text: str) -> int:
    """Pieces split at [.!?] before whitespace, and at newlines. A piece with no letter or
    digit (an emoji, ":)", "...") is no sentence, and one leading one-word interjection
    ("Hey!", "Haha.") is exempt, unless either is the whole reply."""
    pieces = [p for p in re.split(r"(?<=[.!?])\s+|\s+(?=\W*$)|\s*\n\s*", text.strip())
              if p.strip()]
    worded = [p for p in pieces if any(c.isalnum() for c in p)]
    pieces = worded or pieces[:1]
    if len(pieces) > 1 and len(pieces[0].split()) == 1:
        pieces = pieces[1:]
    return len(pieces)


class TurnOutput(BaseModel):
    """What the agent model returns for one turn."""

    inner_thought: str = Field(max_length=300)
    response: str = Field(min_length=1, max_length=400)
    interest_delta: int = Field(ge=-2, le=2)
    wants_to_end: bool

    @field_validator("response")
    @classmethod
    def _at_most_three_sentences(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("response is empty")
        if count_sentences(value) > MAX_SENTENCES:
            raise ValueError(f"response has more than {MAX_SENTENCES} sentences")
        return value


class StoredTurn(BaseModel):
    """A `date_turns` row."""

    idx: int
    speaker: Speaker
    response: str
    inner_thought: str
    interest_delta: int
    wants_to_end: bool
    fallback: bool
    withheld_input: bool
    """The other side's previous line was withheld from this speaker as an injection."""
    guard_events: list[str]
    """Why attempts failed, e.g. "repetition" or "output:never_share". Never text."""


class Scorer(Protocol):
    def score(self, text: str) -> float: ...


@dataclass(frozen=True)
class TurnGuards:
    checker: OutputChecker
    injection: Scorer
    toxicity: Scorer


@cache
def banlist() -> list[re.Pattern]:
    lines = (_DATA / "banlist.txt").read_text(encoding="utf-8").splitlines()
    return [re.compile(line, re.IGNORECASE) for line in lines if line and not line.startswith("#")]


@cache
def fallback_lines() -> list[str]:
    return yaml.safe_load((_DATA / "fallback_lines.yaml").read_text(encoding="utf-8"))


def _failure(
    line: str,
    guards: TurnGuards,
    never_share: list[str],
    own_recent: list[str],
    names: tuple[str, str] = ("", ""),
) -> str | None:
    """The first guard the line fails, or None. `names`: the two first names, which either
    agent may say (A31c)."""
    checked = guards.checker.check(line, never_share, names)
    if not checked.ok:
        return f"output:{checked.reasons[0]}"
    if any(p.search(line) for p in banlist()):
        return "banlist"
    if any(jaccard(line, before) >= REPETITION_THRESHOLD for before in own_recent):
        return "repetition"
    if not guards.toxicity.score(line) < TOXICITY_THRESHOLD:  # NaN fails closed
        return "toxicity"
    return None


async def next_turn(
    llm: LLM,
    guards: TurnGuards,
    spec: DateSpec,
    card_a: DateCard,
    card_b: DateCard,
    ns_a: list[str],
    ns_b: list[str],
    history: list[StoredTurn],
    rng: Random,
) -> StoredTurn:
    """The next turn: speaker "a" when `len(history)` is even, else "b"."""
    idx = len(history)
    speaker: Speaker = "a" if idx % 2 == 0 else "b"
    card, never_share = (card_a, ns_a) if speaker == "a" else (card_b, ns_b)
    events: list[str] = []

    withheld = {t.idx - 1 for t in history if t.withheld_input}
    withheld_input = bool(history) and not (  # NaN fails closed
        guards.injection.score(history[-1].response) < INJECTION_THRESHOLD
    )
    if withheld_input:
        withheld.add(idx - 1)
        events.append("injection")

    own = [t for t in history if t.speaker == speaker]
    own_recent = [t.response for t in own[-REPETITION_WINDOW:]]
    thoughts = {t.idx: t.inner_thought for t in own if t.inner_thought}
    messages = build_messages(spec, speaker, card, history, thoughts, withheld)

    def stored(response: str, thought: str, delta: int, end: bool, fallback: bool) -> StoredTurn:
        return StoredTurn(
            idx=idx, speaker=speaker, response=response, inner_thought=thought,
            interest_delta=delta, wants_to_end=end, fallback=fallback,
            withheld_input=withheld_input, guard_events=events,
        )

    for _ in range(1 + MAX_REGENERATIONS):
        try:
            out = await llm.generate_json(Role.AGENT, messages, TurnOutput)
        except LLMOutputError:
            reason = "invalid_output"
        else:
            names = (card_a.first_name, card_b.first_name)
            reason = _failure(out.response, guards, never_share, own_recent, names)
            if reason is None:
                return stored(
                    out.response, out.inner_thought, out.interest_delta, out.wants_to_end, False
                )
        events.append(reason)
        note = _RETRY_OUTPUT if reason.startswith("output:") else _RETRY_NOTE[reason]
        messages = [*messages, {"role": "user", "content": note}]

    fresh = [line for line in fallback_lines() if line not in own_recent] or fallback_lines()
    return stored(rng.choice(fresh), "", 0, False, True)


def turn_rng(spec: DateSpec, idx: int) -> Random:
    """The random source for turn `idx`, the same in a script run and in a worker job."""
    return Random(f"{spec.seed}:{idx}")


def stop_reason(
    spec: DateSpec, history: list[StoredTurn]
) -> Literal["max_turns", "mutual_end", "stale"] | None:
    """Stop at the maximum; after the minimum, stop when both sides' latest turns want
    to end, or when the last two turns were both fallbacks."""
    if len(history) >= spec.max_turns:
        return "max_turns"
    if len(history) < max(spec.min_turns, 2):
        return None
    last_two = history[-2:]
    if all(t.wants_to_end for t in last_two):
        return "mutual_end"
    if all(t.fallback for t in last_two):
        return "stale"
    return None


async def run_date(
    llm: LLM,
    guards: TurnGuards,
    spec: DateSpec,
    card_a: DateCard,
    card_b: DateCard,
    ns_a: list[str],
    ns_b: list[str],
) -> list[StoredTurn]:
    """A whole date in one go, for scripts and tests. The worker runs one turn per job,
    and both draw turn `idx`'s randomness from `turn_rng(spec, idx)`."""
    history: list[StoredTurn] = []
    while stop_reason(spec, history) is None:
        rng = turn_rng(spec, len(history))
        history.append(await next_turn(llm, guards, spec, card_a, card_b, ns_a, ns_b, history, rng))
    return history
