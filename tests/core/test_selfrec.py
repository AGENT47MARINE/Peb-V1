"""The Phase 0b self-recognition check (scripts/validity_selfrec.py)."""

import importlib.util
import random
from datetime import date
from pathlib import Path

import pytest
from psycopg.types.json import Jsonb

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "validity_selfrec.py"


@pytest.fixture(scope="module")
def selfrec():
    spec = importlib.util.spec_from_file_location("validity_selfrec", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def practised(db, make_users):
    """`await practised("Asha", "woman", ["man"])`: a tester with a finished practice date."""

    async def make(name: str, gender: str, interested_in: list[str], status: str = "done") -> int:
        [user] = await make_users(1, first_name=name, gender=gender, interested_in=interested_in)
        [persona] = await make_users(
            1, first_name="Ravi", gender="man", interested_in=["woman"], is_synthetic=True,
            username=f"synth_{name}",
        )
        cur = await db.execute(
            "INSERT INTO dates (kind, user_a, user_b, scenario_id, spec, status) "
            "VALUES ('practice', %s, %s, 'first_hello', %s, %s) RETURNING id",
            (user, persona, Jsonb({}), status),
        )
        (date_id,) = await cur.fetchone()
        for idx, (speaker, text) in enumerate(
            [("a", f"I am {name}, hello Ravi"), ("b", f"Hi {name.upper()}!"), ("a", "bye")]
        ):
            await db.execute(
                "INSERT INTO date_turns (date_id, idx, speaker, response) VALUES (%s, %s, %s, %s)",
                (date_id, idx, speaker, text),
            )
        return user

    return make


async def test_three_transcripts_one_theirs_and_two_from_like_people(db, selfrec, practised):
    asha = await practised("Asha", "woman", ["man"])
    meena = await practised("Meena", "woman", ["man"])
    divya = await practised("Divya", "woman", ["man"])
    await practised("Karan", "man", ["woman"])  # other preferences, so never a distractor
    await practised("Neha", "woman", ["man"], status="failed")

    trials = {t.tester: t for t in await selfrec.load_trials(db, random.Random(1))}

    assert asha in trials
    trial = trials[asha]
    assert [t.owner for t in trial.options].count(asha) == 1
    assert {t.owner for t in trial.options} == {asha, meena, divya}


async def test_names_are_hidden(db, selfrec, practised):
    asha = await practised("Asha", "woman", ["man"])
    await practised("Meena", "woman", ["man"])
    await practised("Divya", "woman", ["man"])

    trials = await selfrec.load_trials(db, random.Random(1))

    shown = "\n".join(t.text for trial in trials for t in trial.options)
    for name in ("Asha", "ASHA", "Meena", "Divya", "Ravi"):
        assert name not in shown
    own = next(t for t in trials[0].options if t.owner == asha)
    assert own.text.splitlines()[0] == "This agent: I am [name], hello [name]"
    assert own.text.splitlines()[1] == "Other: Hi [name]!"


async def test_a_tester_with_too_few_others_gets_no_trial(db, selfrec, practised):
    await practised("Asha", "woman", ["man"])

    # Asha's own persona suits no one's preferences here, so there is no distractor.
    assert await selfrec.load_trials(db, random.Random(1)) == []


@pytest.mark.parametrize(
    "picks, verdict",
    [
        ([True, True, False], "PASS"),
        ([True, False, False], "FAIL"),
        ([True, True, False, False], "FAIL"),  # exactly half is not above 50%
        ([True, True], None),
    ],
)
def test_pass_needs_more_than_half_of_at_least_three(selfrec, picks, verdict):
    assert selfrec.verdict(picks) == verdict


def test_the_report_names_no_one_and_says_stop_on_a_fail(selfrec):
    text = selfrec.report([(4, False), (9, False), (11, True)], date(2026, 12, 24))

    assert "1 of 3" in text
    assert "FAIL" in text
    assert "stop feature work: fix intake and correction" in text
    assert "| 4 | no |" in text


@pytest.mark.parametrize("typed", [["AB", "b"], ["BC", "ABC", "", " b "], ["D", "b"]])
def test_only_a_single_letter_is_taken_as_the_pick(selfrec, monkeypatch, typed):
    # "AB" is a substring of "ABC", but it is no pick: it is asked again, never read as "A".
    trial = selfrec.Trial(
        tester=7,
        options=[selfrec.Transcript(1, "x"), selfrec.Transcript(7, "y"), selfrec.Transcript(2, "z")],
    )
    answers = iter(["", *typed])  # the first Enter hands the laptop over
    asked: list[str] = []

    def fake_input(prompt: str = "") -> str:
        asked.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", fake_input)
    assert selfrec._ask(trial, "asha") is True  # B is the tester's own
    assert len(asked) == 1 + len(typed)
