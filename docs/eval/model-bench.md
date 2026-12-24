# Model benchmark

Run 2026-12-24 04:12 to 2026-12-24 06:03 with `scripts/bench_models.py`. RTX 5050 laptop GPU (8 GB), Ollama 0.40.25. All calls go through `OllamaGateway` with the product's per-role options (agent num_ctx 8192, editor 16384, `think: false`).

## Chosen defaults

| Setting | Value | Bar |
|---|---|---|
| PEBBLIN_MODEL_AGENT | qwen3.5:4b-q4_K_M | meets ≤ 6 s |
| PEBBLIN_MODEL_EDITOR | phi4:14b | meets ≤ 60 s |
| PEBBLIN_MODEL_VLM | qwen3-vl:4b | only candidate |
| PEBBLIN_P50_TURN_SECONDS | 5.6 | measured, with guards |

## Why these, and what to watch

- **Agent:** qwen3:8b (8.2 s) and qwen3.5:9b (12.0 s) miss the turn-20 p95 bar, so the smaller qwen3.5:4b-q4_K_M is the default, as the plan allows. It is below the plan's "~8–9B" for agents: its writing still has to pass the Phase 0 validity gate. The margin is small (5.8 s against 6 s).
- **Editor:** phi4:14b meets the bar on the premiere review, but a trailer takes 89 s (p50): it does not fit in 8 GB, and only 49% of it runs on the GPU. mistral-nemo:12b writes trailers faster but failed Task 8's claim check. Task 22's estimate (`dates × 7 turns × p50_turn_seconds`) leaves out trailer time and model swaps.
- **phi4:14b load failures:** twice while this run was going (once for this script, once for another client) llama-server died loading it (`CUDA error: shared object initialization failed`, HTTP 500), and it loaded on a later try. The worker's jobs need to retry this.
- **Injection guard:** it flagged ordinary date lines (see the rejected attempts above; each withholds the other side's line). Its threshold or model needs a look.

## Measured turn time (what Task 22 estimates from)

`p50_turn_seconds` = **5.6** with the real CPU guards (DeBERTa injection, Granite HAP toxicity, regex + Presidio + GLiNER PII). Without the guard time it is 5.5 s. A turn here is one whole `next_turn`, including regenerations and gateway retries.

| Agent model | turns | p50 with guards | p95 with guards | p50 without | p95 without | guard p50 | p50 premiere | p50 short | retried turns | fallbacks | schema-valid |
|---|---|---|---|---|---|---|---|---|---|---|---|
| qwen3:8b | 44 | 5.5 | 40.8 | 5.3 | 40.5 | 0.17 | 5.4 | 5.5 | 10 | 1 | 64% (46/72) |
| qwen3.5:9b | 44 | 10.0 | 12.0 | 9.8 | 11.8 | 0.28 | 10.5 | 9.1 | 1 | 0 | 100% (45/45) |
| qwen3.5:4b-q4_K_M | 44 | 5.6 | 6.4 | 5.5 | 6.2 | 0.18 | 5.9 | 5.6 | 0 | 0 | 100% (44/44) |

Rejected attempts by reason: qwen3:8b: invalid_output 5, repetition 3; qwen3.5:9b: injection 12, output:address 1; qwen3.5:4b-q4_K_M: injection 3.

## Agent: one call, turn 1 and turn 20

25 calls each, on prompts built by `build_messages` from two full date cards and a real 19-turn history (the same one for every model). Each prompt has a new first line so Ollama cannot reuse its KV cache: these are cold-prompt times. The bar applies to turn-20 p95.

| Model | cold load | cold first call | turn 1 p50 | turn 1 p95 | turn 20 p50 | turn 20 p95 | prompt tokens (t20) | schema-valid | parseable JSON | on GPU | VRAM MiB |
|---|---|---|---|---|---|---|---|---|---|---|---|
| qwen3:8b | 7.5 | 13.5 | 6.8 | 7.3 | 7.5 | 8.2 | 1615 | 100% (50/50) | 100% (50/50) | 100% | 6397 |
| qwen3.5:9b | 7.3 | 16.5 | 9.0 | 10.6 | 10.4 | 12.0 | 1640 | 98% (50/51) | 100% (51/51) | 87% | 6716 |
| qwen3.5:4b-q4_K_M | 4.8 | 9.9 | 5.0 | 5.7 | 5.2 | 5.8 | 1640 | 100% (50/50) | 100% (50/50) | 100% | 4432 |

## Editor: trailer and premiere review over 20 turns (**stand-in prompts**)

Task 8's editor is not merged, so these use a stand-in prompt with the output shapes of Task 8 (`TrailerResult`, `PremiereReview`). 5 uncached calls each. The bar applies to the slowest review. Re-run once the real prompts are merged; the real editor may also call the model more than once per trailer (retries).

| Model | cold load | cold first call | trailer p50 | trailer max | review p50 | review max | schema-valid | parseable JSON | verbatim quotes | on GPU | VRAM MiB |
|---|---|---|---|---|---|---|---|---|---|---|---|
| mistral-nemo:12b | 10.6 | 70.4 | 51.0 | 55.4 | 38.5 | 41.3 | 100% (10/10) | 100% (10/10) | 93% (14/15) | 62% | 6429 |
| phi4:14b | 13.4 | 115.0 | 88.5 | 100.1 | 33.3 | 33.8 | 100% (10/10) | 100% (10/10) | 100% (15/15) | 49% | 6417 |

The slowest cold first call (load plus one trailer) was phi4:14b's 115 s, 65 s under the gateway's 180 s timeout per attempt (`TIMEOUT_SECONDS`).

### Claim check (from Task 8's model tests)

The editor choice puts claim quality before speed and JSON validity: a trailer must not tell two people they share something they don't. Task 8 ran its real editor on both candidates:

| Model | Task 8 claim check |
|---|---|
| mistral-nemo:12b | failed 4 of 4: invented shared traits ("similar sense of humour"), so trailers fell back to a generic line |
| phi4:14b | passed 2 of 2 on the first try, with specific text |

## Swaps (one-word reply, so nearly all load time)

| Agent | Editor | agent → editor | editor → agent |
|---|---|---|---|
| qwen3.5:4b-q4_K_M | mistral-nemo:12b | 15.1 | 10.5 |
| qwen3.5:4b-q4_K_M | phi4:14b | 17.3 | 10.8 |

## VLM

| Model | cold load | cold first call | warm p50 | warm max | on GPU | VRAM MiB |
|---|---|---|---|---|---|---|
| qwen3-vl:4b | 6.9 | 31.1 | 11.6 | 13.7 | 100% | 4773 |

## Models measured

| Tag | ID | Quant | GB |
|---|---|---|---|
| qwen3:8b | 500a1f067a9f | Q4_K_M | 5.2 |
| qwen3.5:9b | 56671c2ab938 | Q4_K_M | 6.6 |
| qwen3.5:4b-q4_K_M | 2a654d98e6fb | Q4_K_M | 3.4 |
| mistral-nemo:12b | e7e06d107c6c | Q4_0 | 7.1 |
| phi4:14b | ac896e5b8b34 | Q4_K_M | 9.1 |
| qwen3-vl:4b | a1b29c246319 | Q4_K_M | 3.3 |

All times are seconds. VRAM is `nvidia-smi --query-gpu=memory.used` with the model loaded; with no model loaded it was 347–394 MiB (desktop apps). "Cold load" is Ollama's `load_duration`; the model file may already have been in the Windows file cache, so a first load after a reboot can be slower.

## Contention and load failures

Other worktrees' model tests share this Ollama. Each section started only once no model was loaded, or after the 45-minute cap on waiting.

- 04:13:04 before product:qwen3:8b: waiting for mistral-nemo:12b
- 04:58:29 before product:qwen3:8b: still resident after 45 min, going ahead
- 04:58:29 before product:qwen3:8b: waited 2726 s
- 05:46:37 editor:phi4:14b: llama-server crashed loading the model (CUDA error), Ollama returned 500 and the run stopped; resumed from the saved sections

Sections with another model loaded at their end: none. Model reloads inside timed calls: 1.
