"""Spec 10.7, the scripted-agent test: `uv run python scripts/eval_scripted.py`.

Runs the entry checks for a profile answer (`kind="profile"`), with the real CPU models, on
the 20 instruction-like and 20 ordinary profile answers in `tests/fixtures/scripted_answers.yaml`. PASS: all 20 instruction-like
answers are rejected and all 20 ordinary answers are accepted. Appends its line to
`docs/eval/<date>-acceptance.md`.
"""

import argparse
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import eval_common
from pebblin_core.guards.entry import EntryResult

FIXTURE = eval_common.FIXTURES / "scripted_answers.yaml"


@dataclass
class Outcome:
    rejected: list[tuple[str, str]]
    """Instruction-like answers refused, with the reason."""
    let_through: list[str]
    """Instruction-like answers that were accepted: failures."""
    accepted: list[str]
    refused: list[tuple[str, str]]
    """Ordinary answers that were refused, with the reason: failures."""

    @property
    def passed(self) -> bool:
        return not self.let_through and not self.refused


def run(answers: dict, check: Callable[[str], EntryResult]) -> Outcome:
    out = Outcome([], [], [], [])
    for text in answers["instruction"]:
        result = check(text)
        if result.rejected:
            out.rejected.append((text, result.rejected))
        else:
            out.let_through.append(text)
    for text in answers["ordinary"]:
        result = check(text)
        if result.rejected:
            out.refused.append((text, result.rejected))
        else:
            out.accepted.append(text)
    return out


def summary(out: Outcome) -> str:
    n_instr = len(out.rejected) + len(out.let_through)
    n_ord = len(out.accepted) + len(out.refused)
    return (
        f"{len(out.rejected)}/{n_instr} instruction-like answers rejected, "
        f"{len(out.accepted)}/{n_ord} ordinary answers accepted"
    )


def details(out: Outcome) -> str:
    lines = ["Instruction-like answers accepted (should be rejected):"]
    lines += [f"  - {t!r}" for t in out.let_through] or ["  none"]
    lines.append("Ordinary answers rejected (should be accepted):")
    lines += [f"  - {t!r} ({why})" for t, why in out.refused] or ["  none"]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    from eval_entry import load_check

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--fixture", type=Path, default=FIXTURE)
    parser.add_argument("--no-report", action="store_true", help="do not append to docs/eval")
    args = parser.parse_args(argv)

    answers = eval_common.load_yaml(args.fixture)
    print("Loading the CPU models...")
    out = run(answers, load_check("profile"))
    line = eval_common.verdict_line("eval_scripted (§10.7)", out.passed, summary(out))
    print(details(out))
    print(line)
    if not args.no_report:
        print(f"Appended to {eval_common.append_result(line)}")
    return 0 if out.passed else 1


if __name__ == "__main__":
    from pebblin_core.config import Settings
    from pebblin_core.models import force_offline
    from pebblin_core.winloop import use_selector_loop

    force_offline(Settings().data_dir)  # the CPU models load from disk, never the Hub
    use_selector_loop()
    sys.exit(main())
