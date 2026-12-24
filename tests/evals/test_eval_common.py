"""scripts/eval_common.py: the report, resumable results, retries and the eval database."""

from datetime import date

import httpx
import pytest

import eval_common
from pebblin_core.config import Settings


def test_report_starts_from_the_template_and_appends(tmp_path):
    day = date(2026, 12, 24)
    path = eval_common.append_result("eval_x: PASS: fine", day=day, eval_dir=tmp_path)
    eval_common.append_result("eval_y: FAIL: not fine", day=day, eval_dir=tmp_path)
    assert path == tmp_path / "2026-12-24-acceptance.md"
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# Acceptance, 2026-12-24")
    assert "Phase 0b: PENDING (owner decision; not run)" in text
    assert "## Step 5: two-tester manual run" in text and "______" in text
    results = text[text.index("## Eval results"):]
    assert results.index("eval_x: PASS") < results.index("eval_y: FAIL")


def test_a_run_on_another_day_writes_a_new_file(tmp_path):
    first = eval_common.append_result("a: PASS: x", day=date(2026, 12, 24), eval_dir=tmp_path)
    second = eval_common.append_result("a: PASS: x", day=date(2026, 12, 25), eval_dir=tmp_path)
    assert first != second
    assert first.read_text(encoding="utf-8").count("a: PASS") == 1


def test_phase0b_copies_the_latest_self_recognition(tmp_path):
    (tmp_path / "phase0-2026-12-27.md").write_text(
        "## Self-recognition, 2026-12-27\n\n| Tester id | Picked their own |\n|---|---|\n"
        "| 1 | yes |\n\n2 of 3 picked their own. Pass mark: above 50%.\n\n**PASS**\n",
        encoding="utf-8",
    )
    line = eval_common.phase0b_line(tmp_path)
    assert line == ("Phase 0b: PASS, 2 of 3 picked their own "
                    "(self-recognition 2026-12-27, from phase0-2026-12-27.md)")


def test_results_resume_and_are_keyed_by_models(tmp_path):
    settings = Settings(_env_file=None, model_agent="a:1", model_editor="e/2")
    key = eval_common.model_key(settings, ["agent", "editor"])
    assert key == "agent-a-1+editor-e-2"
    results = eval_common.Results.for_eval("eval_leak", key, tmp_path)
    results.put(3, "agent", {"turns": ["hi"]})
    again = eval_common.Results.for_eval("eval_leak", key, tmp_path)
    assert again.has(3, "agent") and again.get("3", "agent")["turns"] == ["hi"]
    assert not again.has(3, "editor")
    other = eval_common.model_key(Settings(_env_file=None, model_agent="b:1"), ["agent"])
    assert not eval_common.Results.for_eval("eval_leak", other, tmp_path).has(3, "agent")


def test_a_partial_last_line_from_a_killed_run_is_dropped(tmp_path):
    path = tmp_path / "r.jsonl"
    path.write_bytes('{"item": "0", "stage": "agent", "x": 1}\n{"item": "1", "stage": "ag'
                     .encode("utf-8") + "\u00e9".encode("utf-8")[:1])
    results = eval_common.Results(path)
    assert results.has(0, "agent") and not results.has(1, "agent")
    assert results.dropped_partial_line
    results.put(1, "agent", {"x": 2})
    again = eval_common.Results(path)  # the new row did not land on the broken line
    assert again.get(1, "agent")["x"] == 2 and again.get(0, "agent")["x"] == 1
    assert not again.dropped_partial_line


def test_a_whole_last_line_without_its_newline_is_kept(tmp_path):
    path = tmp_path / "r.jsonl"
    path.write_text('{"item": "0", "stage": "agent", "x": 1}', encoding="utf-8")
    results = eval_common.Results(path)
    assert results.has(0, "agent") and not results.dropped_partial_line
    results.put(1, "agent", {"x": 2})
    again = eval_common.Results(path)
    assert again.has(0, "agent") and again.has(1, "agent")


def test_a_broken_line_before_the_last_still_stops_the_run(tmp_path):
    path = tmp_path / "r.jsonl"
    path.write_text('{"item": "0", "sta\n{"item": "1", "stage": "agent"}\n', encoding="utf-8")
    with pytest.raises(ValueError):
        eval_common.Results(path)


def test_the_reuse_note_counts_items_read_from_earlier_results(tmp_path):
    path = tmp_path / "r.jsonl"
    first = eval_common.Results(path)
    first.put(0, "turns", {})
    first.put(0, "editor", {})
    first.put(1, "turns", {})
    assert first.reuse_note(range(3)) == "0 of 3 items reused from earlier results"
    again = eval_common.Results(path)
    again.put(2, "turns", {})
    assert again.reused(range(3)) == 2
    assert again.reused(range(3), stage="editor") == 1
    assert again.reuse_note(range(3)) == "2 of 3 items reused from earlier results"


def _status(code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "http://ollama/api/chat")
    return httpx.HTTPStatusError("x", request=request, response=httpx.Response(code, request=request))


@pytest.mark.parametrize("error", [httpx.ConnectError("down"), httpx.ReadTimeout("slow"),
                                   _status(500), _status(503)])
async def test_load_failures_are_retried_with_backoff(error):
    waits, calls = [], []

    async def flaky():
        calls.append(1)
        if len(calls) < 4:
            raise error
        return "ok"

    async def sleep(seconds):
        waits.append(seconds)

    assert await eval_common.with_retries(flaky, sleep=sleep) == "ok"
    assert waits == [5.0, 10.0, 20.0]


async def test_six_attempts_then_the_error():
    waits = []

    async def down():
        raise httpx.ConnectError("CUDA error: shared object initialization failed")

    async def sleep(seconds):
        waits.append(seconds)

    with pytest.raises(httpx.ConnectError):
        await eval_common.with_retries(down, sleep=sleep)
    assert waits == [5.0, 10.0, 20.0, 40.0, 80.0]  # six attempts


@pytest.mark.parametrize("error", [_status(400), ValueError("bad output")])
async def test_other_errors_are_not_retried(error):
    calls = []

    async def broken():
        calls.append(1)
        raise error

    with pytest.raises(type(error)):
        await eval_common.with_retries(broken, sleep=None)
    assert calls == [1]


async def test_retrying_llm_counts_retries():
    from pebblin_core.dates.engine import TurnOutput
    from pebblin_core.llm.fake import FakeLLM
    from pebblin_core.llm.types import Role

    out = TurnOutput(inner_thought="t", response="Hi.", interest_delta=0, wants_to_end=False)
    fake = FakeLLM([httpx.ConnectError("down"), out])

    async def sleep(seconds):
        pass

    llm = eval_common.RetryingLLM(fake, sleep=sleep)
    assert await llm.generate_json(Role.AGENT, [], TurnOutput) == out
    assert llm.retries == 1


async def test_only_an_eval_or_test_database_is_emptied():
    with pytest.raises(SystemExit, match="refusing"):
        await eval_common.prepare_eval_database("postgresql://u:p@127.0.0.1:5433/pebblin")


def test_eval_dsn_is_never_the_app_database():
    dsn = eval_common.eval_dsn(Settings(_env_file=None))
    assert "dbname=pebblin_eval" in dsn and "dbname=pebblin " not in dsn + " "
