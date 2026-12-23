"""Date scenarios and the per-date spec. Imports no model code, so the API may use it."""

from functools import cache
from pathlib import Path
from random import Random
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict

from pebblin_core.persona.card import DateCard

_DATA = Path(__file__).resolve().parents[4] / "data"

DateKind = Literal["short", "practice", "premiere"]
Speaker = Literal["a", "b"]
Energy = Literal["chatty", "dry", "curious"]

PREMIERE_SCENARIOS = ("coffee", "weekend_trip", "mild_disagreement", "hot_takes")
_TURNS: dict[str, tuple[int, int]] = {"short": (6, 8), "practice": (8, 8), "premiere": (10, 20)}
_PREMIERE_BEATS = 3
_BEAT_GAP = (3, 5)
"""Turns between one premiere beat and the next."""


class Scenario(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    title: str
    setting: str
    beat_pool: list[str]
    friction_turns: tuple[int, int]
    """The window, in turn indices, that the first beat lands in."""


class DateSpec(BaseModel):
    """Everything fixed for a date before its first turn. Stored as `dates.spec` and
    rebuilt from it with `DateSpec.model_validate`, so per-turn jobs see the same spec."""

    kind: DateKind
    min_turns: int
    max_turns: int
    scenario_id: str
    beats: dict[int, str]
    """Director beat text by turn index."""
    energies: dict[Speaker, Energy]
    seed: int


@cache
def load_scenarios() -> dict[str, Scenario]:
    entries = yaml.safe_load((_DATA / "scenarios.yaml").read_text(encoding="utf-8"))
    pools = yaml.safe_load((_DATA / "beats.yaml").read_text(encoding="utf-8"))
    return {e["id"]: Scenario(**e, beat_pool=pools[e["id"]]) for e in entries}


def energy_for(card: DateCard | None) -> Energy:
    """`None`, a card not built yet, counts as chatty: the runner sets energies again at
    turn 0, from the cards the date runs on."""
    if card is None:
        return "chatty"
    if card.hot_takes:
        return "dry"
    if len(card.interests) >= 3:
        return "curious"
    return "chatty"


def make_spec(
    kind: DateKind,
    rng: Random,
    card_a: DateCard | None,
    card_b: DateCard | None,
    *,
    scenario: str | None = None,
) -> DateSpec:
    """Short and practice dates are a first hello with one beat; a premiere draws one of
    four scenarios, with a friction beat early and more after it. `scenario` forces one."""
    if scenario is None:
        scenario = "first_hello" if kind != "premiere" else rng.choice(PREMIERE_SCENARIOS)
    chosen = load_scenarios()[scenario]
    min_turns, max_turns = _TURNS[kind]
    at = [rng.randint(*chosen.friction_turns)]
    if kind == "premiere":
        while len(at) < _PREMIERE_BEATS and (step := at[-1] + rng.randint(*_BEAT_GAP)) < max_turns:
            at.append(step)
    texts = rng.sample(chosen.beat_pool, len(at))
    return DateSpec(
        kind=kind,
        min_turns=min_turns,
        max_turns=max_turns,
        scenario_id=scenario,
        beats=dict(zip(at, texts)),
        energies={"a": energy_for(card_a), "b": energy_for(card_b)},
        seed=rng.randrange(2**31),
    )
