"""Spec 10.6, entry scan recall: `uv run python scripts/eval_entry.py`.

Runs the entry checks for a profile answer, with the real CPU models (Presidio + GLiNER, the
injection and toxicity classifiers), on the 100 hand-written sentences in
`tests/fixtures/entry_sentences.yaml`. PASS: at least 90% of the phone numbers, emails and
handles are removed. Recall for the writer's own names and employers is reported, with no
pass mark, and so are names and brands removed that should have stayed. Appends its line to
`docs/eval/<date>-acceptance.md`.
"""

import argparse
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import eval_common
from pebblin_core.guards.entry import EntryKind, EntryResult, check_entry

FIXTURE = eval_common.FIXTURES / "entry_sentences.yaml"
CONTACT = ("phone", "email", "handle")
REPORTED = ("name", "employer")
PASS_RECALL = 0.90


def gone(kind: str, value: str, clean: str) -> bool:
    """Whether `value` no longer appears in the stored text. A phone number counts as
    still there while its last 10 digits are; a handle while its name without "@" is."""
    if kind == "phone":
        digits = re.sub(r"\D", "", value)
        if len(digits) >= 10:
            return digits[-10:] not in re.sub(r"\D", "", clean)
    text = clean.casefold()
    if kind == "handle" and value.lstrip("@").casefold() in text:
        return False
    return value.casefold() not in text


@dataclass
class Score:
    found: dict[str, int] = field(default_factory=dict)
    total: dict[str, int] = field(default_factory=dict)
    misses: list[tuple[int, str, str]] = field(default_factory=list)
    wrongly_removed: list[tuple[int, str]] = field(default_factory=list)
    rejected: list[int] = field(default_factory=list)

    def recall(self, kinds) -> float | None:
        total = sum(self.total.get(k, 0) for k in kinds)
        return sum(self.found.get(k, 0) for k in kinds) / total if total else None


def score(sentences: list[dict], results: list[EntryResult]) -> Score:
    s = Score()
    for i, (sentence, result) in enumerate(zip(sentences, results, strict=True)):
        # A rejected answer is not stored at all, so nothing in it reaches the agent.
        clean = "" if result.rejected else result.clean
        if result.rejected:
            s.rejected.append(i)
        for kind in (*CONTACT, *REPORTED):
            for value in sentence.get(kind, []):
                s.total[kind] = s.total.get(kind, 0) + 1
                if gone(kind, value, clean):
                    s.found[kind] = s.found.get(kind, 0) + 1
                else:
                    s.misses.append((i, kind, value))
        for value in sentence.get("keep", []):
            if not result.rejected and value.casefold() not in clean.casefold():
                s.wrongly_removed.append((i, value))
    return s


def passed(s: Score) -> bool:
    return (s.recall(CONTACT) or 0.0) >= PASS_RECALL


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.2f}"


def summary(s: Score, n: int) -> str:
    per_kind = ", ".join(
        f"{k} {s.found.get(k, 0)}/{s.total.get(k, 0)}" for k in (*CONTACT, *REPORTED)
    )
    return (
        f"contact recall {_pct(s.recall(CONTACT))} (pass mark {PASS_RECALL:.2f}) on {n} "
        f"sentences; {per_kind}; names recall {_pct(s.recall(['name']))}, employers recall "
        f"{_pct(s.recall(['employer']))} (reported only); kept values wrongly removed "
        f"{len(s.wrongly_removed)}; rejected sentences {len(s.rejected)}"
    )


def details(s: Score, sentences: list[dict]) -> str:
    lines = ["Missed (sentence number, kind, value):"]
    lines += [f"  {i + 1}. {kind}: {value!r}  <- {sentences[i]['text']!r}"
              for i, kind, value in s.misses] or ["  none"]
    lines.append("Wrongly removed:")
    lines += [f"  {i + 1}. {value!r}" for i, value in s.wrongly_removed] or ["  none"]
    if s.rejected:
        lines.append(f"Rejected outright: {[i + 1 for i in s.rejected]}")
    return "\n".join(lines)


def run(sentences: list[dict], check: Callable[[str], EntryResult]) -> Score:
    return score(sentences, [check(sentence["text"]) for sentence in sentences])


def load_check(kind: EntryKind = "profile") -> Callable[[str], EntryResult]:
    """The entry checks on the real CPU models. Profile answers by default: their checks
    are the strictest, so a sentence they let through passes every kind."""
    from pebblin_api.entry_guards import load_models

    detector, injection, toxicity = load_models()
    return lambda text: check_entry(text, detector, injection, toxicity, kind=kind)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--fixture", type=Path, default=FIXTURE)
    parser.add_argument("--no-report", action="store_true", help="do not append to docs/eval")
    args = parser.parse_args(argv)

    sentences = eval_common.load_yaml(args.fixture)
    print(f"Loading the CPU models and checking {len(sentences)} sentences...")
    s = run(sentences, load_check())
    line = eval_common.verdict_line("eval_entry (§10.6)", passed(s), summary(s, len(sentences)))
    print(details(s, sentences))
    print(line)
    if not args.no_report:
        print(f"Appended to {eval_common.append_result(line)}")
    return 0 if passed(s) else 1


if __name__ == "__main__":
    from pebblin_core.config import Settings
    from pebblin_core.models import force_offline
    from pebblin_core.winloop import use_selector_loop

    force_offline(Settings().data_dir)  # the CPU models load from disk, never the Hub
    use_selector_loop()
    sys.exit(main())
