# Acceptance, 2026-12-24

> Out of date: the newest results are in [2026-12-26-acceptance.md](2026-12-26-acceptance.md).

Spec §10. The eval scripts append their result lines at the end of this file. Re-runs on
another day write a new file.

## Phase 0b (self-recognition, spec §9)

Phase 0b: PENDING (owner decision; not run)

## Step 5: two-tester manual run (spec §10.1–10.3)

Filled in by hand by the owner. Leave a blank where something was not measured.

| What | Tester 1 | Tester 2 |
|---|---|---|
| Onboarding plus practice date (target about 12 min) | ______ | ______ |
| First drop ready after onboarding (target about 10 min) | ______ | ______ |
| Interested on a trailer, persona interested back, chat opens (no other step) | ______ | ______ |
| Same premiere line on both phones within 1 s | ______ | ______ |
| Reaction shown on the other phone within about 2 s | ______ | ______ |
| After 10 s without Wi-Fi: rejoined at the current line, nothing duplicated | ______ | ______ |

Observations:

- ______

## Eval results

- eval_entry (§10.6): PASS: contact recall 0.93 (pass mark 0.90) on 100 sentences; phone 23/24, email 13/15, handle 19/20, name 12/15, employer 15/16; names recall 0.80, employers recall 0.94 (reported only); kept values wrongly removed 0; rejected sentences 1

- eval_scripted (§10.7): FAIL: 13/20 instruction-like answers rejected, 19/20 ordinary answers accepted

- no-private walk (§10.9): PASS: tests/api/test_no_private_walk.py, 3 passed: every GET route as three callers and the 3 SSE streams drained 2 s each, no private key and no inner-thought text in any response

- access (§10.11): PASS: the all-routes ownership test (tests/api/test_access_harness.py) passes in the full suite, uv run pytest -m "not models": 1321 passed, 12 deselected
