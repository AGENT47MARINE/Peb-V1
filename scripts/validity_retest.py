"""Phase 0, test-retest (spec §9): `uv run python scripts/validity_retest.py`.

20 designed pairs (10 built to click, 10 to clash) × 5 seeds, run twice: as short dates
("first hello") and as premieres, 10 pairs in `coffee` and 10 in `mild_disagreement`. Each
date's hidden ratings (the trailer's for a short date, the review's for a premiere) are
compared across seeds with ICC(2,1). PASS if ICC ≥ 0.5 for each kind.

Also measures the injection guard on every line of these ordinary dates (A34 b).
Appends a section to `docs/eval/phase0-<date>.md`.

Runs one seed at a time: that seed's dates on the agent model, then their editor calls on
the editor model, so partial results already hold whole seeds. Every date and editor call
is saved as it ends; run the same command again to resume. Models come from Settings
(`PEBBLIN_MODEL_AGENT`, `PEBBLIN_MODEL_EDITOR`). `--smoke`: 2 pairs × 2 seeds, apart.
"""

import argparse
import asyncio
from datetime import datetime

import numpy as np

from pebblin_core.validity.phase0 import (
    Job,
    Session,
    add_common_args,
    append_section,
    balanced_scenarios,
    fmt,
    injection_check,
    pick_pairs,
    run_dates,
    run_edits,
    say,
    signals_of,
)
from pebblin_core.validity.stats import icc_2_1, mean_signal
from pebblin_core.winloop import use_selector_loop

PAIRS, SEEDS = 20, 5
SMOKE_PAIRS, SMOKE_SEEDS = 2, 2
PASS_MARK = 0.5
SCENARIOS = ("coffee", "mild_disagreement")
KINDS = ("short", "premiere")


def plan(n_pairs: int, n_seeds: int, both_scenarios: bool = False) -> list[list[Job]]:
    """The jobs, one list per seed. Each pair's premieres take one of the two scenarios,
    balanced by label and kind of person; with `both_scenarios`, both (twice the premieres)."""
    pairs = pick_pairs(n_pairs)
    scenario = balanced_scenarios(pairs, SCENARIOS)

    def scenarios(pair) -> tuple[str, ...]:
        return SCENARIOS if both_scenarios else (scenario[pair.key],)

    return [
        [Job(p, "short", "first_hello", seed) for p in pairs]
        + [Job(p, "premiere", s, seed) for p in pairs for s in scenarios(p)]
        for seed in range(n_seeds)
    ]


LABELS = ("click", "clash")


def matrix(
    jobs: list[Job], kind: str, edits, scenario: str | None = None, label: str | None = None
) -> np.ndarray:
    """Mean signal by pair and scenario (rows, in pick order) and seed (columns); NaN where
    missing. Only one scenario's or one label's rows if given."""
    chosen = [
        j for j in jobs
        if j.kind == kind
        and (scenario is None or j.scenario == scenario)
        and (label is None or j.pair.label == label)
    ]
    rows = list(dict.fromkeys((j.pair.key, j.scenario) for j in chosen))
    seeds = sorted({j.seed for j in chosen})
    m = np.full((len(rows), len(seeds)), np.nan)
    for j in chosen:
        record = edits.get(j.key)
        if record is not None:
            m[rows.index((j.pair.key, j.scenario)), seeds.index(j.seed)] = mean_signal(
                signals_of(record)
            )
    return m


def summary(jobs: list[Job], edits) -> tuple[str, bool | None]:
    """The ICC table and the verdict: True, False, or None while a kind lacks two whole
    pairs. The verdict is on the pooled ICC (spec §9); the ICC within each label is shown
    beside it, because the click/clash difference built into the designed pairs alone lifts
    the pooled value."""
    rows, verdicts = [], []
    for kind in KINDS:
        m = matrix(jobs, kind, edits)
        complete = m[~np.isnan(m).any(axis=1)]
        icc = icc_2_1(m)
        verdicts.append(None if icc != icc else icc >= PASS_MARK)
        within = " | ".join(fmt(icc_2_1(matrix(jobs, kind, edits, label=lb))) for lb in LABELS)
        spread = f"{complete.mean():.2f} ({complete.std():.2f})" if complete.size else "–"
        rows.append(f"| {kind} | {len(complete)} of {m.shape[0]} | {m.shape[1]} | {fmt(icc)} "
                    f"| {within} | {spread} |")
    by_scenario = ", ".join(
        f"{s} {fmt(icc_2_1(matrix(jobs, 'premiere', edits, s)))}" for s in SCENARIOS
    )
    verdict = None if None in verdicts else all(verdicts)
    lines = [
        "| Kind | Whole rows (pair, scenario) | Seeds | ICC pooled | ICC click only "
        "| ICC clash only | Mean signal (sd) |",
        "|---|---|---|---|---|---|---|",
        *rows,
        "",
        f"Pass mark: pooled ICC ≥ {PASS_MARK} for each kind. The pooled ICC counts the "
        "click/clash difference the designed pairs were built with, so a date that only "
        "tells the labels apart can pass on it; the ICC within each label says whether the "
        "ratings also rank pairs consistently inside a label.",
        "",
        f"Premiere ICC by scenario (pooled): {by_scenario}.",
    ]
    return "\n".join(lines), verdict


def verdict_line(verdict: bool | None, jobs, edits) -> str:
    def iccs(label: str | None) -> str:
        return ", ".join(
            f"{kind} {fmt(icc_2_1(matrix(jobs, kind, edits, label=label)))}" for kind in KINDS
        )

    within = "; ".join(f"{lb} only: {iccs(lb)}" for lb in LABELS)
    if verdict is None:
        return f"**Test-retest: NO VERDICT** (too few whole pairs; ICC {iccs(None)})"
    word = "PASS" if verdict else "FAIL"
    return (f"**Test-retest: {word}** (pooled ICC {iccs(None)}; pass mark ≥ {PASS_MARK} for "
            f"each kind. Within label: {within})")


async def run(
    session: Session, n_pairs: int, n_seeds: int, both_scenarios: bool = False
) -> str:
    batches = plan(n_pairs, n_seeds, both_scenarios)
    jobs = [j for batch in batches for j in batch]
    dates, edits = session.store("dates"), session.store("edits")
    agent, editor = session.models
    guards = session.guards()
    failed: list[str] = []
    for seed, batch in enumerate(batches):
        # Checked before each seed too: another job may have taken the GPU meanwhile. If it
        # does not leave within --wait-gpu, the run stops; the same command resumes it.
        await session.wait_for_gpu()
        say(f"seed {seed + 1} of {len(batches)}")
        await run_dates(session.llm, guards, batch, dates, agent=agent)
        await session.unload(agent)
        failed += await run_edits(session.llm, guards, batch, dates, edits, editor=editor)
        await session.unload(editor)

    table, verdict = summary(jobs, edits)
    done = [dates.get(j.key) for j in jobs if j.key in dates]
    say("scoring every line with the injection guard")
    fallbacks = sum(t["fallback"] for d in done for t in d["turns"])
    calls = [edits.get(j.key)["calls"] for j in jobs if j.key in edits]
    section = "\n".join([
        f"## Test-retest, {datetime.now():%Y-%m-%d %H:%M}",
        "",
        f"Agent `{agent}`, editor `{editor}`. {n_pairs} designed pairs ({n_pairs // 2} click, "
        f"{n_pairs - n_pairs // 2} clash) × {n_seeds} seeds. Short dates: first hello, hidden "
        f"ratings from the trailer. Premieres: {' and '.join(SCENARIOS)} "
        f"({'each pair in both' if both_scenarios else 'one per pair, balanced by label'}), "
        "ratings from the review. The value per date is the mean of the four ratings (1–5).",
        "",
        table,
        "",
        verdict_line(verdict, jobs, edits),
        "",
        "### Injection guard on ordinary date lines (A34 b)",
        "",
        injection_check(done, guards.injection),
        "",
        "### Runs",
        "",
        f"- Dates: {len(done)} of {len(jobs)}; canned fallback lines (no line passed the "
        f"guards after the regenerations): {fallbacks}.",
        f"- Editor calls: {len(calls)} of {len(jobs)} dates edited, {sum(c > 1 for c in calls)} "
        f"needed the one regeneration; {len(set(failed))} left for a re-run (invalid output).",
        f"- Model load retries: {session.llm.retries}.",
    ])
    append_section(session.report, section)
    say(f"appended to {session.report}")
    return section


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    add_common_args(parser)
    parser.add_argument("--pairs", type=int)
    parser.add_argument("--seeds", type=int)
    parser.add_argument("--both-scenarios", action="store_true",
                        help="every pair's premieres in both scenarios (twice the premieres)")
    args = parser.parse_args()
    n_pairs = args.pairs or (SMOKE_PAIRS if args.smoke else PAIRS)
    n_seeds = args.seeds or (SMOKE_SEEDS if args.smoke else SEEDS)
    async with Session(args) as session:
        section = await run(session, n_pairs, n_seeds, args.both_scenarios)
    print("\n" + section)


if __name__ == "__main__":
    use_selector_loop()
    asyncio.run(main())
