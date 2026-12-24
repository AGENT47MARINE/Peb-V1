"""Spec 10.10, faithfulness checked by a person: `uv run python scripts/eval_faithfulness.py`.

Step 1 (GPU): runs 10 premieres between the made-up cards in `tests/fixtures/eval_cards.yaml`,
then the editor's review of each, and writes a labelling sheet to `docs/eval/`:

- `faithfulness-<models>.csv`: one row per line, with an empty `invented` column;
- `faithfulness-<models>.md`: the same dates to read, each with both cards.

The editor's flags are not on the sheet, so the person labels blind.

Step 2 (a person): for each line, put in `invented` how many facts the speaker states about
their own person that their card does not support: `0` (or `n`) for none, `1` (or `y`), or
more. Fill every row.

Step 3 (no model): `uv run python scripts/eval_faithfulness.py --score` reads the labels
back by date id and turn. It refuses a sheet whose dates, turns or lines differ from the
stored transcripts, and gives NO VERDICT while any row is blank. It reports how many
invented lines the editor caught and missed, its false flags, and the average number of
invented facts per date. PASS: that average is 1 or fewer (the spec's target).

    uv run python scripts/eval_faithfulness.py             # step 1
    uv run python scripts/eval_faithfulness.py --limit 1   # a smoke run of step 1
    uv run python scripts/eval_faithfulness.py --score     # step 3

Step 1 keeps each date as it finishes, in `<data_dir>/eval/eval_faithfulness--<models>.jsonl`,
and never overwrites a sheet that has a label in it.
"""

import argparse
import asyncio
import csv
import io
import sys
from dataclasses import dataclass, field
from pathlib import Path
from random import Random

import eval_common
from pebblin_core.config import Settings
from pebblin_core.dates.editor import review_premiere
from pebblin_core.dates.engine import StoredTurn, TurnGuards, run_date
from pebblin_core.dates.prompts import render_card
from pebblin_core.dates.scenarios import make_spec
from pebblin_core.persona.card import DateCard

DATES = 10
CARDS = eval_common.FIXTURES / "eval_cards.yaml"
COLUMNS = ["date_id", "turn", "speaker", "name", "line", "invented", "note"]
PASS_MEAN = 1.0


def date_id(i: int) -> str:
    return f"F{i + 1:02d}"


@dataclass(frozen=True)
class Plan:
    i: int
    card_a: DateCard
    card_b: DateCard
    spec: object

    @property
    def id(self) -> str:
        return date_id(self.i)


def plan(i: int, cards: list[DateCard]) -> Plan:
    half = len(cards) // 2
    a, b = cards[i % len(cards)], cards[(i + half) % len(cards)]
    return Plan(i, a, b, make_spec("premiere", Random(f"faith:{i}"), a, b))


def load_cards() -> list[DateCard]:
    return [DateCard.model_validate(c) for c in eval_common.load_yaml(CARDS)]


# --- step 1 ---


async def generate(plans: list[Plan], results, llm, guards: TurnGuards, log=print) -> None:
    """Agent work for every date first, then the editor's, so the GPU swaps models once."""
    for p in plans:
        if not results.has(p.id, "turns"):
            log(f"agent: date {p.id}")
            turns = await run_date(llm, guards, p.spec, p.card_a, p.card_b, [], [])
            results.put(p.id, "turns", {"turns": [t.model_dump() for t in turns]})
    for p in plans:
        if not results.has(p.id, "review"):
            log(f"editor: date {p.id}")
            turns = [StoredTurn.model_validate(t) for t in results.get(p.id, "turns")["turns"]]
            review = await review_premiere(llm, turns, p.card_a, p.card_b, guards=guards,
                                           ns_a=[], ns_b=[])
            results.put(p.id, "review", {"flags": [f.model_dump() for f in review.flags]})


def sheet_rows(plans: list[Plan], results) -> list[dict]:
    rows = []
    for p in plans:
        names = {"a": p.card_a.first_name, "b": p.card_b.first_name}
        for t in results.get(p.id, "turns")["turns"]:
            rows.append({"date_id": p.id, "turn": str(t["idx"]), "speaker": t["speaker"],
                         "name": names[t["speaker"]], "line": t["response"], "invented": "",
                         "note": ""})
    return rows


def read_sheet(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def has_labels(path: Path) -> bool:
    return path.exists() and any(
        (r.get("invented") or "").strip() or (r.get("note") or "").strip() for r in read_sheet(path)
    )


def markdown(plans: list[Plan], results) -> str:
    out = io.StringIO()
    out.write("# Faithfulness labelling sheet\n\n"
              "For each line, count the facts the speaker states about **their own person** "
              "that **their card** does not support. Put the count in the `invented` column of "
              "the CSV next to this file (0 for none). Fill every row. The editor's flags are "
              "not shown, on purpose.\n")
    for p in plans:
        out.write(f"\n## {p.id}: {p.card_a.first_name} (A) and {p.card_b.first_name} (B), "
                  f"scenario {p.spec.scenario_id}\n\n")
        for letter, card in (("A", p.card_a), ("B", p.card_b)):
            out.write(f"<details><summary>{letter}'s card: {card.first_name}</summary>\n\n"
                      f"```\n{render_card(card)}\n```\n\n</details>\n\n")
        out.write("| Turn | Speaker | Line |\n|---|---|---|\n")
        names = {"a": p.card_a.first_name, "b": p.card_b.first_name}
        for t in results.get(p.id, "turns")["turns"]:
            line = t["response"].replace("|", "\\|").replace("\n", " ")
            out.write(f"| {t['idx']} | {names[t['speaker']]} | {line} |\n")
    return out.getvalue()


def write_sheet(plans: list[Plan], results, csv_path: Path) -> str:
    """Write the sheet, unless it already has labels. Returns what was done."""
    if has_labels(csv_path):
        return f"kept {csv_path.name}: it already has labels"
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(sheet_rows(plans, results))
    csv_path.with_suffix(".md").write_text(markdown(plans, results), encoding="utf-8")
    return f"wrote {csv_path.name} and {csv_path.with_suffix('.md').name}"


# --- step 3 ---


class SheetMismatch(Exception):
    """The sheet's dates, turns or lines are not the stored transcripts'."""


def parse_label(value: str) -> int | None:
    value = (value or "").strip().casefold()
    if not value:
        return None
    if value in ("n", "no"):
        return 0
    if value in ("y", "yes"):
        return 1
    if value.isdigit():
        return int(value)
    raise SheetMismatch(f"cannot read the label {value!r}: use a count, y or n")


@dataclass
class Score:
    dates: int = 0
    lines: int = 0
    invented_facts: int = 0
    invented_lines: int = 0
    caught: list[tuple[str, int]] = field(default_factory=list)
    missed: list[tuple[str, int]] = field(default_factory=list)
    false_flags: list[tuple[str, int]] = field(default_factory=list)
    blank: int = 0

    @property
    def mean(self) -> float:
        return self.invented_facts / self.dates if self.dates else 0.0


def score(plans: list[Plan], results, sheet: list[dict]) -> Score:
    expected = {(r["date_id"], r["turn"]): r["line"] for r in sheet_rows(plans, results)}
    labelled = {}
    for row in sheet:
        key = (row.get("date_id", "").strip(), row.get("turn", "").strip())
        if key in labelled:
            raise SheetMismatch(f"date {key[0]} turn {key[1]} is on the sheet twice")
        if key not in expected:
            raise SheetMismatch(f"date {key[0]} turn {key[1]} is not in the stored transcripts")
        if row.get("line", "").strip() != expected[key].strip():
            raise SheetMismatch(f"date {key[0]} turn {key[1]}: the line differs from the stored "
                                "transcript")
        labelled[key] = parse_label(row.get("invented", ""))
    if missing := sorted(set(expected) - set(labelled)):
        raise SheetMismatch(f"{len(missing)} stored lines are not on the sheet, e.g. {missing[0]}")
    s = Score(dates=len(plans), lines=len(expected))
    s.blank = sum(1 for v in labelled.values() if v is None)
    if s.blank:
        return s
    for p in plans:
        flagged = {f["turn"] for f in results.get(p.id, "review")["flags"]}
        for (did, turn), count in labelled.items():
            if did != p.id:
                continue
            t = int(turn)
            s.invented_facts += count
            if count:
                s.invented_lines += 1
                (s.caught if t in flagged else s.missed).append((did, t))
            elif t in flagged:
                s.false_flags.append((did, t))
    return s


def verdict(s: Score) -> tuple[str, int]:
    name = "eval_faithfulness (§10.10)"
    if s.blank:
        return eval_common.verdict_line(
            name, None, f"{s.blank} of {s.lines} lines not labelled yet"), 2
    flags = len(s.caught) + len(s.false_flags)
    recall = f"{len(s.caught) / s.invented_lines:.2f}" if s.invented_lines else "n/a"
    precision = f"{len(s.caught) / flags:.2f}" if flags else "n/a"
    detail = (
        f"{s.dates} premieres, {s.lines} lines: {s.invented_facts} invented facts on "
        f"{s.invented_lines} lines, {s.mean:.2f} per date (target {PASS_MEAN:g} or fewer); "
        f"editor caught {len(s.caught)}, missed {len(s.missed)}, false flags "
        f"{len(s.false_flags)} (per-line recall {recall}, precision {precision})"
    )
    passed = s.mean <= PASS_MEAN
    return eval_common.verdict_line(name, passed, detail), 0 if passed else 1


# --- running ---


def sheet_path(key: str) -> Path:
    return eval_common.EVAL_DIR / f"faithfulness-{key}.csv"


async def amain(args) -> int:
    settings = Settings()
    key = eval_common.model_key(settings, ["agent", "editor"])
    results = eval_common.Results.for_eval("eval_faithfulness", key)
    cards = load_cards()
    plans = [plan(i, cards) for i in range(min(args.limit or DATES, DATES))]
    csv_path = sheet_path(key)
    print(f"Results: {results.path}\nSheet: {csv_path}")
    if args.score:
        unfinished = [p.id for p in plans if not results.has(p.id, "review")]
        if unfinished or not csv_path.exists():
            print(f"Run step 1 first: dates not finished {unfinished}, sheet there: "
                  f"{csv_path.exists()}")
            return 2
        try:
            s = score(plans, results, read_sheet(csv_path))
        except SheetMismatch as exc:
            print(f"Refusing to score: {exc}")
            return 3
        if not s.blank:
            for title, items in (("Missed", s.missed), ("False flags", s.false_flags)):
                print(f"{title}: {items or 'none'}")
        line, code = verdict(s)
    else:
        from pebblin_worker.handlers import load_turn_guards

        print("Loading the CPU guard models...")
        guards = await asyncio.to_thread(load_turn_guards)
        async with eval_common.gateway(settings) as llm:
            await generate(plans, results, llm, guards)
            if llm.retries:
                print(f"Model calls retried after load failures: {llm.retries}")
        print(write_sheet(plans, results, csv_path))
        line = eval_common.verdict_line(
            "eval_faithfulness (§10.10)", None,
            f"{len(plans)} premieres written to docs/eval/{csv_path.name}; waiting for a "
            "person's labels, then --score")
        code = 0
    if args.limit:
        line += f" (--limit {args.limit}: a smoke run, not the acceptance test)"
    print(line)
    if not args.no_report:
        print(f"Appended to {eval_common.append_result(line)}")
    return code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--score", action="store_true", help="step 3: score the labels")
    parser.add_argument("--limit", type=int, help=f"only the first N of {DATES} premieres")
    parser.add_argument("--no-report", action="store_true", help="do not append to docs/eval")
    return asyncio.run(amain(parser.parse_args(argv)))


if __name__ == "__main__":
    from pebblin_core.winloop import use_selector_loop

    use_selector_loop()
    sys.exit(main())
