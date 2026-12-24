"""Phase 0, specificity (spec §9): could this trailer belong to a different pair?

1. `uv run python scripts/validity_specificity.py` makes 20 trailers (the short dates of the
   retest's 20 pairs, seed 0, reused if `validity_retest.py` has run) and writes
   `docs/eval/specificity-sheet.md`: each trailer beside two pairs' cards, its own and a
   decoy's in random order, names replaced by A and B. It also creates
   `docs/eval/specificity-answers.csv` to fill in, and appends the A34 (a) checks of the
   trailers' why_click to the report.
2. A person reads the sheet and fills in the CSV: for each trailer, `belongs_to` (1 or 2)
   and `verdict` (`specific` or `generic`). Each row names its trailer's pair; `--score`
   refuses answers whose pairs are not this run's.
3. `uv run python scripts/validity_specificity.py --score` reads the answers back. A trailer
   counts as specific when it is marked specific and placed with its own pair. PASS if at
   least 14 of 20 are; fewer than 20 trailers give NO VERDICT. Appends a section to
   `docs/eval/phase0-<date>.md`.

Dates and trailers are saved as they end; run the same command again to resume. Models come
from Settings (`PEBBLIN_MODEL_AGENT`, `PEBBLIN_MODEL_EDITOR`). `--smoke`: 2 trailers, apart.
"""

import argparse
import asyncio
import csv
import json
import math
import random
import re
from datetime import datetime
from pathlib import Path

from pebblin_core.persona.card import DateCard
from pebblin_core.validity.designed import DesignedPair, designed_pairs
from pebblin_core.validity.phase0 import (
    EVAL_DIR,
    Job,
    Session,
    add_common_args,
    append_section,
    is_fallback,
    md,
    named,
    pct,
    pick_pairs,
    run_dates,
    run_edits,
    say,
    trailer_of,
    turns_of,
    why_click_checks,
)
from pebblin_core.winloop import use_selector_loop

N = 20
PASS_SHARE = 0.7
"""14 of 20."""
SEED = 0
VERDICTS = ("specific", "generic")


def plan(n: int) -> list[Job]:
    return [Job(p, "short", "first_hello", SEED) for p in pick_pairs(n)]


def decoy_for(pair: DesignedPair) -> DesignedPair:
    """Another designed pair of the same label and the same kinds of person, A and B, with
    neither person in common: the cards differ throughout, but not in the way the label or
    a kind would give away. Fixed per pair."""
    people = {pair.card_a.hash, pair.card_b.hash}
    pool = [
        p for p in designed_pairs()
        if p.label == pair.label
        and p.kinds == pair.kinds
        and not people & {p.card_a.hash, p.card_b.hash}
    ]
    return random.Random(f"decoy|{pair.key}").choice(pool)


def mask(text: str, card_a: DateCard, card_b: DateCard) -> str:
    """The first names, and each word in them, as A and B."""
    for card, letter in ((card_a, "A"), (card_b, "B")):
        words = {card.first_name, *re.findall(r"\w{2,}", card.first_name)}
        for word in sorted(words, key=len, reverse=True):
            text = re.sub(rf"(?<!\w){re.escape(word)}(?!\w)", letter, text, flags=re.IGNORECASE)
    return text


def _cards_table(pair: DesignedPair) -> str:
    a, b = pair.card_a, pair.card_b

    def cell(values: list[str]) -> str:
        return "<br>".join(md(v) for v in values) or "–"

    def prompts(card: DateCard) -> list[str]:
        return [f"{p.question}: {p.answer}" for p in card.prompts]

    rows = [
        ("Age", [a.age_band], [b.age_band]),
        ("Lives in", [a.region], [b.region]),
        ("Interests", [", ".join(a.interests)], [", ".join(b.interests)]),
        ("Prompts", prompts(a), prompts(b)),
        ("Quick-fire", [q.as_text() for q in a.quickfire], [q.as_text() for q in b.quickfire]),
        ("Pet peeves", a.pet_peeves, b.pet_peeves),
        ("Hot takes", a.hot_takes, b.hot_takes),
        ("Dealbreakers", [f"{k}: {v}" for k, v in a.dealbreakers.items()],
         [f"{k}: {v}" for k, v in b.dealbreakers.items()]),
        ("Open topics", [f"{k}: {v}" for k, v in a.topics.items()],
         [f"{k}: {v}" for k, v in b.topics.items()]),
        ("Style", [a.style_summary], [b.style_summary]),
    ]
    lines = ["| | A | B |", "|---|---|---|"]
    lines += [f"| {name} | {cell(left)} | {cell(right)} |" for name, left, right in rows]
    return "\n".join(lines)


def item(n: int, pair: DesignedPair, edit: dict, own_first: bool) -> str:
    trailer = trailer_of(edit).trailer
    a, b = pair.card_a, pair.card_b
    quotes = [
        f"- {q.speaker.upper()}: \u201c{mask(q.text, a, b)}\u201d" for q in trailer.best_lines
    ]
    decoy = decoy_for(pair)
    options = (pair, decoy) if own_first else (decoy, pair)
    lines = [
        f"## Trailer {n}",
        "",
        "**Best lines:**" if quotes else "**Best lines:** none",
        "",
        *quotes,
        "",
        f"**Why you might click:** {mask(trailer.why_click, a, b)}",
        "",
        f"**Worth knowing:** {mask(trailer.worth_knowing or '–', a, b)}",
        "",
        f"**Icebreaker:** {mask(trailer.icebreaker, a, b)}",
    ]
    for i, option in enumerate(options, 1):
        lines += ["", f"### Pair {i}", "", _cards_table(option)]
    return "\n".join(lines)


def sheet(entries: list[tuple[DesignedPair, dict, bool]]) -> str:
    head = [
        "# Specificity sheet (Phase 0)",
        "",
        "Each trailer below was written by the editor about one of the two pairs shown under "
        "it; the other pair is a decoy. Names are replaced by A and B. For each trailer, fill "
        "in its row of `specificity-answers.csv`:",
        "",
        "- `belongs_to`: `1` or `2`, the pair you think the trailer is about;",
        "- `verdict`: `specific` if the trailer could only be about that pair, `generic` if it "
        "could just as well be about the other.",
        "",
        "Decide from the trailer and the cards alone. Then run "
        "`uv run python scripts/validity_specificity.py --score`.",
    ]
    body = [item(n, pair, edit, own_first) for n, (pair, edit, own_first) in enumerate(entries, 1)]
    return "\n\n".join(["\n".join(head), *body]) + "\n"


def paths(session: Session) -> tuple[Path, Path, Path]:
    """The sheet, the answers CSV and the answer key (kept with the runs, not the sheet)."""
    where = session.out if session.args.smoke else EVAL_DIR
    key = session.out / "specificity-key.json"
    return where / "specificity-sheet.md", where / "specificity-answers.csv", key


async def write(session: Session, n: int) -> str:
    jobs = plan(n)
    dates, edits = session.store("dates"), session.store("edits")
    agent, editor = session.models
    await session.wait_for_gpu()
    guards = session.guards()
    await run_dates(session.llm, guards, jobs, dates, agent=agent)
    await session.unload(agent)
    await run_edits(session.llm, guards, jobs, dates, edits, editor=editor)
    await session.unload(editor)

    ready = [j for j in jobs if j.key in edits]
    entries = [(j.pair, edits.get(j.key), random.Random(f"order|{j.pair.key}").random() < 0.5)
               for j in ready]
    sheet_path, answers_path, key_path = paths(session)
    sheet_path.parent.mkdir(parents=True, exist_ok=True)
    sheet_path.write_text(sheet(entries), encoding="utf-8")
    key = [{"item": i, "pair": p.key, "decoy": decoy_for(p).key, "answer": 1 if own else 2}
           for i, (p, _, own) in enumerate(entries, 1)]
    key_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.write_text(json.dumps({"items": key}, indent=2), encoding="utf-8")
    blank_answers(answers_path, key)

    checked = [(j.pair, turns_of(dates.get(j.key)), edits.get(j.key)) for j in ready]
    every = [r for r in edits.records() if r["type"] == "trailer"]
    all_fallbacks = sum(_fell_back(r, dates) for r in every)
    section = "\n".join([
        f"## Specificity: sheet written, {datetime.now():%Y-%m-%d %H:%M}",
        "",
        f"Agent `{agent}`, editor `{editor}`. {len(ready)} of {len(jobs)} trailers, from the "
        f"short dates (seed {SEED}) of the retest's pairs, each beside its own pair's cards and "
        f"a decoy's. Sheet: `{sheet_path.name}`; answers go in `{answers_path.name}`.",
        "",
        "### why_click on these trailers (A34 a)",
        "",
        why_click_checks(checked),
        "",
        f"Over all {len(every)} trailers saved in this run folder: {all_fallbacks} fallbacks "
        f"({pct(all_fallbacks, len(every))}).",
        "",
        "**Specificity: PENDING** (a person fills in the answers, then `--score`)"
        if ready else "**Specificity: NO VERDICT** (no trailers)",
    ])
    append_section(session.report, section)
    say(f"sheet: {sheet_path}\nanswers: {answers_path}\nappended to {session.report}")
    return section


def blank_answers(answers_path: Path, key: list[dict]) -> None:
    """The CSV to fill in, a row per trailer with its pair. One already there is kept if it
    is for the same trailers (its answers too), else moved aside, never overwritten."""
    if answers_path.exists():
        if _pairs_in(answers_path) == {k["item"]: k["pair"] for k in key}:
            return
        aside = answers_path.with_name(f"specificity-answers.{datetime.now():%Y%m%d-%H%M%S}.csv")
        answers_path.rename(aside)
        say(f"the answers there were for other trailers: moved to {aside.name}")
    rows = "".join(f"{k['item']},{k['pair']},,\n" for k in key)
    answers_path.write_text("item,pair,belongs_to,verdict\n" + rows, encoding="utf-8")


def _rows(answers_path: Path) -> list[dict]:
    with answers_path.open(encoding="utf-8", newline="") as file:
        return [r for r in csv.DictReader(file) if (r.get("item") or "").strip()]


def _pairs_in(answers_path: Path) -> dict[int, str]:
    return {int(r["item"]): (r.get("pair") or "").strip() for r in _rows(answers_path)}


def _fell_back(edit: dict, dates) -> bool:
    """Whether a saved trailer published the editor's fallback why_click."""
    pair = {p.key: p for p in designed_pairs()}[dates.get(edit["key"])["pair"]]
    a, b = pair.card_a, pair.card_b
    drafts = [named(d["why_click"], a, b) for d in edit["drafts"]]
    return is_fallback(trailer_of(edit).trailer.why_click, a, b, drafts)


def score(answers_path: Path, key_path: Path, required: int = N) -> tuple[str, str]:
    """The table and the verdict line from the filled-in answers. Refuses answers whose
    rows name other pairs than this run's trailers. A verdict needs all `required`
    trailers: fewer give NO VERDICT, never a pass mark scaled down."""
    if not key_path.exists():
        raise SystemExit("No answer key: run validity_specificity.py without --score first.")
    key = {k["item"]: k for k in json.loads(key_path.read_text(encoding="utf-8"))["items"]}
    given = {int(r["item"]): r for r in _rows(answers_path)}
    wrong = [
        f"trailer {n}: {(r.get('pair') or '').strip() or 'no pair'} in the answers, "
        f"{key[n]['pair'] if n in key else 'none'} in this run"
        for n, r in sorted(given.items())
        if n not in key or (r.get("pair") or "").strip() != key[n]["pair"]
    ]
    if wrong:
        raise SystemExit("These answers are for other trailers than this run's: "
                         + "; ".join(wrong))
    rows, specific, right, blank = [], 0, 0, 0
    for n, k in sorted(key.items()):
        r = given.get(n, {})
        picked = (r.get("belongs_to") or "").strip()
        verdict = (r.get("verdict") or "").strip().lower()
        if verdict not in VERDICTS or picked not in ("1", "2"):
            blank += 1
            rows.append(f"| {n} | {k['pair']} | – | – | not marked |")
            continue
        correct = int(picked) == k["answer"]
        right += correct
        counts = verdict == "specific" and correct
        specific += counts
        rows.append(f"| {n} | {k['pair']} | {'yes' if correct else 'no'} | {verdict} | "
                    f"{'specific' if counts else 'not specific'} |")
    total = len(key)
    needed = math.ceil(PASS_SHARE * required)
    table = "\n".join([
        "| Trailer | Pair | Placed with its own pair | Marked | Counts as |",
        "|---|---|---|---|---|",
        *rows,
        "",
        f"{specific} of {total} specific; {right} of {total - blank} placed with their own pair.",
    ])
    if total < required:
        verdict_line = (f"**Specificity: NO VERDICT** (only {total} of the {required} "
                        "trailers a verdict needs)")
    elif blank:
        verdict_line = f"**Specificity: NO VERDICT** ({blank} of {total} trailers not marked yet)"
    else:
        word = "PASS" if specific >= needed else "FAIL"
        verdict_line = (f"**Specificity: {word}** ({specific} of {total} specific; "
                        f"pass mark {needed} of {total})")
    return table, verdict_line


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    add_common_args(parser)
    parser.add_argument("--score", action="store_true", help="read the filled-in answers back")
    parser.add_argument("--trailers", type=int)
    args = parser.parse_args()
    async with Session(args) as session:
        if args.score:
            _, answers_path, key_path = paths(session)
            table, verdict_line = score(answers_path, key_path)
            section = "\n".join([
                f"## Specificity, {datetime.now():%Y-%m-%d %H:%M}", "", table, "", verdict_line,
            ])
            append_section(session.report, section)
            say(f"appended to {session.report}")
        else:
            section = await write(session, args.trailers or (2 if args.smoke else N))
    print("\n" + section)


if __name__ == "__main__":
    use_selector_loop()
    asyncio.run(main())
