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


def _agent(model, p95):
    return {"model": model, "turn20": {"p95": p95}}


def test_agent_note_says_smaller_only_when_the_small_model_was_needed():
    small = bench.SMALL_AGENT
    text = bench.agent_note([_agent("qwen3:8b", 8.2), _agent(small, 5.8)], small, True)
    assert "qwen3:8b (8.2 s) misses" in text and "smaller" in text and "margin is small" in text
    text = bench.agent_note([_agent("qwen3:8b", 4.0), _agent("qwen3.5:9b", 12.0)], "qwen3:8b", True)
    assert "qwen3.5:9b (12.0 s) misses" in text
    assert "smaller" not in text and "~8–9B" not in text and "margin" not in text


def test_agent_note_when_nothing_meets_the_bar():
    text = bench.agent_note([_agent("qwen3:8b", 8.2)], "qwen3:8b", False)
    assert "No model meets" in text


def _editor(model, trailer_p50, review_max=34.0, gpu=49):
    return {"model": model, "trailer": {"p50": trailer_p50}, "review": {"max": review_max},
            "gpu_percent": gpu}


def test_editor_note_follows_the_results():
    phi, nemo = _editor("phi4:14b", 89.0), _editor("mistral-nemo:12b", 51.0)
    text = bench.editor_note([nemo, phi], "phi4:14b", True)
    assert "meets the bar" in text and "only 49%" in text and "faster but failed" in text
    text = bench.editor_note([phi], "phi4:14b", False)
    assert "misses the bar" in text and "meets" not in text and "nemo" not in text
    slow_nemo = _editor("mistral-nemo:12b", 120.0)
    text = bench.editor_note([slow_nemo, _editor("phi4:14b", 89.0, gpu=100)], "phi4:14b", True)
    assert "faster" not in text and "fit" not in text


def test_cold_start_note_states_the_headroom():
    editors = [{"model": "a", "cold_first_call_s": 70.0}, {"model": "b", "cold_first_call_s": 115.0}]
    assert "65 s under" in bench.cold_start_note(editors, 180)
    assert "20 s over" in bench.cold_start_note([{"model": "c", "cold_first_call_s": 200.0}], 180)
