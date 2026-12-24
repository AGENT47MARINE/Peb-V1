"""The designed pairs (spec §9): 30 date-card pairs built to click and 30 built to clash,
from `data/validity/designed_pairs.yaml`. No model code."""

from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Literal

import yaml

from pebblin_core.persona.card import DateCard, PromptAnswer, QuickfireAnswer
from pebblin_core.persona.store import load_pet_peeves, load_prompts, load_quickfire

_PATH = Path(__file__).resolve().parents[4] / "data" / "validity" / "designed_pairs.yaml"

Label = Literal["click", "clash"]

PEEVE_HABITS: dict[str, tuple[str, str]] = {
    "late": ("early_or_late", "right"),
    "left_on_read": ("reply_now_or_later", "right"),
    "vague_plans": ("plan_or_wing", "right"),
    "dishes": ("tidy_or_chaos", "right"),
    "unsolicited_advice": ("advice_or_ear", "left"),
    "mansplaining": ("advice_or_ear", "left"),
    "speakerphone": ("text_or_call", "right"),
}
"""Pet peeve id -> the quick-fire answer (pair id, side) that is the habit triggering it."""


@dataclass(frozen=True)
class DesignedPair:
    key: str
    """"h01+h02": the two people's ids, a before b. Stable, so runs can resume by it."""
    card_a: DateCard
    card_b: DateCard
    label: Label

    @property
    def kinds(self) -> tuple[str, str]:
        """Each person's kind, a then b: "h" (home) or "o" (out), from their ids."""
        a, b = self.key.split("+")
        return a[0], b[0]


def _card(person_id: str, person: dict, core: dict[str, dict[str, str]]) -> DateCard:
    prompts, pairs, peeves = load_prompts(), load_quickfire(), load_pet_peeves()
    answers = {**core[person["kind"]], **person["quickfire"]}
    return DateCard(
        first_name=person["first_name"],
        age_band=person["age_band"],
        region=person["region"],
        interests=person["interests"],
        prompts=[
            PromptAnswer(question=prompts[pid].text, answer=answer)
            for pid, answer in person["prompts"].items()
        ],
        quickfire=[
            QuickfireAnswer(left=pairs[pid].left, right=pairs[pid].right, choice=choice)
            for pid, choice in answers.items()
        ],
        pet_peeves=[peeves[pid].text for pid in person["pet_peeves"]],
        hot_takes=person["hot_takes"],
        dealbreakers=person["dealbreakers"],
        topics=person["topics"],
        style_summary=person["style_summary"],
        style_notes=[],
        version=1,
        hash=f"designed:{person_id}",
    )


@cache
def _load() -> tuple[DesignedPair, ...]:
    data = yaml.safe_load(_PATH.read_text(encoding="utf-8"))
    cards = {pid: _card(pid, p, data["core_quickfire"]) for pid, p in data["people"].items()}
    return tuple(
        DesignedPair(f"{p['a']}+{p['b']}", cards[p["a"]], cards[p["b"]], p["label"])
        for p in data["pairs"]
    )


def designed_pairs() -> list[DesignedPair]:
    """All 60, in file order: clicks first, then clashes, each alternating the two kinds."""
    return list(_load())


# --- what the design rests on; the tests check every pair against these ---


def shared_interests(a: DateCard, b: DateCard) -> set[str]:
    return {i.casefold() for i in a.interests} & {i.casefold() for i in b.interests}


def _answers(card: DateCard) -> dict[tuple[str, str], str]:
    return {(q.left, q.right): q.choice for q in card.quickfire}


def agreement(a: DateCard, b: DateCard) -> tuple[int, int]:
    """(same, opposed): quick-fires both answered, the same way and the other way."""
    mine, theirs = _answers(a), _answers(b)
    both = mine.keys() & theirs.keys()
    same = sum(mine[k] == theirs[k] for k in both)
    return same, len(both) - same


def triggered_peeves(a: DateCard, b: DateCard) -> list[str]:
    """The ids of `a`'s pet peeves that one of `b`'s quick-fire answers is the habit of."""
    by_text = {c.text: pid for pid, c in load_pet_peeves().items()}
    pairs = load_quickfire()
    theirs = _answers(b)
    found = []
    for text in a.pet_peeves:
        pid = by_text.get(text)
        if pid in PEEVE_HABITS:
            pair_id, side = PEEVE_HABITS[pid]
            pair = pairs[pair_id]
            if theirs.get((pair.left, pair.right)) == side:
                found.append(pid)
    return found
