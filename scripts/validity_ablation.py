"""Phase 0, card-only ablation (spec §9): `uv run python scripts/validity_ablation.py`.

Run it after `validity_retest.py` and `validity_designed.py`: it reads their saved runs.
The editor rates each pair from the two cards alone (`rate_cards_only`), and that ranking
is compared with the date-based one: Spearman between the mean signal of a pair's dates
(over seeds) and its card-only mean signal. Recorded, with no pass mark; above 0.9, the
date adds no ranking signal. Appends a section to `docs/eval/phase0-<date>.md`.

Card-only ratings are saved as they come; run the same command again to resume. The
editor model comes from Settings (`PEBBLIN_MODEL_EDITOR`). `--smoke` reads the smoke runs.
"""

import argparse
import asyncio
from datetime import datetime
from statistics import mean

from pebblin_core.dates.editor_models import Signals
from pebblin_core.validity.designed import designed_pairs
from pebblin_core.validity.phase0 import (
    DESIGNED_SEED,
    Session,
    add_common_args,
    append_section,
    fmt,
    run_cards_only,
    say,
    signals_of,
)
from pebblin_core.validity.stats import auc, mean_signal, spearman
from pebblin_core.winloop import use_selector_loop

NO_SIGNAL_ABOVE = 0.9
LABELS = ("click", "clash")
GROUPS = {
    "short dates, retest pairs (mean over seeds)": lambda d: d["kind"] == "short",
    "premieres, retest pairs (mean over seeds)":
        lambda d: d["kind"] == "premiere" and d["seed"] != DESIGNED_SEED,
    "premieres, designed pairs (one each)":
        lambda d: d["kind"] == "premiere" and d["seed"] == DESIGNED_SEED,
}


def date_means(dates, edits, keep) -> dict[str, float]:
    """Pair key -> the mean signal of its edited dates that `keep` picks, over seeds."""
    by_pair: dict[str, list[float]] = {}
    for record in dates.records():
        if keep(record) and record["key"] in edits:
            by_pair.setdefault(record["pair"], []).append(
                mean_signal(signals_of(edits.get(record["key"])))
            )
    return {pair: mean(values) for pair, values in by_pair.items()}


def card_means(cards) -> dict[str, float]:
    return {r["pair"]: mean_signal(Signals.model_validate(r["signals"])) for r in cards.records()}


def compare(dated: dict[str, float], rated: dict[str, float], keep=None) -> tuple[int, float]:
    """Pairs in both rankings (those `keep` picks, if given) and their Spearman."""
    both = [p for p in dated if p in rated and (keep is None or keep(p))]
    return len(both), spearman([dated[p] for p in both], [rated[p] for p in both])


def summary(dates, edits, cards) -> tuple[str, str]:
    """The table and the verdict line. The 0.9 mark is on the pooled Spearman (spec §9);
    the Spearman within each label is shown beside it, because two rankings that each put
    every click above every clash correlate strongly on that alone."""
    rated = card_means(cards)
    label = {p.key: p.label for p in designed_pairs()}
    rows, flagged, measured = [], [], []
    for name, keep in GROUPS.items():
        dated = date_means(dates, edits, keep)
        n, rho = compare(dated, rated)
        within = [compare(dated, rated, lambda p, lb=lb: label.get(p) == lb) for lb in LABELS]
        if rho == rho:
            measured.append(name)
            if rho > NO_SIGNAL_ABOVE:
                flagged.append(name)
        note = "date adds no ranking signal" if name in flagged else ""
        cells = " | ".join(f"{fmt(r)} (n={k})" for k, r in within)
        rows.append(f"| {name} | {n} | {fmt(rho)} | {cells} | {note} |")
    known = [p for p in rated if p in label]
    card_auc = auc([int(label[p] == "click") for p in known], [rated[p] for p in known])
    table = "\n".join([
        "| Date-based ranking | Pairs | Spearman with card-only | Click only | Clash only | |",
        "|---|---|---|---|---|---|",
        *rows,
        "",
        "The pooled Spearman counts the click/clash difference both rankings share by design; "
        "the Spearman within each label compares how the date and the cards rank pairs of "
        "the same label.",
        "",
        f"Card-only AUC, click against clash, over the {len(known)} pairs rated: "
        f"{fmt(card_auc)}. Compare it with the designed-pairs AUC of the dates: if the cards "
        "alone separate the two as well, the date adds little for ranking.",
    ])
    if not measured:
        verdict = "**Card-only ablation: NO VERDICT** (no edited dates to compare)"
    elif flagged:
        verdict = ("**Card-only ablation: recorded: date adds no ranking signal** "
                   f"(pooled Spearman > {NO_SIGNAL_ABOVE} for: {'; '.join(flagged)})")
    else:
        verdict = f"**Card-only ablation: recorded** (no pooled Spearman above {NO_SIGNAL_ABOVE})"
    return table, verdict


async def run(session: Session) -> str:
    dates, edits, cards = session.store("dates"), session.store("edits"), session.store("cards")
    _, editor = session.models
    dated = {d["pair"] for d in dates.records() if d["key"] in edits}
    wanted = [p for p in designed_pairs() if p.key in dated]
    if not wanted:
        raise SystemExit("No edited dates yet: run validity_retest.py and validity_designed.py.")
    await session.wait_for_gpu()
    await run_cards_only(session.llm, wanted, cards, editor=editor)
    await session.unload(editor)

    table, verdict = summary(dates, edits, cards)
    section = "\n".join([
        f"## Card-only ablation, {datetime.now():%Y-%m-%d %H:%M}",
        "",
        f"Editor `{editor}` rates each pair from its two cards alone (one call per pair), "
        "against the date-based mean signal of the same pairs. No pass mark.",
        "",
        table,
        "",
        verdict,
        "",
        f"Card-only ratings: {len(card_means(cards))} pairs. Model load retries: "
        f"{session.llm.retries}.",
    ])
    append_section(session.report, section)
    say(f"appended to {session.report}")
    return section


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    add_common_args(parser)
    args = parser.parse_args()
    async with Session(args) as session:
        section = await run(session)
    print("\n" + section)


if __name__ == "__main__":
    from pebblin_core.config import Settings
    from pebblin_core.models import force_offline

    force_offline(Settings().data_dir)  # the CPU models load from disk, never the Hub
    use_selector_loop()
    asyncio.run(main())
