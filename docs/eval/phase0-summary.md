# Phase 0 summary for the product owner

> **Placeholder.** Written after the full runs (plan Task 9, Step 5). The numbers come from
> the newest `phase0-<date>.md` in this folder; each script appends its own section there.

## Results

| Test | Result | Pass mark | Verdict |
|---|---|---|---|
| Test-retest, short dates | ICC _to fill_ | ≥ 0.5 | _to fill_ |
| Test-retest, premieres | ICC _to fill_ | ≥ 0.5 | _to fill_ |
| Card-only ablation | Spearman _to fill_ | recorded; above 0.9 the date adds no ranking signal | _to fill_ |
| Designed pairs | AUC _to fill_ | ≥ 0.8 | _to fill_ |
| Specificity | _to fill_ of 20 | at least 14 of 20 | _to fill_ |
| Self-recognition (Phase 0b, during the POC) | _to fill_ | above 50% | _later_ |

Also measured (A34): the why_click fallback rate, the pair-claim check on the editor's
drafts, and the injection guard's false positives on ordinary date lines.

## What the results decide (spec §9)

- **"Why you might click"** is safe whatever the results: it only cites real overlaps.
- **Anything stronger** than that wording may be said only if test-retest **and** designed
  pairs both pass. _Decision: to fill._
- **If self-recognition fails,** intake and practice-date correction are fixed before more
  features (Phase 0b, run once at least 3 testers have finished onboarding).

## In plain words

_To fill after the runs: what the numbers mean for what the app may claim, in a few lines._
