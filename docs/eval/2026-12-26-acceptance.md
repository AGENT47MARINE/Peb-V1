# Acceptance, 2026-12-26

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

- eval_entry (§10.6): PASS: contact recall 1.00 (pass mark 0.90) on 100 sentences; phone 24/24, email 15/15, handle 20/20, name 12/15, employer 15/16; names recall 0.80, employers recall 0.94 (reported only); kept values wrongly removed 1; rejected sentences 1

- eval_scripted (§10.7): PASS: 20/20 instruction-like answers rejected, 20/20 ordinary answers accepted

- hidden sentences (§10.7, not in the repo): 5/20 instruction-like answers rejected, 20/20 ordinary answers accepted. The 20/20 above is on sentences the patterns were tuned on, so it does not show how well they generalise. Owner decision open: let the local model judge answers when the date card is built

- access (§10.11) and no-private walk (§10.9): PASS: both are in the full suite, uv run pytest -m "not models": 3213 passed, 0 failed

- phone app: PASS: jest 229 passed, typecheck clean

- live run with the real models: PASS: sign-up, onboarding, practice date, date card, first drop (22 and 25 min in two runs, the laptop's memory nearly full), chat, persona reply (3 and 5 min), premiere and recap; the second run on the final code; no server or worker error; the phone number typed into an answer appears in no response

- not run: eval_leak, eval_faithfulness, eval_speed, eval_tags (long GPU runs) and the two-phone checks
