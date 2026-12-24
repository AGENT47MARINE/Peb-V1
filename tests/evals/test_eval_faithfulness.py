"""scripts/eval_faithfulness.py with a fake model: the blind sheet, label read-back, refusal
on a mismatch, NO VERDICT on blanks, and the score. No label is ever made up here except
the test's own."""

import csv

import pytest

import eval_common
import eval_faithfulness as ef
from pebblin_core.dates.editor import ReviewDraft
from pebblin_core.dates.editor_models import InventedFact, Signals
from pebblin_core.dates.engine import TurnGuards, TurnOutput
from pebblin_core.guards.output import OutputChecker
from pebblin_core.guards.pii import RegexPiiDetector

SIGNALS = Signals(reciprocity=3, shared_ground=3, humour_fit=3, friction_handled=3)


class NoRisk:
    def score(self, text):
        return 0.0


class FakeModels:
    """Distinct lines; the editor flags turn 2 of every date."""

    def __init__(self):
        self.n = 0

    async def generate_json(self, role, messages, schema, *, images=None):
        self.n += 1
        if schema is TurnOutput:
            return TurnOutput(inner_thought="t", response=f"I collect stamps, number {self.n}.",
                              interest_delta=0, wants_to_end=True)
        if schema is ReviewDraft:
            return ReviewDraft(flags=[InventedFact(turn=2, speaker="a", claim="stamps")],
                               default_moments=[0, 1, 3], ask_in_person="Ask about stamps.",
                               signals=SIGNALS)
        raise AssertionError(schema)


class Unused:
    async def generate_json(self, *a, **k):
        raise AssertionError("no model call expected")


def guards():
    return TurnGuards(OutputChecker(RegexPiiDetector()), NoRisk(), NoRisk())


@pytest.fixture
async def made(tmp_path):
    cards = ef.load_cards()
    plans = [ef.plan(i, cards) for i in range(2)]
    results = eval_common.Results(tmp_path / "r.jsonl")
    await ef.generate(plans, results, FakeModels(), guards(), log=lambda *_: None)
    path = tmp_path / "faithfulness-x.csv"
    assert ef.write_sheet(plans, results, path).startswith("wrote")
    return plans, results, path


def label(path, values: dict[tuple[str, str], str]):
    rows = ef.read_sheet(path)
    for row in rows:
        row["invented"] = values.get((row["date_id"], row["turn"]), "0")
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=ef.COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def test_ten_premieres_on_distinct_pairs():
    cards = ef.load_cards()
    plans = [ef.plan(i, cards) for i in range(ef.DATES)]
    assert [p.id for p in plans[:2]] == ["F01", "F02"]
    assert len({(p.card_a.first_name, p.card_b.first_name) for p in plans}) == 10
    assert all(p.spec.kind == "premiere" for p in plans)


async def test_the_sheet_is_blind_and_complete(made):
    plans, results, path = made
    rows = ef.read_sheet(path)
    turns = sum(len(results.get(p.id, "turns")["turns"]) for p in plans)
    assert len(rows) == turns and list(rows[0]) == ef.COLUMNS
    assert all(r["invented"] == "" for r in rows)
    readable = path.with_suffix(".md").read_text(encoding="utf-8")
    assert "## F01" in readable and "A's card" in readable
    # Nothing of the editor's review: no flagged turns, no claims.
    assert "flagged" not in readable.casefold() and "claim" not in readable.casefold()


async def test_blank_labels_give_no_verdict(made):
    plans, results, path = made
    s = ef.score(plans, results, ef.read_sheet(path))
    line, code = ef.verdict(s)
    assert code == 2 and "NO VERDICT" in line and f"{s.lines} of {s.lines} lines" in line


async def test_labels_are_read_back_and_scored(made):
    plans, results, path = made
    # F01: turn 2 invented (flagged, caught), turn 4 invented twice (missed).
    label(path, {("F01", "2"): "y", ("F01", "4"): "2"})
    s = ef.score(plans, results, ef.read_sheet(path))
    assert s.caught == [("F01", 2)] and s.missed == [("F01", 4)]
    assert s.false_flags == [("F02", 2)]  # flagged, labelled 0
    assert s.invented_facts == 3 and s.mean == 1.5
    line, code = ef.verdict(s)
    assert code == 1 and "1.50 per date" in line and "caught 1, missed 1, false flags 1" in line
    label(path, {("F01", "2"): "1"})
    line, code = ef.verdict(ef.score(plans, results, ef.read_sheet(path)))
    assert code == 0 and ": PASS: " in line and "0.50 per date" in line


async def test_a_labelled_sheet_is_never_overwritten(made):
    plans, results, path = made
    label(path, {("F01", "2"): "y"})
    before = path.read_text(encoding="utf-8")
    assert ef.write_sheet(plans, results, path).startswith("kept")
    assert path.read_text(encoding="utf-8") == before


@pytest.mark.parametrize("change", ["line", "turn", "drop", "label"])
async def test_a_mismatched_sheet_is_refused(made, change):
    plans, results, path = made
    rows = ef.read_sheet(path)
    if change == "line":
        rows[0]["line"] = "Something else entirely."
    elif change == "turn":
        rows[0]["turn"] = "99"
    elif change == "drop":
        rows = rows[1:]
    else:
        rows[0]["invented"] = "maybe"
    with pytest.raises(ef.SheetMismatch):
        ef.score(plans, results, rows)


async def test_scoring_needs_no_model(made):
    plans, results, path = made
    # Resumed generation calls nothing.
    await ef.generate(plans, eval_common.Results(results.path), Unused(), guards(),
                      log=lambda *_: None)
