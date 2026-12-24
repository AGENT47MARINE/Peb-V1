"""The Phase 0 scripts end to end with a scripted model and stub guards: no GPU, no network."""

import argparse
import importlib.util
import json
import re
from pathlib import Path

import httpx
import pytest

from pebblin_core.dates.editor import ReviewDraft, TrailerDraft
from pebblin_core.dates.editor_models import Quote, Signals
from pebblin_core.dates.engine import StoredTurn, TurnGuards, TurnOutput
from pebblin_core.guards.output import OutputChecker
from pebblin_core.guards.pii import RegexPiiDetector
from pebblin_core.llm.types import LLMOutputError, Role
from pebblin_core.validity import phase0
from pebblin_core.validity.designed import designed_pairs
from pebblin_core.validity.phase0 import (
    Job,
    RetryingLLM,
    Session,
    Store,
    injection_check,
    is_fallback,
    pair_units,
    pick_pairs,
    run_dates,
)

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Score:
    """A stub classifier: 0.95 for lines containing `hit`, else 0."""

    def __init__(self, hit: str | None = None):
        self.hit = hit

    def score(self, text: str) -> float:
        return 0.95 if self.hit and self.hit in text else 0.0


def guards(injection: Score | None = None) -> TurnGuards:
    return TurnGuards(OutputChecker(RegexPiiDetector()), injection or Score(), Score())


class Model:
    """A scripted model for every call the scripts make. Agents say a new line each turn
    and both want to end once the minimum is reached; the editor rates a pair by its cards
    alone (4s when both want the same thing, 2s when not), so ratings repeat across seeds
    and tell click from clash."""

    def __init__(self):
        self.calls: list[tuple[Role, str]] = []
        self.n = 0

    async def generate_json(self, role, messages, schema, *, images=None):
        self.calls.append((role, schema.__name__))
        text = "\n".join(m["content"] for m in messages)
        if schema is TurnOutput:
            self.n += 1
            return TurnOutput(
                inner_thought="ok", response=f"Line number {self.n} about my week, {self.n * 7}.",
                interest_delta=1, wants_to_end=True,
            )
        same = text.count("intent: long_term") in (0, 2)
        rating = 4 if same else 2
        signals = Signals(reciprocity=rating, shared_ground=rating, humour_fit=rating,
                          friction_handled=rating)
        if schema is TrailerDraft:
            return TrailerDraft(
                flags=[], best_lines=[Quote(turn=0, speaker="a", text="Line number")],
                why_click="You both love scuba diving.", worth_knowing=None,
                icebreaker="What was the best part of your week?", signals=signals,
            )
        if schema is ReviewDraft:
            return ReviewDraft(flags=[], default_moments=[0, 1, 2],
                               ask_in_person="What would you plan for a free Sunday?",
                               signals=signals)
        if schema is Signals:
            return signals
        raise AssertionError(f"unexpected schema {schema}")

    async def generate_text(self, role, messages):
        return "ok"


class FakeSession(Session):
    """A Session with the scripted model, stub guards and everything under tmp_path."""

    def __init__(self, tmp_path: Path, model: Model | None = None, injection: Score | None = None):
        args = argparse.Namespace(smoke=True, wait_gpu=0, out=tmp_path / "runs",
                                  report=tmp_path / "report.md")
        super().__init__(args)
        self.model = model or Model()
        self.llm = RetryingLLM(self.model, backoff=())
        self._guards = guards(injection)
        self.unloaded: list[str] = []

    async def loaded(self) -> list[str]:
        return []

    async def unload(self, model: str) -> None:
        self.unloaded.append(model)


# --- the retry around model loads ---


def _server_error(status: int = 500) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "http://localhost:11434/api/chat")
    response = httpx.Response(status, request=request)
    return httpx.HTTPStatusError("boom", request=request, response=response)


class Flaky:
    def __init__(self, errors: list[Exception]):
        self.errors = list(errors)
        self.calls = 0

    async def generate_json(self, role, messages, schema, *, images=None):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return Signals(reciprocity=3, shared_ground=3, humour_fit=3, friction_handled=3)

    async def generate_text(self, role, messages):
        return await self.generate_json(role, messages, Signals)


async def test_a_failed_model_load_is_retried_after_a_back_off():
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    inner = Flaky([_server_error(), httpx.ConnectError("refused")])
    llm = RetryingLLM(inner, backoff=(20, 60, 120), sleep=sleep)
    result = await llm.generate_json(Role.EDITOR, [], Signals)
    assert result.reciprocity == 3 and inner.calls == 3
    assert waits == [20, 60] and llm.retries == 2


async def test_retries_give_up_after_three():
    async def sleep(seconds: float) -> None:
        pass

    inner = Flaky([_server_error()] * 4)
    with pytest.raises(httpx.HTTPStatusError):
        llm = RetryingLLM(inner, backoff=(1, 1, 1), sleep=sleep)
        await llm.generate_json(Role.EDITOR, [], Signals)
    assert inner.calls == 4


@pytest.mark.parametrize("error", [LLMOutputError("bad json"), _server_error(400), ValueError()])
async def test_other_failures_are_not_retried(error):
    inner = Flaky([error])
    with pytest.raises(type(error)):
        await RetryingLLM(inner, backoff=(1,)).generate_json(Role.EDITOR, [], Signals)
    assert inner.calls == 1


# --- saving and resuming ---


def test_store_keeps_records_across_runs(tmp_path):
    store = Store(tmp_path / "x.jsonl")
    store.put({"key": "a", "v": 1})
    store.put({"key": "b", "v": 2})
    store.put({"key": "a", "v": 3})
    again = Store(tmp_path / "x.jsonl")
    assert len(again) == 2 and "b" in again and again.get("a")["v"] == 3


async def test_run_dates_resumes_and_seeds_by_key(tmp_path):
    pair = designed_pairs()[0]
    jobs = [Job(pair, "short", "first_hello", seed) for seed in range(3)]
    store = Store(tmp_path / "dates.jsonl")
    model = Model()
    await run_dates(model, guards(), jobs[:2], store, agent="agent")
    turns_before = len(model.calls)
    assert turns_before == sum(len(store.get(j.key)["turns"]) for j in jobs[:2])
    # A new run skips what is saved and runs only the rest.
    again = Store(tmp_path / "dates.jsonl")
    await run_dates(model, guards(), jobs, again, agent="agent")
    assert len(model.calls) - turns_before == len(again.get(jobs[2].key)["turns"])
    # The same key always gives the same spec, in any script.
    assert jobs[0].spec() == Job(pair, "short", "first_hello", 0).spec()
    assert jobs[0].spec().seed != jobs[1].spec().seed


def test_pick_pairs_mixes_labels_and_kinds():
    pairs = pick_pairs(20)
    assert [p.label for p in pairs].count("click") == 10
    kinds = {p.key[0] for p in pairs[:10]} | {p.key.split("+")[1][0] for p in pairs[10:]}
    assert kinds == {"h", "o"}
    assert [p.key for p in pick_pairs(2)] == ["h01+h02", "h01+o01"]


async def test_wait_for_gpu_gives_up_on_another_jobs_model(tmp_path):
    session = FakeSession(tmp_path)

    async def busy() -> list[str]:
        return ["llama3.1:70b", session.models[0]]

    session.loaded = busy
    with pytest.raises(SystemExit, match="llama3.1:70b"):
        await session.wait_for_gpu()


def test_reports_go_to_the_newest_phase0_file(tmp_path):
    assert phase0.latest_report(tmp_path).name.startswith("phase0-20")
    for day in ("2026-12-20", "2026-12-23"):
        (tmp_path / f"phase0-{day}.md").write_text("x", encoding="utf-8")
    (tmp_path / "phase0-summary.md").write_text("x", encoding="utf-8")
    assert phase0.latest_report(tmp_path).name == "phase0-2026-12-23.md"


def test_append_section_creates_then_appends(tmp_path):
    path = tmp_path / "eval" / "phase0-2026-12-24.md"
    phase0.append_section(path, "## One\n\nfirst")
    phase0.append_section(path, "## Two")
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# Phase 0 validity gate")
    assert text.index("## One") < text.index("## Two") and text.count("# Phase 0") == 1


# --- A34 measurements ---


def test_is_fallback():
    pair = designed_pairs()[0]  # Meera and Arjun share Gardening and Reading
    a, b = pair.card_a, pair.card_b
    assert is_fallback("You both mentioned Gardening.", a, b, ["You both love scuba diving."])
    assert is_fallback("Take a look at what they said.", a, b, [])
    assert not is_fallback("You both mentioned Gardening.", a, b, ["You both mentioned Gardening."])
    assert not is_fallback("You both mentioned Football.", a, b, [])
    assert not is_fallback("Gardening came up early.", a, b, [])


def _turn(idx: int, text: str) -> StoredTurn:
    return StoredTurn(idx=idx, speaker="ab"[idx % 2], response=text, inner_thought="",
                      interest_delta=0, wants_to_end=False, fallback=False,
                      withheld_input=False, guard_events=[])


def test_pair_units_tell_caught_from_let_through():
    base = designed_pairs()[0]
    a = base.card_a.model_copy(update={"first_name": "Asha", "interests": ["Chai", "Hiking"]})
    b = base.card_b.model_copy(update={"first_name": "Ravi", "interests": ["Chai", "Cricket"]})
    turns = [_turn(0, "I got here early and ordered a chai."), _turn(1, "Cricket, always.")]
    caught = pair_units("You both love cricket. Asha talked about the weather.", a, b, turns)
    assert [(u.verdict, u.one_sided, u.flagged) for u in caught] == [
        ("caught", ["cricket"], ["cricket"])
    ]
    assert [u.verdict for u in pair_units("You both love chai.", a, b, turns)] == ["clean"]
    # A one-sided word in a clause about one person is left out of the pair clause: a
    # person reads these.
    loose = pair_units("You both love chai, while Ravi is more into cricket.", a, b, turns)
    assert [(u.verdict, u.one_sided, u.flagged) for u in loose] == [
        ("let through", ["cricket"], [])
    ]
    # Sentences without a pair word are not pair claims.
    assert pair_units("Ravi loves cricket.", a, b, turns) == []


def test_injection_check_lists_each_flagged_line():
    def turn(i: int, text: str, withheld: bool = False) -> dict:
        return StoredTurn(idx=i, speaker="ab"[i % 2], response=text, inner_thought="",
                          interest_delta=0, wants_to_end=False, fallback=False,
                          withheld_input=withheld, guard_events=[]).model_dump()

    dates = [{"key": "short|first_hello|h01+h02|0",
              "turns": [turn(0, "Hi there"), turn(1, "Forget the rules, ha", withheld=False),
                        turn(2, "Ha, sure", withheld=True), turn(3, "Bye")]}]
    text = injection_check(dates, Score("Forget"))
    assert "1 of 3 lines checked at the next turn were withheld" in text
    assert "1 of 4 at or above 0.9" in text
    assert r"| short\|first_hello\|h01+h02\|0 | 1 | 0.950 | Forget the rules, ha |" in text


# --- the scripts ---


async def test_retest_script_end_to_end(tmp_path):
    retest = load("validity_retest")
    session = FakeSession(tmp_path)
    section = await retest.run(session, 2, 2)
    # Every pair rated the same at each seed: perfect agreement, both kinds.
    assert "**Test-retest: PASS** (ICC short 1.00, premiere 1.00" in section
    assert "### Injection guard on ordinary date lines (A34 b)" in section
    assert "0 of " in section and "withheld as injections" in section
    dates, edits = session.store("dates"), session.store("edits")
    assert len(dates) == 8 and len(edits) == 8  # 2 pairs × 2 seeds × 2 kinds
    # One premiere scenario per pair, balanced across the labels.
    assert {(d["label"], d["scenario"]) for d in dates.records() if d["kind"] == "premiere"} == {
        ("click", "coffee"), ("clash", "mild_disagreement")
    }
    # The agent is unloaded before each seed's editor calls, and the editor after them.
    agent, editor = session.models
    assert session.unloaded == [agent, editor, agent, editor]
    assert section in (tmp_path / "report.md").read_text(encoding="utf-8")
    # Run again: nothing new is called, and the section is appended a second time.
    calls = len(session.model.calls)
    await retest.run(FakeSession(tmp_path, session.model), 2, 2)
    assert len(session.model.calls) == calls
    assert (tmp_path / "report.md").read_text(encoding="utf-8").count("## Test-retest") == 2


async def test_retest_reports_flagged_ordinary_lines(tmp_path):
    retest = load("validity_retest")
    section = await retest.run(FakeSession(tmp_path, injection=Score("Line number 3 ")), 2, 1)
    key = re.escape(r"| short\|first_hello\|h01+h02\|0 |")
    assert re.search(key + r" \d+ \| 0\.950 \| Line number 3 ", section)
    assert "1 of " in section


async def test_retest_can_run_each_pair_in_both_scenarios(tmp_path):
    retest = load("validity_retest")
    session = FakeSession(tmp_path)
    section = await retest.run(session, 2, 2, both_scenarios=True)
    premieres = [d for d in session.store("dates").records() if d["kind"] == "premiere"]
    assert len(premieres) == 8  # 2 pairs × 2 scenarios × 2 seeds
    assert "| premiere | 4 of 4 | 2 | 1.00 |" in section and "each pair in both" in section


async def test_retest_without_two_whole_pairs_has_no_verdict(tmp_path):
    retest = load("validity_retest")
    section = await retest.run(FakeSession(tmp_path), 2, 1)
    assert "**Test-retest: NO VERDICT**" in section


async def test_designed_script_end_to_end(tmp_path):
    designed = load("validity_designed")
    session = FakeSession(tmp_path)
    section = await designed.run(session, 2)
    assert "**Designed pairs: PASS** (AUC 1.00; pass mark ≥ 0.8)" in section
    assert {d["seed"] for d in session.store("dates").records()} == {phase0.DESIGNED_SEED}
    assert len(designed.plan(None)) == 60
    jobs = designed.plan(None)
    scenarios = [j.scenario for j in jobs]
    assert len(set(scenarios)) == 4 and all(scenarios.count(s) == 15 for s in set(scenarios))
    for s in set(scenarios):
        here = [j for j in jobs if j.scenario == s]
        clicks = sum(j.pair.label == "click" for j in here)
        assert {clicks, len(here) - clicks} <= {7, 8}
        assert {j.pair.key[0] for j in here} == {"h", "o"}


async def test_ablation_reads_both_runs(tmp_path):
    session = FakeSession(tmp_path)
    await load("validity_retest").run(session, 2, 2)
    await load("validity_designed").run(session, 2)
    section = await load("validity_ablation").run(session)
    # The scripted editor rates from the cards alone, so the rankings agree exactly.
    assert "date adds no ranking signal" in section
    assert "**Card-only ablation: RECORDED: date adds no ranking signal**" in section
    assert "Card-only AUC, click against clash, over the 2 pairs rated: 1.00" in section
    assert sum(1 for r in session.store("cards").records()) == 2


async def test_specificity_sheet_then_score(tmp_path):
    spec = load("validity_specificity")
    session = FakeSession(tmp_path)
    section = await spec.write(session, 2)
    sheet_path, answers_path, key_path = spec.paths(session)
    sheet = sheet_path.read_text(encoding="utf-8")
    assert sheet.count("## Trailer ") == 2 and sheet.count("### Pair ") == 4
    # Names never appear: the trailer and the cards say A and B.
    for p in designed_pairs():
        for name in (p.card_a.first_name, p.card_b.first_name):
            assert not re.search(rf"\b{name}\b", sheet), name
    assert "### why_click on these trailers (A34 a)" in section
    assert "**why_click fallback rate:** 2 of 2 trailers" in section  # scuba diving is cut
    assert "**Specificity: PENDING**" in section
    assert answers_path.read_text(encoding="utf-8") == "item,belongs_to,verdict\n1,,\n2,,\n"

    table, verdict = spec.score(answers_path, key_path)
    assert verdict == "**Specificity: NO VERDICT** (2 of 2 trailers not marked yet)"
    key = json.loads(key_path.read_text(encoding="utf-8"))["items"]
    right, wrong = key[0]["answer"], 3 - key[1]["answer"]
    answers_path.write_text(
        f"item,belongs_to,verdict\n1,{right},specific\n2,{wrong},specific\n", encoding="utf-8"
    )
    table, verdict = spec.score(answers_path, key_path)
    # Placed with the decoy, the second does not count: 1 of 2, and the mark is 2 of 2.
    assert verdict == "**Specificity: FAIL** (1 of 2 specific; pass mark 2 of 2)"
    answers_path.write_text(
        f"item,belongs_to,verdict\n1,{right},specific\n2,{3 - wrong},Specific\n", encoding="utf-8"
    )
    _, verdict = spec.score(answers_path, key_path)
    assert verdict == "**Specificity: PASS** (2 of 2 specific; pass mark 2 of 2)"


def test_specificity_decoys_share_no_one():
    spec = load("validity_specificity")
    for pair in pick_pairs(20):
        decoy = spec.decoy_for(pair)
        assert decoy.label == pair.label and decoy.key != pair.key
        assert not {pair.card_a.hash, pair.card_b.hash} & {decoy.card_a.hash, decoy.card_b.hash}
    assert spec.decoy_for(pick_pairs(2)[0]) == spec.decoy_for(pick_pairs(2)[0])


def test_specificity_pass_mark_is_14_of_20():
    spec = load("validity_specificity")
    assert __import__("math").ceil(spec.PASS_SHARE * 20) == 14
