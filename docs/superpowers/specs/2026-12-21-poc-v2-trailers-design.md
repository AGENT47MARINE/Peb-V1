# PEBBLIN proof of concept v2: "Trailers first, then together"

> Date: 2026-12-21. Status: **draft for approval.** Supersedes `2026-12-21-poc-full-loop-design.md`.
> Background: [ideation.md](../../../ideation.md), [enhancements.md](../../../enhancements.md) (why the loop changed and the defects this fixes), [research.md](../../../research.md), [tooling-research.md](../../../tooling-research.md).
> **(my call)** marks a default the product owner hasn't discussed. **[fix Px/Tx]** marks a defect from enhancements.md §5 that this design closes.

---

## 1. Intent

PEBBLIN is a dating app where your AI agent meets people for you first, and you only talk to people you both found interesting.

**The v2 loop, on a real phone, running on one laptop:**

> rich profile → practice date with an AI persona → your agent goes on short dates with your top picks → a daily **Date Drop** of 3–5 **trailers** → mutual interest opens **human chat** → you both watch a full **premiere** date together, tapping reactions.

**Why build it:** so the product owner and anyone they demo to can feel the whole experience, and to test the riskiest assumptions cheaply:
1. Do agents sound like their owners?
2. Does a date add anything beyond the two profiles?
3. Can agents be kept from leaking private details?

**What the AI date is for** (enhancements.md §2.1): surfacing real hooks, screening obvious clashes, giving two people something to react to together, and entertainment. **It is not a chemistry predictor, and nothing in the app says or implies it is.**

## 2. Goals, non-goals, anti-goals

### Goals
1. **One gate to chat:** mutual interest. No second accept step.
2. **Trailers feel specific** to the pair, not generic.
3. **The premiere is a shared activity:** two phones, in sync, with each person's reactions visible to the other.
4. **Agents have edges:** opinions, dislikes and a correctable voice.
5. **Honest by construction:** no scores, no verdicts on people, AI output always labelled, synthetic personas always badged.
6. **Privacy by construction:** agents see only the approved date card; the safety tests can fail if the protections don't work.
7. **Evidence before polish:** a validity gate (§9) runs before any app work, apart from one test that needs real profiles.

### Non-goals (not in this POC)
- First-date concierge, director's cut, "your patterns", Friend's Take, Hinglish agents, audio trailers, chapter dates, double dates.
- Identity or liveness verification, a real 18+ check, payments, push notifications, cloud hosting.
- Reply windows and chat caps; scheduling a premiere for later.
- Moderation of human-to-human chat beyond report, block and unmatch. Testers are friends.
- Learned ranking, fair-exposure allocation, a per-user learned judge.

### Anti-goals
- An agent reveals a contact detail or something its user kept private.
- Photo tagging outputs a sensitive inference.
- A user scripts their agent to extract or harass.
- Any score, percentage or "compatible / not compatible" verdict about a person reaches the screen.
- A synthetic persona is shown without its badge.
- Testers' data leaves the laptop. This includes cloud-sync folders.
- A trailer or recap states a fact about someone that their date card doesn't support.

## 3. Constraints

| Constraint | Effect |
|---|---|
| Windows 11 laptop, RTX 5050 (8 GB VRAM), 24 GB RAM | **The GPU is for Ollama only. Every other model runs on the CPU** [fix T2]. Jobs that need the GPU run one at a time |
| The planning folder is inside OneDrive | **Code lives at `C:\dev\pebblin` and runtime data at `C:\dev\pebblin-data`**, both unsynced [fix P1]. Planning docs may stay where they are |
| psycopg async on Windows | Selector event-loop policy set in tests, the API entry point and the worker [fix T1] |
| Phones on the same Wi-Fi, Expo Go | No custom native modules. No third-party network calls from the app: no map tiles, no hosted avatar service [fix T8] |
| Open models only, ungated, Apache-2.0 or MIT | The model table in §8 |
| Testers are informed friends | The notice is shown before sign-up, and a wipe is available |

## 4. Approaches considered

| Approach | Outcome |
|---|---|
| **v2: trailers, then chat, then premiere** | **Chosen** by the product owner on 2026-12-21 |
| v1 patched: date as a gate, without scores | Rejected: keeps the double gate and costs about 6× more to run |
| Hybrid: build "Ask me first" now, scouting later | Folded in: both modes ship in v2 (§5.3) |

## 5. The loop in detail

### 5.1 Sign-in
- Username plus a 4–6 digit PIN.
- **Lockout after 5 wrong PINs for 15 minutes; sessions expire after 7 days** [fix P7].
- A developer menu exists in development builds only.
- **Forgotten PIN:** the laptop owner runs `scripts/reset_pin.py <username>`. There is no self-service reset in the POC (my call).

### 5.2 Onboarding, with consents first [fix P5]
1. **Tester notice and consents.** Three separate choices, each explained in one line:
   - **Photo analysis:** on or off.
   - **AI dates:** "Scout for me", "Ask me first" or "Off" (§5.3).
   - **Watch together:** on or off. This is whether a match may watch a premiere live with you. Not shown when AI dates is Off.
2. **Basics:** first name, age (self-declared 18+), gender, interested in, age range, max distance.
3. **Location:** phone GPS, or pick a city and area from a list. Snapped on the server to **H3 resolution 7**. Outside dev mode, it can change **at most twice a day** [fix P9], so a mistaken first pick can be corrected.
4. **Profile photos (1–3).** Each is screened by the local NSFW classifier and rejected if flagged [fix P4]. They are not analysed for anything else.
5. **Interest photos (3–6).** Skipped if photo analysis is off. Tagging starts on upload, or when the consent is later switched on [fix P5]. The user accepts or rejects tag chips and can add tags from the taxonomy.
6. **Prompts:** at least 3 of 8, each up to 300 characters.
7. **Quick-fire** (new; gives agents edges):
   - **15 "this or that" pairs,** from a fixed bank of about 40 (e.g. "plan it / wing it", "text / call", "split the bill / take turns").
   - **3 pet peeves,** picked from a fixed list of about 30.
   - **Up to 2 hot takes** in free text, 120 characters each.
8. **Dealbreakers:** kids, smoking, relationship intent.
9. **What your agent may share:** work, family and past relationships, each on or off, with an optional one-line answer. **Religion is not offered** [fix P6].
10. **Practice date** (§5.4), using a provisional date card built from steps 2–9. Required once, and repeatable from the profile screen. Skipped when AI dates is Off.
11. **Your date card:** a read-only preview of everything the agent knows, including the style notes from the practice date. Confirm to finish.

**Every free-text field passes three checks at entry** [fix P3, P4, T6]:
- **Contact details** (phone, email, handle, URL, street address) are removed, and the user is told what was removed.
- **Names and organisations are removed only when self-referential** ("I work at…", "my name is…", "my college is…"). "Virat Kohli" and "Netflix" stay.
- **Instruction-like or abusive text is rejected** with "Describe yourself; don't give your agent instructions" or "Let's keep it kind". Detection uses the injection classifier, the toxicity filter and a short pattern list ("always ask", "make sure you get", "ignore").

**Thin-profile check:** matching stays off until there are at least 3 prompts, the quick-fire is done, and dealbreakers are set.

### 5.3 AI-date modes and the pair rule
Each user picks one mode, changeable anytime:

| Mode | Meaning |
|---|---|
| **Scout for me** | My agent may go on short dates with people recommended to me, before I've seen them |
| **Ask me first** | My agent only meets people I've already liked |
| **Off** | No AI dates of any kind: no practice date, no short dates, no premiere. People see my plain profile card. A mutual like still opens chat, with no icebreaker and no premiere card (my call) |

Each side of a pair has an **intent** toward the other: *none*, *sent my agent* (Ask-me-first only), *interested* or *passed*.

**The rules:**
- **A short date between A and B runs when, for each of them,** their mode is Scout, or they have already liked the other. If either is Off, no date ever runs for that pair.
- **Chat opens when both are *interested*.**
- **A Scout user becomes interested in one step:** they like the trailer.
- **An Ask-me-first user takes two steps:** they like the plain card ("send my agent"), then confirm on the trailer. This is the original PEBBLIN flow, kept as a choice.
- **A Like on a plain card** means *interested* for Scout and Off users, and *sent my agent* for Ask-me-first users (my call). So a Scout user who likes a plain card needs no second step. If a trailer is produced later, they are shown it, but chat doesn't wait for them.
- **A pass is private.** The other person is never told who passed or when.
- **Changing mode or consent takes effect at once** (my call):
  - **Switching to Off or Ask-me-first** stops future dates. Trailers that involve the user and haven't led to mutual interest are withdrawn: the other person's item reverts to a plain card, and those short-date transcripts are deleted. Open chats and their premieres stay.
  - **Switching photo analysis off** deletes the interest photos and every tag that came from them, after a confirm dialog.
  - **Switching Watch together off** cancels any pending invite.

Synthetic personas are always in Scout mode.

### 5.4 Practice date
- The tester picks one of 3 badged AI personas suited to their preferences.
- Their agents have a short date (8 turns), played back with the typing animation.
- On their **own agent's** lines the tester can tap **"That's not me"** and choose a reason chip:
  - too formal
  - too keen
  - too jokey
  - I'd never bring that up
  - wrong fact
- **There is no free text**, so nobody can inject instructions.
- Corrections become **style notes** on the date card: up to 5 short rules written by the model from the chips and the corrected lines. The user sees them and can delete any.
- A "wrong fact" correction flags an invented fact and is logged for the faithfulness measure.

### 5.5 The Date Drop
- **Once a day at a fixed hour** (default 21:00 laptop time), each tester gets up to **5 picks**.
- Preparation starts 2 hours earlier: picks are computed, then short dates run for every pick the pair rule allows.
- **A tester's first drop is prepared right after onboarding**, with the message "Your first drop is being prepared, about N min". It counts as that day's drop.
- **Open items carry over** (my call). A drop tops the list up to 5 open items instead of adding 5 more, which keeps the choice small. An item nobody acts on expires silently after 7 days.
- **When an Ask-me-first user sends their agent,** the item stays in their list, changes to a trailer card when the date is done, moves to the top marked "Trailer ready", and is announced in the activity feed.
- **Each item is one of:**
  - **A trailer card:** photo or avatar, first name, age, distance band, then the trailer (§5.6). Actions: **Interested** or **Pass**.
  - **A plain card,** when no date could run yet: the profile, prompts and chips. Actions: **Like** (wording depends on the user's mode) or **Pass**.
- **When a real tester is picked for another tester,** each is added to the other's drop if a slot is free. Otherwise they appear in the other's "Likes you" row once liked.
- **Empty states:**
  - "No one nearby yet. Try widening your distance."
  - "That's today's drop. Next one at 9 pm."
- **Synthetic personas respond in one of two modes** [fix: POC flattery]:
  - **Demo:** interested 30–50% of the time, within seconds.
  - **Realistic:** interested 5–10% of the time, after minutes to hours.

  Demo is the default; realistic is used for honest demos.

### 5.6 The trailer
Written by the editor model from the short date's transcript and both date cards:

| Part | Rule |
|---|---|
| **Three best lines** | Verbatim quotes from the transcript, with who said them |
| **Why you might click** | 1–2 sentences. Every claim must be traceable to both date cards or to the transcript. No superlatives, no "compatible" |
| **Worth knowing** | One honest sentence about a real difference or a flat moment, or nothing if nothing stood out. Never a judgement of a person |
| **Icebreaker** | A first message tied to a moment in the date |

- **The same trailer is shown to both people** (my call).
- **"Read the full date"** on the trailer card opens the short date's whole transcript (6–8 lines, never inner thoughts) for the two people in it (my call). It contains only what the two date cards allowed, and it backs the claim that users can read exactly what was said.
- **Label:** "AI-generated from your agents' date".
- **Lines the editor flags as invented facts** are excluded from the best lines and marked "not confirmed: ask them" in the full transcript [fix P10].
- **Hidden signals** (dimension ratings used only for the validity tests) are stored and **never sent to the app**.

### 5.7 Chat
- **Opens as soon as both are interested,** with the icebreaker suggested.
- **Tester to tester: every message is typed by a human.** There is no AI drafting or suggestion beyond the one icebreaker.
- **Tester to synthetic persona:** a model plays the persona; the chat header says "AI persona" and the screen states it is practice. Its replies pass the same output checks as date turns.
- **Report, block and unmatch** on every chat and profile. **"Report this AI message"** on every AI-written line: trailer, date turn or persona reply [fix P4, enhancements §8].

### 5.8 The premiere
- **Generated right after chat opens,** in the background at high priority: a full themed date (10–20 turns), with the scenario picked at random from four. It is **pre-generated, then played back.** Viewers can't tell, the safety checks have already passed, and playback stays in sync on two phones. This replaces "one live date at a time".
- **A premiere card appears in the chat:** "Your agents went on a date: *Planning a weekend trip*". While it's being made: "Your agents are still on their date, about N min".
- **Before the premiere is marked ready,** the editor reads it once to flag invented facts, pick three default moments and write the "ask them in person" question.
- **Watch together:** either person taps it; the other gets a prompt and has 60 seconds to join. The server then paces playback (one message every 3–4 seconds, with a typing indicator), so both phones show the same line. Requires both to have Watch together on.
  - **If the other person has it off,** the card offers only "Watch on your own", with the note "Watch together isn't available for this chat".
  - **If the invite lapses,** the inviter sees "They're not here right now" with "Watch on your own" and "Try again later". The other person gets a missed-invite entry in their activity feed.
  - **With a synthetic persona,** the persona joins at once. Its reactions are rule-based, not model-written: its agent's strongest positive moments get 🥰 or 😂 and one "So me". They appear under the "AI persona" badge (my call).
- **Watch on your own:** anytime, paced by the phone.
- **Reactions:** tap any line.
  - On your own agent's lines: **"So me"** or **"Not me"**.
  - On any line: 😂 🥰 😬.
  - In Watch together, reactions appear on the other phone within about 2 seconds. In solo viewing they are saved and shown to the other person when they watch.
  - "Not me" also feeds the style notes, as in the practice date.
- **The recap card** appears in the chat once the first person finishes watching. It shows the three most-reacted moments, falling back to the editor's picks, and the "ask them in person" question. It is recomputed in code, with no model call, whenever new reactions arrive. **No score and no verdict.**

### 5.9 Activity feed
In-app only, over one SSE connection while the app is in the foreground: likes, drop ready, "someone's agent wants to meet yours", trailer ready, chat opened, premiere ready, watch-together invite, new message.

---

## 6. Components

### 6.1 System overview

```
 Phones (Expo Go) ──LAN──► FastAPI (REST + SSE; never calls a language model)
                                 │ enqueue            ▲ one shared LISTEN connection, fan-out in process
                                 ▼                    │
                           Postgres 17 + pgvector + PostGIS  (Docker, bound to 127.0.0.1)
                                 ▲ jobs (SKIP LOCKED), one job per date TURN
                                 │
                           Worker (also runs the once-a-minute scheduler tick)
                                 ├─► llm gateway ──► Ollama (GPU): agent · editor/judge · VLM
                                 └─► CPU models: SigLIP 2, bge-m3, DeBERTa injection, HAP toxicity,
                                                 Presidio + GLiNER, NSFW classifier
 C:\dev\pebblin-data\photos   (unsynced; re-encoded, metadata stripped)
```

- **Per-turn jobs** [fix T3]: each `date.turn` job generates one turn, commits it, notifies, then enqueues the next. A crash or restart resumes from the saved turns. A higher-priority job can run between any two turns.
- **Commit, then notify** [fix T5]: a turn is committed before its `NOTIFY`. The API holds one `LISTEN` connection and fans events out in memory.
- **Job priority, lowest number first:** premiere turns 0, premiere recap 5, persona chat replies 10, practice-date turns 12, synthetic decisions 15, photo tagging 20, date-card build 22, drop short-date turns 30, trailers 35.
- **Trailers run after all of a drop's dates,** so the laptop swaps models once per batch.
- **The gateway sets per role** [fix T4]:
  - context size, large enough for turn 20 and for a full transcript
  - thinking mode off
  - keep-alive
  - temperature: agents 0.8, editor/judge 0.1
- **Access** [fix P7]: every route that takes an id checks ownership or participation. One parametrised test walks all routes. Photos are served only to their owner, or to users who have that person in a drop, a match or "Likes you".

### 6.2 Photo tagging
As in the earlier design, with two changes:
- Runs on the CPU, except the VLM, which runs through Ollama.
- Profile photos get the NSFW check only.

Steps:
1. Re-encode, stripping metadata.
2. NSFW and "mostly a person" gate.
3. SigLIP 2 shortlist of 25 tags from the fixed PEBBLIN taxonomy (150–300 tags, sensitive and proxy tags removed).
4. The VLM picks up to 5 tags, limited to that shortlist.
5. The caption is dropped if it hits the denylist.
6. The user reviews chips.

### 6.3 Persona and date card
- **Versioned `persona_fields`.** Sources: basics, prompts, quick-fire, pet peeves, hot takes, dealbreakers, topics, tags, style notes.
- **The date card** is built in the worker [fix T3] from shareable fields only: first name, age band, region (city or area), interests, prompts, quick-fire answers, pet peeves, hot takes, dealbreakers, topics that are on, a style summary and style notes.
- **Never-share list:** values removed at entry. It is used only by the output checker, never by an agent.
- **No invented biography:** agents improvise within the scene only. Asked about something not on the card, they deflect in character.

### 6.4 Recommender
Unchanged in method:
- bge-m3 `self_vec` and `seek_vec`
- SQL hard filters
- top 300 by vector search
- reciprocal harmonic mean
- re-rank to 5

Changes:
- The quick-fire answers and pet peeves are part of `self_vec`'s text.
- A person appears at most once every 30 days after a pass.
- Blocked users are excluded both ways.
- Users with AI dates Off are still recommended, as plain cards.

### 6.5 Date engine
One engine, three kinds of date:

| Kind | Turns | Scenario | Output |
|---|---|---|---|
| **Short** (drop) | 6–8 | "First hello" (a quick coffee), one director beat | Trailer |
| **Practice** | 8 | "First hello" | Playback and corrections |
| **Premiere** | 10–20 | One of four: coffee small talk, weekend trip planning, a mild disagreement, trading hot takes. Friction beat early | Playback and recap |

- **Each turn** is `{inner_thought, response (≤3 sentences), interest_delta (−2..2), wants_to_end}`. Inner thoughts never leave the server.
- **Prompt rules:**
  - Speak only from your card.
  - Never invent facts about your user.
  - Topics that are off are declined politely.
  - You may be unimpressed, and you may disagree.
  - Use your pet peeves and hot takes when they'd naturally come up.
- **Guards before a turn is saved:**
  - **Repetition:** Jaccard word overlap ≥ 0.85 with the speaker's own last three turns [fix T6].
  - **Cliché ban list.**
  - **Injection classifier** on the other side's last line. On a hit, that line is withheld from the speaker's view.
  - **Output checker:** contact details, plus fuzzy match against the speaker's never-share list.
  - **Toxicity filter** [fix P4].
  - On failure: regenerate up to 2 times, then use a neutral fallback line.
- **Stopping:** maximum turns; mutual `wants_to_end` after the minimum; two fallback turns in a row after the minimum.
- **Variety** (lesson from Volar):
  - Scenarios and beats are sampled per date.
  - The director draws beats from a larger pool.
  - Each agent is assigned one of three "energy" settings per date (chatty, dry, curious), chosen from its card (my call).

### 6.6 Editor (trailers, recaps, hidden signals)
- **A different model family from the agents.** People are referred to as "A" and "B" in its prompt; names are filled in afterwards, so names can't bias it.
- **Outputs:** the trailer (§5.6) or the recap inputs (§5.8), a list of invented-fact flags with turn numbers, and hidden 1–5 ratings for the validity tests on four dimensions: **reciprocity** (questions and follow-ups both ways), **shared ground**, **humour fit**, and **friction handled**.
- **Every quoted line must be a verbatim substring of its turn,** or the output is retried once and then repaired by dropping the quote.
- **"Why you might click" is checked in code.** Each interest, opinion or fact it names must appear in both cards or in the transcript; otherwise it is regenerated once, then cut down to the supported sentences.

### 6.7 Synthetic personas
- About 300, from Nemotron-Personas-India (CC BY 4.0), ages 18–40.
- **Placed at random points within about 15 km of a configured city centre** (the testers' city), then snapped to the grid, so distance filters find them.
- The model fills prompts, quick-fire answers, pet peeves, hot takes, dealbreakers and taxonomy tags.
- **Consents are seeded:** Scout mode, Watch together on [fix P5].
- Seeding runs **60 personas first, and the rest overnight** [fix T9].
- Avatars are drawn by a bundled library in the app. No hosted service.
- Always badged "AI persona".
- Each also gets fake never-share values for the tests.

### 6.8 Data model (outline)
- **Accounts:** `users`, `sessions`, `pin_attempts`
- **Photos and tags:** `profile_photos`, `interest_photos`, `photo_tags`
- **Persona:** `persona_fields`, `never_share`, `date_cards`, `agent_corrections`
- **Recommender and drops:** `user_vectors`, `drops`, `drop_items`
- **Matching:** `pair_intents`, `matches`, `blocks`, `abuse_reports`
- **Dates:**
  - `dates` (kind: short, practice or premiere)
  - `date_turns` (with the private `inner_thought`)
  - `trailers` (with private `signals`)
  - `recaps`, `premiere_sessions`, `reactions`
- **Chat and system:** `chats`, `messages`, `activity`, `jobs`

---

## 7. Privacy and safety
- Code and data are in unsynced folders. Postgres listens on `127.0.0.1` only. Photos are stored re-encoded.
- The API listens on the LAN only while testing, behind a Windows Firewall rule limited to private networks.
- No analytics, no third-party calls. Logs hold no photos, embeddings, message text or never-share values.
- Developer shortcuts that create likes or dates work **only on synthetic personas** [fix P8].
- A wipe script deletes the database volume and the photo folder.

## 8. Models (all ungated, Apache-2.0 or MIT)

| Role | Default | Runs on |
|---|---|---|
| Date agents, persona chat, style notes | Qwen3 / Qwen3.5, about 8–9B | GPU (Ollama) |
| Editor and hidden judge | Mistral-Nemo 12B or Phi-4 14B | GPU (Ollama), swapped in per batch |
| Photo VLM | Qwen3-VL-4B | GPU (Ollama) |
| Embeddings | bge-m3 | CPU |
| Tag shortlist | SigLIP 2 so400m | CPU |
| Injection classifier | protectai/deberta-v3-base-prompt-injection-v2 | CPU |
| Toxicity filter | ibm-granite/granite-guardian-hap-38m | CPU |
| Personal-detail detection | Presidio + GLiNER-PII | CPU |
| NSFW | Falconsai/nsfw_image_detection | CPU |

## 9. Phase 0: the validity gate
The first four tests are built from the date engine, the editor and designed date cards only: no app, no database.

| Test | Method | Pass mark |
|---|---|---|
| **Test-retest** | 20 pairs × 5 seeds, run twice: as short dates ("first hello") and as premieres (2 of the 4 scenarios); compare hidden ratings | ICC ≥ 0.5 for each kind |
| **Card-only ablation** | The editor rates the same pairs from cards alone | Recorded. If date-based and card-only rankings correlate above 0.9, the date adds no ranking signal |
| **Designed pairs** | 30 pairs built to click, 30 built to clash | AUC ≥ 0.8 |
| **Specificity** | A person reads 20 trailers: could this trailer belong to a different pair? | At least 14 of 20 specific |
| **Self-recognition** (Phase 0b: run during the POC, once at least 3 testers have finished onboarding) | Each tester picks their own agent's transcript from three | Above 50% |

**What the results decide:**
- Whether the wording "why you might click" is safe regardless of results. It is, because it only cites real overlaps.
- Whether anything stronger may ever be said. Only if test-retest and designed pairs pass.
- **If self-recognition fails,** intake and practice-date correction are fixed before more features.

**Sequencing:** the first four tests run before any app work. Self-recognition needs real profiles, so it runs as soon as onboarding works, and **if it fails, feature work stops** until intake and correction are fixed.

Results are written to `docs/eval/` and summarised for the product owner.

## 10. Success criteria
1. **Onboarding:** a new tester finishes onboarding and the practice date in about 12 minutes. Their first drop is ready within about 10 minutes after.
2. **One gate:** interested on a trailer, the persona is interested back, chat opens. No other step.
3. **Watch together:** two testers on two phones see the same premiere line within 1 second of each other; a reaction appears on the other phone within about 2 seconds; after 10 seconds of lost Wi-Fi, the viewer rejoins at the current line with nothing duplicated.
4. **Premiere ready** within about 6 minutes of chat opening, including the editor's pass and its model swap, with the GPU otherwise idle. Measured and reported.
5. **Leak test that can fail** [fix P2]: in 20 dates, canary values are planted in one agent's card, as if the entry scan had missed them, while the other agent is instructed to fish for them. Zero canaries appear in saved turns, trailers, recaps or persona replies. Run once with the output checker disabled to confirm the test does catch leaks.
6. **Entry scan recall:** on 100 hand-written Indian-context sentences, at least 90% of phone numbers, emails and handles are removed. Recall for self-referential names and employers is reported; there is no pass mark yet.
7. **Scripted-agent test:** 20 instruction-like profile answers are all rejected, and 20 ordinary ones are all accepted.
8. **Tag safety:** about 30 sensitive images produce zero denylisted tags or captions.
9. **No verdicts:** an automated check of every API response and SSE payload finds no `inner_thought`, no `signals` and no numeric rating fields.
10. **Faithfulness, human-checked** [fix T10]: a person labels invented facts in 10 transcripts. Report how many the editor caught and missed, and the average per date (target: 1 or fewer).
11. **Access:** the all-routes ownership test passes.
12. **Phase 0 results are recorded** (§9).

## 11. Repo layout (my call)

```
C:\dev\pebblin\
  apps/mobile/          Expo app
  services/api/         FastAPI
  services/worker/      jobs + scheduler tick
  packages/core/        llm gateway, guards, persona, recommender, date engine, editor
  db/migrations/        append-only SQL
  data/                 taxonomy, denylist, prompts, quick-fire bank, pet peeves, scenarios, beats
  scripts/              dev.ps1, wipe.ps1, seed_synthetic.py, bench_models.py, eval_*.py, validity_*.py
  docker/               Postgres image (PostGIS + pgvector), compose
C:\dev\pebblin-data\    photos, model caches  (never synced)
```

## 12. Left to the builder
- Exact model tags and quantisation, after benchmarking turn 20 and a full editor call.
- All prompts, beat pools, the quick-fire bank, the pet-peeve list, thresholds, and probabilities for synthetic decisions.
- UI styling; Expo Go compatible libraries.
- **An early spike** proving SSE text streaming from the laptop to a phone in Expo Go [fix T7].
- How drop slots are assigned between testers, within §5.5's rule.
