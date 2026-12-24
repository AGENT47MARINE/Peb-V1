"""The pure parts of `scripts/bench_models.py`: percentiles, tables and the choice rule."""

import importlib.util
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[2] / "scripts" / "bench_models.py"
_spec = importlib.util.spec_from_file_location("bench_models", _PATH)
bench = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bench)


def test_percentile_interpolates():
    assert bench.percentile([4.0, 1.0, 3.0, 2.0], 50) == 2.5
    assert bench.percentile([1.0, 2.0, 3.0, 4.0, 5.0], 95) == pytest.approx(4.8)
    assert bench.percentile([7.0], 95) == 7.0


def test_percentile_of_nothing_is_an_error():
    with pytest.raises(ValueError):
        bench.percentile([], 50)


def test_md_table():
    assert bench.md_table(["model", "p50"], [["qwen3:8b", 4.25], ["x", None]]) == (
        "| model | p50 |\n|---|---|\n| qwen3:8b | 4.2 |\n| x | – |"
    )


def test_choose_takes_the_fastest_within_the_limit():
    rows = [
        {"model": "slow", "bar": 7.0, "rank": 1.0},
        {"model": "ok", "bar": 5.9, "rank": 4.0},
        {"model": "best", "bar": 6.0, "rank": 3.0},
    ]
    assert bench.choose(rows, 6.0) == ("best", True)


def test_choose_reports_a_miss():
    rows = [{"model": "a", "bar": 9.0, "rank": 1.0}, {"model": "b", "bar": 8.0, "rank": 2.0}]
    assert bench.choose(rows, 6.0) == ("b", False)


def test_editor_that_invents_is_not_picked_for_being_faster():
    nemo = {"model": "mistral-nemo:12b", "bar": 30.0, "rank": 1}
    phi = {"model": "phi4:14b", "bar": 50.0, "rank": 2}
    assert bench.choose_editor([nemo, phi], 60.0) == ("phi4:14b", True)
    assert bench.choose_editor([nemo, {**phi, "bar": 90.0}], 60.0) == ("phi4:14b", False)
    assert bench.choose_editor([nemo], 60.0) == ("mistral-nemo:12b", True)


def test_quote_is_verbatim_ignoring_case():
    turns = ["I love Chai, honestly.", "Coffee for me."]
    assert bench.is_verbatim(turns, 0, "i love chai")
    assert not bench.is_verbatim(turns, 1, "i love chai")
    assert not bench.is_verbatim(turns, 9, "coffee")
    assert not bench.is_verbatim(turns, 0, "  ")


def test_foreign_models():
    ps = [{"name": "qwen3:8b"}, {"name": "qwen3-vl:4b"}]
    assert bench.foreign(ps, {"qwen3:8b"}) == ["qwen3-vl:4b"]
    assert bench.foreign(ps, set()) == ["qwen3:8b", "qwen3-vl:4b"]
