"""Phase 0, designed pairs (spec §9): `uv run python scripts/validity_designed.py`.

One premiere for each of the 60 designed pairs (30 built to click, 30 to clash), the four
scenarios balanced across labels. The editor's review rates each date; the AUC of the mean
rating, with click as the positive class, says how well the date tells the two apart.
PASS if AUC ≥ 0.8. The editor also rates each pair from its cards alone: when that
card-only AUC is 0.9 or more, the verdict says the result is card-explainable, not evidence
of date signal (the pairs were built so the cards differ). Appends a section to
`docs/eval/phase0-<date>.md`.

All the dates run on the agent model first, then the reviews and the card-only ratings on
the editor model (shared with `validity_ablation.py`, so none is rated twice).
Every date and review is saved as it ends; run the same command again to resume. Models
come from Settings (`PEBBLIN_MODEL_AGENT`, `PEBBLIN_MODEL_EDITOR`). `--smoke`: 2 pairs.
"""

import argparse
import asyncio
from datetime import datetime
from statistics import mean, pstdev

from pebblin_core.dates.editor_models import Signals
from pebblin_core.dates.scenarios import PREMIERE_SCENARIOS
from pebblin_core.validity.designed import designed_pairs
from pebblin_core.validity.phase0 import (
    DESIGNED_SEED,
    Job,
    Session,
    add_common_args,
    append_section,
    balanced_scenarios,
    fmt,
    pick_pairs,
    run_cards_only,
    run_dates,
    run_edits,
    say,
    signals_of,
)
from pebblin_core.validity.stats import auc, mean_signal
from pebblin_core.winloop import use_selector_loop

PASS_MARK = 0.8
CARD_EXPLAINABLE = 0.9
"""A card-only AUC from here on means the cards alone tell click from clash."""
RATINGS = ("reciprocity", "shared_ground", "humour_fit", "friction_handled")


def plan(n_pairs: int | None) -> list[Job]:
    pairs = designed_pairs() if n_pairs is None else pick_pairs(n_pairs)
    scenario = balanced_scenarios(pairs, PREMIERE_SCENARIOS)
    return [Job(p, "premiere", scenario[p.key], DESIGNED_SEED) for p in pairs]


def results(jobs: list[Job], edits) -> list[tuple[Job, dict]]:
    return [(j, edits.get(j.key)) for j in jobs if j.key in edits]


def _labels_and_scores(done: list[tuple[Job, dict]]) -> tuple[list[int], list[float]]:
    return [int(j.pair.label == "click") for j, _ in done], [
        mean_signal(signals_of(r)) for _, r in done
    ]


def card_auc(jobs: list[Job], cards) -> float:
    """The AUC of the card-only mean signal over the planned pairs rated so far."""
    rated = [(j, cards.get(f"cards|{j.pair.key}")) for j in jobs]
    rated = [(j, r) for j, r in rated if r is not None]
    return auc(
        [int(j.pair.label == "click") for j, _ in rated],
        [mean_signal(Signals.model_validate(r["signals"])) for _, r in rated],
    )


def summary(jobs: list[Job], edits) -> tuple[str, float]:
    done = results(jobs, edits)
    labels, scores = _labels_and_scores(done)
    value = auc(labels, scores)
    rows = []
    for label in ("click", "clash"):
        scores = [mean_signal(signals_of(r)) for j, r in done if j.pair.label == label]
        spread = f"{mean(scores):.2f} ({pstdev(scores):.2f})" if scores else "–"
        rows.append(f"| {label} | {len(scores)} | {spread} |")
    per_rating = ", ".join(
        f"{name} {fmt(auc(labels, [getattr(signals_of(r), name) for _, r in done]))}"
        for name in RATINGS
    )
    by_scenario = {s: [(j, r) for j, r in done if j.scenario == s] for s in PREMIERE_SCENARIOS}
    per_scenario = ", ".join(
        f"{s} {fmt(auc(*_labels_and_scores(here)))} (n={len(here)})"
        for s, here in by_scenario.items()
    )
    lines = [
        "| Label | Premieres | Mean signal (sd) |",
        "|---|---|---|",
        *rows,
        "",
        f"AUC of the mean signal: **{fmt(value)}** (pass mark ≥ {PASS_MARK}).",
        f"AUC of each rating: {per_rating}.",
        f"AUC by scenario: {per_scenario}.",
    ]
    return "\n".join(lines), value


def verdict_line(value: float, cards_only: float) -> str:
    """PASS or FAIL on the date AUC (spec §9), with the card-only AUC beside it."""
    if value != value:
        return "**Designed pairs: NO VERDICT** (needs premieres of both labels)"
    word = "PASS" if value >= PASS_MARK else "FAIL"
    line = (f"**Designed pairs: {word}** (date AUC {value:.2f}, card-only AUC "
            f"{fmt(cards_only)}; pass mark ≥ {PASS_MARK})")
    if cards_only == cards_only and cards_only >= CARD_EXPLAINABLE:
        line += " — card-explainable — not evidence of date signal"
    elif cards_only != cards_only:
        line += " — no card-only AUC yet, so date signal cannot be told from the cards"
    return line


async def run(session: Session, n_pairs: int | None) -> str:
    jobs = plan(n_pairs)
    dates, edits, cards = session.store("dates"), session.store("edits"), session.store("cards")
    agent, editor = session.models
    await session.wait_for_gpu()
    guards = session.guards()
    await run_dates(session.llm, guards, jobs, dates, agent=agent)
    await session.unload(agent)
    failed = await run_edits(session.llm, guards, jobs, dates, edits, editor=editor)
    await run_cards_only(session.llm, [j.pair for j in jobs], cards, editor=editor)
    await session.unload(editor)

    table, value = summary(jobs, edits)
    cards_only = card_auc(jobs, cards)
    section = "\n".join([
        f"## Designed pairs, {datetime.now():%Y-%m-%d %H:%M}",
        "",
        f"Agent `{agent}`, editor `{editor}`. One premiere per designed pair "
        f"({sum(j.pair.label == 'click' for j in jobs)} click, "
        f"{sum(j.pair.label == 'clash' for j in jobs)} clash), scenarios balanced across "
        "labels. Click pairs share interests, dealbreakers and quick-fire answers; clash pairs "
        "oppose quick-fire answers, trigger a pet peeve and want different things. Every "
        "person is in two clicks and two clashes.",
        "",
        table,
        "",
        verdict_line(value, cards_only),
        "",
        f"Reviews: {len(results(jobs, edits))} of {len(jobs)}; {len(set(failed))} left for a "
        f"re-run (invalid output). Model load retries: {session.llm.retries}.",
    ])
    append_section(session.report, section)
    say(f"appended to {session.report}")
    return section


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    add_common_args(parser)
    parser.add_argument("--pairs", type=int, help="the first N/2 click and clash pairs only")
    args = parser.parse_args()
    async with Session(args) as session:
        section = await run(session, args.pairs or (2 if args.smoke else None))
    print("\n" + section)


if __name__ == "__main__":
    from pebblin_core.config import Settings
    from pebblin_core.models import force_offline

    force_offline(Settings().data_dir)  # the CPU models load from disk, never the Hub
    use_selector_loop()
    asyncio.run(main())
