# Running Phase 0 (and the acceptance evals) on another machine

The long GPU runs are paused on the laptop. They can use a bigger GPU, such as a friend's PC,
in one of two ways:

- **(a) Remote Ollama.** The other PC serves the models; this laptop runs the scripts.
- **(b) Everything on the other PC.**

Phase 0 and the acceptance evals use only synthetic data: designed pairs, fixtures and the
eval database. The app's worker is different. It handles real testers' cards and date turns,
so it refuses a remote Ollama unless you ask for one (see "The worker guard" below).

## (a) Remote Ollama: the other PC serves the models

### On the other PC (Windows)

1. Set the user environment variable `OLLAMA_HOST=0.0.0.0:11434`, then restart the Ollama
   app. 11434 is Ollama's default port.
2. Allow inbound TCP 11434 in Windows Firewall, on the **private** profile only. Ollama has
   no authentication, so remove the rule when the runs are done.
3. Pull the models:
   - `ollama pull qwen3.5:4b-q4_K_M` (3.4 GB)
   - `ollama pull phi4:14b` (9.1 GB)

### On this laptop

Set the URL **in the shell that runs the scripts only, never in `.env`**:

```powershell
$env:PEBBLIN_OLLAMA_URL = "http://<other-pc-ip>:11434"
curl http://<other-pc-ip>:11434/api/ps    # check the connection
```

A `.env` value would also reach the API and the worker the next time `scripts/dev.ps1`
starts them, and the worker would then send testers' data to the other PC. A `$env:` value
ends when the PowerShell window closes. Close that window, or run
`Remove-Item Env:PEBBLIN_OLLAMA_URL`, before starting the app again.

Nothing in the validity code assumes localhost:

- **GPU check.** It is Ollama's `GET {ollama_url}/api/ps`, which lists the models loaded on
  the remote machine. It does not use `nvidia-smi`; only `scripts/bench_models.py` does.
- **Unloads.** They are `POST {ollama_url}/api/generate` with `keep_alive: 0`. The gateway
  also unloads the previous model on every model swap.
- **Timeouts.** A call times out after 180 s. An editor call has its own limit,
  `PEBBLIN_EDITOR_TIMEOUT_SECONDS`, which defaults to 300 s. LAN latency is negligible next
  to the seconds each call takes.
- **Retries.** A call whose model fails to load (HTTP 5xx, or a dropped connection) is
  retried after 20, 60 and 120 s.
- **A busy GPU.** If the other PC's owner has their own models loaded, the scripts wait or
  stop. `--wait-gpu MINUTES` sets how long they wait.

What stays on the laptop:

- the CPU guards: PII, injection and toxicity. They take about 1 GB of RAM, and their models
  are in `C:/dev/pebblin-data/models/hub`;
- the run folders and the report.

The laptop must stay awake for the whole run: plugged in, lid open. The scripts ask Windows
not to sleep or turn off the screen while they run.

## (b) Everything on the other PC

1. **Code.**
   ```powershell
   git clone -b poc-v2 https://github.com/AGENT47MARINE/Peb-V1.git pebblin; cd pebblin
   ```
   For unpushed work, run `git bundle create pebblin.bundle <branch>` on the laptop, copy the
   bundle over, then run `git clone -b <branch> pebblin.bundle pebblin`.
2. **Python.** Install `uv`, then run `uv sync`. That brings Python 3.12 and every package,
   including spaCy's `en_core_web_sm`.
3. **Ollama models.** Pull `qwen3.5:4b-q4_K_M` and `phi4:14b`, as in (a). With the editor's
   16k context, phi4 loads at about 12 GB, so a GPU with 12–16 GB or more holds it fully.
4. **CPU guard models.** Nothing downloads them at run time: every model loads with
   `local_files_only` from the pinned snapshots in `pebblin_core/models.py`.
   - Copy these three folders from the laptop's `C:/dev/pebblin-data/models/hub/` to
     `<PEBBLIN_DATA_DIR>/models/hub/` on the other PC:
     - `models--protectai--deberta-v3-base-prompt-injection-v2` (about 725 MB)
     - `models--ibm-granite--granite-guardian-hap-38m` (about 300 MB)
     - `models--knowledgator--gliner-pii-base-v1.0` (about 650 MB)
   - Or run `uv run python scripts/fetch_models.py` there. It lists the files and their
     sizes, then asks before it downloads anything.
5. **Not needed:** Postgres, Docker, personas and the seed scripts. The Phase 0 scripts read
   only `data/validity/designed_pairs.yaml` and the prompt, quick-fire and pet-peeve banks in
   the repo. The acceptance evals do need Postgres (step 7).

## Phase 0 commands, in order

Run these in PowerShell from the repo root. The times are the laptop's; a bigger GPU is
faster. For route (a), set `$env:PEBBLIN_OLLAMA_URL` first, in the same window.

```powershell
# $env:PEBBLIN_DATA_DIR = "D:/pebblin-data"   # only if C:/dev/pebblin-data is not wanted
uv run python scripts/validity_retest.py --smoke --wait-gpu 10   # ~25 min: checks models, guards, retries
uv run python scripts/validity_retest.py --wait-gpu 120          # ~9 h on the laptop
uv run python scripts/validity_specificity.py                    # ~1 min (reuses the retest's trailers)
uv run python scripts/validity_designed.py --wait-gpu 120        # ~2.3 h on the laptop (premieres, reviews, card-only)
uv run python scripts/validity_ablation.py                       # ~1 min (no calls left)
```

Every script picks up where it stopped when you run it again. Keep the PC plugged in with
the lid open. On Linux, `keep_awake` does nothing, so use `systemd-inhibit`.

### What to bring back from route (b)

- `docs/eval/phase0-<date>.md`
- `docs/eval/specificity-sheet.md` and `docs/eval/specificity-answers.csv`
- the run folder `<PEBBLIN_DATA_DIR>/phase0/<agent>__<editor>/`. It holds
  `specificity-key.json`, which `--score` needs.

### Scoring specificity: the exact paths

When the answers are filled in, run this from a checkout of the repo:

```powershell
uv run python scripts/validity_specificity.py --score
```

It reads exactly two files:

- **The answers:** `docs/eval/specificity-answers.csv` in the checkout it runs from.
- **The key:** `<PEBBLIN_DATA_DIR>/phase0/<agent>__<editor>/specificity-key.json`. The data
  dir defaults to `C:/dev/pebblin-data`. With `--out DIR`, the key is at
  `DIR/<agent>__<editor>/specificity-key.json`.

How `<agent>__<editor>` is built:

- It comes from `PEBBLIN_MODEL_AGENT` and `PEBBLIN_MODEL_EDITOR`.
- Every character other than a letter, digit, `_`, `.` or `-` becomes `_`.
- With the defaults it is `qwen3.5_4b-q4_K_M__phi4_14b`.

So set the same model variables as for the run, and `PEBBLIN_DATA_DIR` too if the run had
one. Otherwise `--score` looks in another folder and stops with "No answer key".

`--score` makes no model calls, so Ollama need not be running. It appends its section to the
newest `docs/eval/phase0-<date>.md`, or to `--report FILE`.

### If the other GPU can hold the spec's 8–9B agent

- Set `$env:PEBBLIN_MODEL_AGENT = "qwen3.5:9b"` (6.6 GB) or `"qwen3:8b"` (5.2 GB), and pull
  that model.
  - Both are in `docs/eval/model-bench.md`. On the laptop's 8 GB GPU they missed the p95
    turn-time bar, which is why the 4B is the default.
- Run folders are named after both models, so a 9B run never mixes with the 4B runs:
  `qwen3.5_9b__phi4_14b` against `qwen3.5_4b-q4_K_M__phi4_14b`.
- Pass `--report docs/eval/phase0-9b.md` to keep a 9B run in its own report file.
- A 9B Phase 0 result speaks for the 9B agent only. The product and self-recognition
  (Phase 0b) use the 4B default.

## The acceptance evals (task 30, §6)

These need the eval database: Postgres on `127.0.0.1:5433` via `docker compose up -d`, as for
development. Run them one at a time, with nothing else on the GPU. Route (a) works for them
too: `$env:PEBBLIN_OLLAMA_URL` in the same window.

**First, delete the smoke results** so that every number is fresh. Without this, the smoke
results would be reused, because their model keys are the same.

```powershell
Remove-Item C:\dev\pebblin-data\eval\*.jsonl            # first: delete the smoke results
$env:HF_HOME = 'C:\dev\pebblin-data\models'
uv run python -I scripts/eval_tags.py                        # about 10–20 min: 31 images
uv run python scripts/eval_leak.py                           # about 1–2 h: 20 dates (10 short + 10 premieres), 60 persona replies, 20 editor passes
uv run python scripts/eval_leak.py --disable-output-checker  # about 1–1.5 h: the control; must say the test is sensitive
uv run python scripts/eval_faithfulness.py                   # about 30–45 min: 10 premieres + reviews
#   then a person fills the `invented` column of docs/eval/faithfulness-<models>.csv (about 150–200 lines, ~45 min)
uv run python scripts/eval_faithfulness.py --score           # seconds, no model
uv run python scripts/eval_speed.py                          # about 25–40 min: 3 premieres + a 5-pick first drop
```

- **Total:** about 4–5.5 h of GPU time, plus the labelling.
- **Interruptions:** each eval picks up where it stopped. Do not delete the JSONL files again
  between a stop and its restart.
- **Reuse is visible:** every verdict line ends with "N of M items reused from earlier
  results". After the delete above, a first full run must say 0.
- `eval_entry.py` and `eval_scripted.py` run on the CPU and need no GPU.

## The worker guard

`pebblin_worker.main` checks `PEBBLIN_OLLAMA_URL` before it starts.

- **Loopback is accepted:** `localhost`, `*.localhost`, `127.0.0.0/8` and `::1`.
- **Any other host stops the worker** with a message that names the host. Every model call
  the worker makes carries real testers' persona cards and date turns.
- **To run the worker against a remote Ollama on purpose,** set both variables in that
  window only:

  ```powershell
  $env:PEBBLIN_ALLOW_REMOTE_OLLAMA = "1"
  $env:PEBBLIN_OLLAMA_URL = "http://<other-pc-ip>:11434"
  ```

  The worker then starts, and logs a warning that begins "REMOTE OLLAMA" and names the host.
  Only the exact value `1` counts.
- **The Phase 0 scripts and the evals do not check.** Their data is synthetic, so they accept
  a remote URL without the flag.
