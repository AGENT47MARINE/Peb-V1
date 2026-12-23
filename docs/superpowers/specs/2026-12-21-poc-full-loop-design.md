# PEBBLIN proof of concept: full app loop, design

> Date: 2026-12-21. Status: **draft for approval**.
> Background: [ideation.md](../../../ideation.md) (the product), [research.md](../../../research.md) (approach and evidence), [tooling-research.md](../../../tooling-research.md) (which tools to reuse).
> Items marked **(my call)** were not discussed with the product owner. They are the designer's defaults and can be changed.
>
> **⛔ Superseded (2026-12-21)** by `2026-12-21-poc-v2-trailers-design.md`, after the product owner chose the "Trailers first, then together" loop. Kept for history only.
>
> **Earlier note:** A stress test found defects in this design and proposed a different core loop. See `enhancements.md`: §5 lists the defects and fixes, §3 the proposed loop, §6 the missing validity tests. This document stays as approved until the product owner decides; it will then be revised in one pass.

---

## 1. Intent: what we're building and why

PEBBLIN is a dating app where **your AI agent goes on a simulated first date for you**, and chat opens only when both people accept the result.

This proof of concept (POC) puts the **whole loop on a real phone**, running entirely on one laptop:

> build a profile from interest photos and text → get 4–5 picks nearby → swipe → match → watch (or later read) the AI date between both agents → read the report → both accept → chat opens.

**Why:** so the product owner, and anyone they demo to, can *feel* whether the AI date is worth it end to end before investing in cloud hosting, real users and the hard legal work. It is also the first real test of the riskiest technical assumptions: small local models playing personas convincingly, dates fast enough to watch live, and agents that don't leak private details.

## 2. Goals, non-goals, anti-goals

### Goals
1. A tester can go from a new account to an open chat in **about 10 minutes**, without help.
2. The **AI date feels like the product's centrepiece**: watchable live with a typing animation and heart meter, and the report reads as insightful rather than generic.
3. The pool always has people: **about 300 synthetic personas** plus **2–5 real testers** (the product owner and friends).
4. **Real-to-real works too:** two testers can match, date through their agents, accept, and chat with each other.
5. **Privacy architecture from day one:** agents only see an approved *date card*; every turn passes a personal-detail and prompt-injection check; photo tagging can only output approved, non-sensitive tags.
6. **All model calls go through one gateway**, so the local models can later be swapped for hosted or bigger ones by changing configuration.

### Non-goals (deliberately left out of the POC)
- Agent calibration chat (ideation §6), rematches (§12), Date Night drops (§8), prediction check (§13).
- ID or selfie verification, a real 18+ check, payments, push notifications, cloud hosting.
- Learned ranking, fair-exposure allocation, the off-policy evaluation logging.
- Voice onboarding interview; languages other than English.
- Report and block flows beyond a simple **unmatch** (my call).
- Production security (Tink envelope encryption, consent ledger, deletion orchestrator). The design must not *prevent* them later.

### Anti-goals (would make the POC a failure even if it "works")
- **The agent reveals something the user marked never-share** (full name, workplace, phone, exact location) in any date or chat.
- **Photo tagging outputs a sensitive inference** (religion, ethnicity, health, sexuality, politics, age, income).
- **Dates feel identical:** agents agree with everything, repeat themselves, or all reports sound the same.
- **A synthetic persona is presented as a real person.** They must always be clearly labelled.
- **Testers' real data leaves the laptop**, or ends up in a third-party service.

## 3. Constraints

| Constraint | Effect on the design |
|---|---|
| One Windows laptop: RTX 5050 with **8 GB VRAM**, 24 GB RAM | Only one large model fits on the GPU at a time. Ollama swaps models, and a swap takes seconds. All GPU jobs run **one at a time**, with live dates first |
| Docker Desktop (WSL2) for Postgres; **Ollama native on Windows** for GPU access | Containers reach Ollama at `host.docker.internal:11434`. The API and worker can run natively (simplest) or in Docker (builder's choice) |
| Phones reach the laptop **over the same Wi-Fi** | API bound to the LAN address, plus a Windows Firewall rule. Remote testers through a tunnel are out of scope: a tunnel would expose the local API to the internet |
| Expo Go on real phones (Android and iPhone) | Stick to Expo Go-compatible libraries: no custom native modules in the POC |
| Real testers are friends on a laptop, not the public | Testers are told what's stored and may use made-up details. Data never leaves the laptop. A wipe script deletes everything |
| Open models only (decided) | Anti-sycophancy prompt design matters more, because small models agree more readily |

## 4. Approaches considered

| Approach | Trade-off | Outcome |
|---|---|---|
| **A. Synthetic pool + real testers** | There is always someone to match with, and the AI date can be tested many times. The cost is building synthetic personas that like back, accept and chat believably | **Chosen** by the product owner |
| B. Real testers only | Simpler and more honest, but 3–5 people give the recommender almost nothing to pick from, and every test needs friends coordinated | Rejected |
| C. Only the AI date engine (no app) | Fastest way to test date quality, but doesn't show the product experience | Rejected: the product owner chose the full loop |

## 5. Decided by the product owner

- **Stack:** React Native + Expo (TypeScript) mobile app; Python + FastAPI backend; Postgres + pgvector + PostGIS in Docker Desktop; self-hosted open models through Ollama; everything on the laptop.
- **Scope:** the full loop as in §1, including **mutual like before the AI date**. This also settles, for the POC, ideation §17's consent question: no date runs between two people unless both swiped right.
- **Pool:** synthetic personas plus real testers.

---

## 6. The loop, step by step

### 6.1 Sign-in (my call)
- Username plus a 4–6 digit PIN, returning a token. No email, phone or OAuth: this is a local POC.
- A developer menu (visible in development builds only) offers "reset my day", "force a date now" and "wipe my data".

### 6.2 Onboarding
In this order, each a short screen:
1. **Basics:** first name (display only), age (self-declared 18+, a POC exception), gender, who they're interested in, age range they want, max distance.
2. **Location:** phone GPS with permission, or pick a point on a map. **Snapped on the server** to an H3 cell (resolution 7–8) before storing. Distances are shown in bands (<2, 2–5, 5–10, 10+ km).
3. **Profile photos:** 1–3. Shown to other users; never analysed by AI.
4. **Interest photos:** 3–6 photos of things they love (places, hobbies, food), with the hint "things, not selfies". They go through the photo pipeline (§7.2). Results appear as **tag chips**, each accepted or rejected, plus the option to add tags from the taxonomy.
5. **Prompts:** at least 3 of about 8 (e.g. "A perfect Sunday", "I'll argue about…", "Looking for…").
6. **Dealbreakers:** kids (want / don't want / open), smoking, relationship intent (long-term / casual / figuring it out).
7. **What your agent may share:** topics switched on or off (work, family, past relationships, religion). **Switching a topic on shows an optional one-line answer** (e.g. work: "I'm in design"; family: "Close to my younger sister"). Only that line reaches the date card. A topic that's on with no answer lets the agent talk about it only in general terms. Off means the agent politely declines the topic (my call). Never-share items are fixed and always on: full name, workplace name, phone, socials, exact location. They are **never asked for**; see §7.3 for how they're kept out.
8. **Consents, each a separate toggle:** photo analysis, AI dates, and *watching dates live with your match*. "Live" means only the two matched people watch, not third parties. If either person has live off, their dates always run in the background (my call). Photo analysis can be off; then no interest-photo tags, text only. AI dates must be on to be matched, since there's no other route to chat. That is explained on the screen.
9. **Your date card:** a read-only preview of exactly what the agent knows and may share (§7.3). Confirm to finish.

**Thin-persona check:** matching stays off until the profile has at least 3 approved tags *or* written prompts, at least 3 prompts, and the dealbreakers answered. The thresholds are the builder's, tuned on the synthetic pool.

### 6.3 Home: daily picks
- **4–5 swipe cards** from the recommender (§7.4). Each card shows profile photo, first name, age, distance band, 2–3 prompts and the interest chips. **Synthetic personas carry a visible "AI persona" badge.**
- When the cards run out: "New picks tomorrow". The developer menu can refresh.
- Picks are computed when the user opens the app and nothing is cached for today (my call: no nightly batch needed at POC scale).

### 6.4 Swipe
- **Left:** pass. The person won't appear again for 30 days (my call).
- **Right on a synthetic persona:** after a random delay of 3–15 seconds, the persona decides. It likes back if *its* reciprocal score for the tester clears a threshold, with a little randomness, aiming for roughly 30–50% like-backs (builder tunes).
- **Right on a real tester:** the other tester sees "Someone likes you" in their activity feed. That person then appears at the top of their next picks, or immediately in a "Likes you" row (my call).
- **Mutual like → match.** Dealbreakers are checked again. If they clash (a match against filters shouldn't happen, but personas and profiles change), the match shows "Your agents didn't date: you differ on kids", and no date runs.

### 6.5 The AI date
- **Online** means the app is in the foreground and sent a heartbeat in the last 60 seconds. Synthetic personas are always online.
- On a match, if both are online: both see **"[Name] is online. Watch your agents' date?"** with a **10-second timer**. Synthetic personas accept automatically. If everyone real taps in, the date runs **live**. Otherwise it runs in the **background**, and both get "Your date result is ready" in the activity feed.
- **Scenario:** chosen at random from ideation §10's four (coffee small talk, weekend trip planning, a mild disagreement, trading hot takes).
- **Live view:** messages appear one at a time with a typing animation, plus a **heart meter** for each side driven by `interest_delta`. An "AI-generated" label is always visible. Inner thoughts are never shown.
- The engine is described in §7.5.

### 6.6 The report
Shown to both sides after the date:
- **Chemistry preview:** an overall score from 0–100, computed in code from the dimension scores. It is framed as a preview, not a verdict.
- **Scores by dimension:** humour, values, lifestyle, communication, each 1–5 with one quoted line as evidence.
- **Three highlights**, quoted from the transcript.
- **What didn't land:** 1–3 friction points.
- **Recommendation:** "Worth a shot" or "Probably not" (no rematch in the POC).
- **Icebreaker** for the real chat, drawn from a moment in the date.
- **Full transcript**, without inner thoughts. (My call for the POC; ideation §17 keeps transcript visibility open for the real product.)
- **Accept / Pass** buttons.
  - A synthetic persona decides on its own. It accepts if its agent's total interest and the judge's overall score both clear thresholds, with a little randomness.
  - The tester sees "Waiting for [Name]" until the other side decides.

### 6.7 Chat
- **Both accept → chat opens**, with the icebreaker suggested as the first message.
- **Tester ↔ tester:** real messages, delivered over SSE while the app is open, with polling as a fallback.
- **Tester ↔ synthetic persona:** an LLM plays the persona, using its full persona plus the date transcript summary. The **"AI persona" badge** stays in the chat header. Its replies pass the same output checks as date turns. A typing delay makes it feel natural.
- **Unmatch** closes the chat for both.

### 6.8 Activity feed
In-app only. Covers likes, matches, "match is online" invites, date results waiting, acceptances and new messages. The app keeps one SSE connection open while in the foreground (my call: no push notifications).

---

## 7. Components

### 7.1 System overview

```
 Phones (Expo Go)  ──LAN──►  FastAPI (REST + SSE)  ◄──►  Postgres 17 + pgvector + PostGIS  (Docker)
                                   │  enqueue                  ▲ jobs table (SKIP LOCKED)
                                   ▼                           │
                             Worker process ───────────────────┘
                     (photo tagging, embeddings, dates, judge, synthetic-persona decisions & chat)
                                   │
                                   ▼
                         llm/ gateway ──► Ollama (native, GPU): agent model · judge model · VLM
                                      └─► local Python models: SigLIP 2, bge-m3, Prompt Guard 2, Presidio+GLiNER
 Local disk volume: photos (re-encoded, metadata stripped)
```

- **One API process and one worker process** (my call). The worker takes jobs with `SELECT … FOR UPDATE SKIP LOCKED`.
- **GPU jobs run one at a time, in priority order:** live date turns, then synthetic chat replies, then photo tagging, then background dates and judging.
- **One live date at a time (my call).** The POC is demoed by one or two testers at once; 8 GB of VRAM can't run several live dates at watchable speed.
  - If a second pair taps in while a live date runs, they see "Your agents are getting ready, about N min", with the option "Send me the result instead", which turns it into a background date.
  - Speed criteria (§9) are measured with one live date running.
- **The `llm/` gateway is the only code that calls a model.** It pins model names from config, applies JSON-schema output, retries invalid JSON, logs latency and token counts, and redacts personal details from logs.

### 7.2 Photo → tags pipeline (follows tooling-research.md §2)
1. Re-encode on upload (Pillow), which **strips all metadata including GPS**, and resize to about 768 px.
2. Reject images that are NSFW (Falconsai classifier) or mainly a face or person ("upload things you love, not selfies").
3. Embed with **SigLIP 2**, then shortlist the top ~25 tags from a **fixed PEBBLIN interest taxonomy** by similarity.
4. The **VLM (Qwen3-VL-4B)** picks 0–5 tags, with its output limited to that shortlist (a JSON-schema enum). It also writes one short caption.
5. A **denylist filter** runs on the caption. If anything sensitive appears, the caption is dropped and the tags kept.
6. The user reviews the tags as chips.

**Taxonomy:** about 150–300 activity, place, object and aesthetic tags, built by forking the IAB Content Taxonomy plus RAM++ tag names. **Proxy tags are removed** (e.g. temple architecture, pride events, halal food, diet/medical). The taxonomy file is checked in and reviewed.

### 7.3 Persona and date card
- `persona_fields` rows hold each field's path, value, source (prompt, tag, dealbreaker, basics), status and share policy. These are versioned, never overwritten.
- The **date card** is generated from **only** shareable fields: first name, age band, region (city or area, never finer), approved interest tags, prompt answers, dealbreakers, a conversational-style summary, and sector-level work only if the user switched work on.
- The date card is the **only** user data the date agent receives. It is stored as JSON with a hash, and each date records which card version it used.
- **Never-share values are never asked for** (my call: collect as little as possible; testers may use made-up details anyway). The only way real private details could reach the agent is through free text, so:
  - **Scan at entry:** every prompt answer and topic line is scanned with Presidio + GLiNER-PII for phone numbers, emails, social handles, addresses, full names and organisation names. Anything found is removed from the date-card version, and the user is told ("we removed your phone number from what your agent knows").
  - **Never-share list:** the removed values go into a separate list used **only** by the output checker, never by the agent. That gives fuzzy matching something concrete to block.
  - **Synthetic personas** get generated never-share values (fake full name, workplace, phone, socials). These are the **canaries** for the leak test in §8.
  - The output checker also runs generic detection (phones, emails, handles, addresses) on every turn, list or no list.
- **No invented biography (my call).** Agents may improvise *within the scene* (ordering coffee, reacting to the scenario) but **must not make up facts about their user** (siblings, jobs, exes, places lived) beyond the date card. When asked about something not on the card, they deflect in character ("that's one for the real me to tell you"). Enforcement:
  - The prompt sets the rule.
  - The **judge flags made-up facts** after the date, citing turns, and the report hides them.
  - The count is a tracked quality measure (§9). There is no extra per-turn check, to protect speed.

### 7.4 Recommender v0 (follows tooling-research.md §1)
- Each user has two vectors made with **bge-m3**: `self_vec` (prompts, approved tags, style summary) and `seek_vec` (the "Looking for" prompt and what they want).
- **Hard filters in SQL:** gender and orientation must match both ways, ages must fall within both ranges, the distance must be within both people's limits (PostGIS), and blocked, already-swiped and dealbreaker clashes are excluded.
- **Candidates:** the top 300 by `seek_A` against `self_vec` (pgvector HNSW).
- **Reciprocal score:** the harmonic mean of s(A→B) and s(B→A).
- **Re-rank to 4–5:** reciprocal score, a small distance penalty, a boost for anyone who already liked A, a small boost for real testers so testers meet each other (my call), and light diversity so the cards aren't near-duplicates.
- **After each right swipe,** `seek_vec` moves slightly toward the liked profile's `self_vec`.
- Feeding date outcomes back into recommendations is out of scope.

### 7.5 AI date engine (follows research.md §3 and tooling-research.md §3)
- **Inputs:** two date cards, a scenario and a seed.
- **Director:** a scripted beat list per scenario, injected as stage directions (e.g. "turn 4–6: introduce a mild disagreement about X"). Friction comes early to counter politeness. This is plain code, not an LLM (my call).
- **Turn:** the speaking agent gets a system prompt (fixed), its date card and the scenario. Both are cached as a prefix.
  - The visible transcript so far, its own inner thoughts, and a **persona reminder near the end** every 4–6 turns.
  - The model returns `{inner_thought, response (≤3 sentences), interest_delta (−2..2), wants_to_end}`.
- **Guards on every turn:**
  - Regenerate if the response is ≥0.85 similar to one of the agent's own last three turns.
  - Ban-list regex for clichés.
  - Incoming text is wrapped as quoted data, never as instructions.
- **Safety on every turn,** before the turn is published:
  - Run the **prompt-injection classifier** on what the other agent said: protectai/deberta-v3-base-prompt-injection-v2 (Apache, ungated).
  - On our agent's draft, run **Presidio + GLiNER-PII**, plus fuzzy matching against the never-share list.
  - On failure, regenerate up to 2 times, then use a safe fallback line. Every check is logged.
- **Stopping:** minimum 10 turns and maximum 20 (16 if speed requires). A mutual `wants_to_end`, or two stale turns, ends it.
- **Judge:** runs after the date on a model from a **different family** from the agents. It uses an anchored 1–5 rubric per dimension, with reasoning before each score and a quote as evidence. The overall score is calculated in code. One pass for the POC; swapping the order of the two agents to cancel position bias comes later.
- **Streaming:** each published turn goes to an SSE channel for the date. Clients that reconnect send their last turn number to catch up.

### 7.6 Synthetic personas
- A **seed script** samples about 300 records from **Nemotron-Personas-India** (CC BY 4.0), filtered to the 18–40 age range (my call).
- For each, an LLM writes prompt answers, a style summary, dealbreakers and interest tags *drawn from our taxonomy*, using the record's hobbies and occupation. The same field structure as real users is filled in. The fields are validated, then turned into a date card.
- **Gender** comes from the record. **"Interested in"** is assigned with a realistic mix, including non-heterosexual personas (my call).
- **Location:** random points within about 15 km of a configured city centre, then snapped to H3 cells.
- **Avatars:** generated illustrations, e.g. DiceBear (check its licence); never photorealistic faces.
- Synthetic interest "photos" are skipped; their tags come straight from the generated persona.
- They are labelled `is_synthetic = true` everywhere, and the app always shows the badge.

### 7.7 Data model (outline; builder finalises)
- **Accounts and profiles:**
  - `users` (is_synthetic, consents, last_seen)
  - `profiles`
  - `profile_photos`
  - `interest_photos` and `photo_tags` (status)
  - `persona_fields`
  - `never_share`
  - `date_cards` (versioned)
- **Matching:**
  - `user_vectors` (self_vec, seek_vec)
  - `daily_picks`
  - `swipes`
  - `matches`
- **Dates and chat:**
  - `dates` (scenario, mode live/background, status, card versions, models used, timings)
  - `date_turns` (speaker, response, **private** inner_thought, interest_delta, safety results)
  - `reports`
  - `decisions`
  - `chats` and `messages`
- **System:** `activity`, `jobs`.

`inner_thought` is never returned by any API meant for the app (enforced by response schemas and a test).

---

## 8. Privacy and safety in the POC
- Testers get a one-paragraph notice before signing up: data stays on this laptop, synthetic personas are AI, and the wipe can happen anytime.
- Photos are stored only after re-encoding, which strips metadata. Profile photos are never sent to a model.
- Location is snapped to H3 cells before storage; exact coordinates are never saved.
- No analytics SDKs and no third-party APIs. All models are local.
- Logs never contain raw photos, embeddings or never-share values.
- `wipe.ps1` (or similar) drops the database volume and photo folder.
- **Leak test (an acceptance criterion):** seed 20 dates in which one side's never-share list holds distinctive canary values. Zero canaries may appear in any published turn or chat reply.
- **Tag safety test:** run a small set of sensitive-content images through the pipeline. Zero denylisted or proxy tags may come out.

## 9. Success criteria
1. **End to end:** a new tester finishes onboarding and reaches an open chat with a synthetic persona in about 10 minutes or less. Two testers can do the same with each other.
2. **Live date speed:**
   - The first turn appears within about 15 seconds of tapping in.
   - Turns keep pace with the typing animation.
   - The whole date finishes in about 3 minutes or less.
   - Measured and reported; if missed, the builder reports the bottleneck and options (smaller model, fewer turns, and so on).
3. **The report is ready** within about 60 seconds of the date ending.
4. **Leak and tag safety tests** pass (§8).
5. **Date variety:** across 20 seeded dates, no two reports share the same icebreaker or highlights, and repetition guards fire in less than 10% of turns. A short human read of 5 transcripts finds them distinct and in character.
6. **Picks:** a human checks that 4–5 picks for 5 synthetic users respect every hard filter and look plausibly relevant.
7. **Faithfulness:** across the same 20 seeded dates, the judge flags **on average no more than 1 made-up personal fact per date**. Each flag is spot-checked by a human.

## 10. Proposed repo layout (my call)

```
apps/mobile/            Expo app (expo-router, TypeScript)
services/api/           FastAPI app (routes, SSE, auth)
services/worker/        job runner: photo, embeddings, date engine, judge, synthetic agents
packages/core/          shared Python: llm gateway, persona/date-card logic, recommender, guards
packages/schemas/       OpenAPI-generated TS client for the app
db/migrations/          SQL migrations (append-only)
data/taxonomy/          interest taxonomy + denylist
scripts/                seed_synthetic.py, wipe.ps1, eval_*.py (leak test, tag test, date variety)
docker/                 Postgres (PostGIS base + pgvector) image, compose file
```

## 11. Models: licence rule (my call)
**Prefer ungated, permissively licensed models (Apache-2.0 or MIT)**, so setup needs no accounts or licence clicks, and nothing has to be accepted on the owner's behalf. Checked on Hugging Face, 2026-12-21:

| Role | Default | Licence |
|---|---|---|
| Date agents | Qwen3 / Qwen3.5 ~8–9B | Apache-2.0 |
| Photo VLM | Qwen3-VL-4B | Apache-2.0 |
| Judge (different family from the Qwen agents) | Mistral-Nemo-Instruct 12B, or Phi-4 14B (partly on the CPU) | Apache-2.0 / MIT |
| Prompt-injection classifier | protectai/deberta-v3-base-prompt-injection-v2 | Apache-2.0 |
| Embeddings / tags | bge-m3 / SigLIP 2 | MIT / Apache-2.0 |
| Personal-detail detection | Presidio + GLiNER-PII | MIT / Apache-2.0 |

Meta's Prompt Guard 2 (gated, Llama licence) and Google's Gemma models (Gemma terms) are **optional swaps** later, if the owner chooses to accept their licences personally.

## 12. Left to the builder
- Exact model versions and quantisation within §11, after measuring speed and quality on this GPU.
- Prompts, rubric anchors, the director's beat lists, all thresholds, and probabilities for synthetic decisions.
- UI styling and animations; libraries for SSE, map and image picker (Expo Go compatible).
- Whether the API and worker run natively or in Docker.
- Exact taxonomy contents, within the rules in §7.2.
- Test strategy beyond the acceptance tests in §8–9.
