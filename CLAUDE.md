# CLAUDE.md — callbot

Pharmaceutical sales **call-logging voice assistant**. The bot **initiates** a post-visit
debrief (greets the rep by name), confirms the HCP/account, derives the product from the
graph, and walks a **product-specific debrief** — logging products, samples, access/barriers,
objections, commitments, adverse events while staying natural and surfacing account context.
Built across the J&J portfolio (`data/jnj.py`): Darzalex/Tecvayli/Talvey/Carvykti (heme),
**INLEXZO** (GU/bladder), Erleada, Rybrevant, Tremfya/Stelara (immunology), Spravato/Invega
(neuro) — each carries its own **query graph** of debrief topics. Two design goals: **fast**
(sub-second turns) and **interesting/useful** (remembers across visits, surfaces barriers in flow).

> Setup + full **HTTP API reference** & examples: **`README.md`**.
> Executive solution design (problem → architecture → perf → risks → roadmap):
> **`docs/SOLUTION_DESIGN.md`**.

## Working rules (IMPORTANT)
- **Use the Bash tool, not PowerShell**, for shell commands here.
- **All config lives in `.env`** (pydantic-settings). Change models/keys by editing
  `.env` — never via shell env-var overrides.
- `.env` holds a live `OPENAI_API_KEY` (`sk-proj-…`). **Never echo, print, or commit it.**
  `.gitignore` excludes `.env` and snapshots.
- When running live tests, **read the actual output critically** (role-play both humans):
  catch parroting, repetition, tangents, robotic phrasing, ID leaks — don't just confirm
  it ran. You are the QA.

## Run
```bash
# one QA scenario (0..19): real models, prints transcript + per-turn first-token/full latency
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.qa_suite <idx>
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.qa_suite          # list scenarios
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.qa_cli --jnj      # interactive streaming CLI
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.api               # FastAPI service on :8000 (Swagger at /docs)
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m pytest                         # 236 tests, offline (mock; tests/conftest.py forces it)
```

**HTTP API (`callbot/apps/api.py`; needs the `api` extra: fastapi+uvicorn).** Exposes the
SAME validated pipeline over HTTP: `GET /health` · `GET /reps/{rep}/hcps` · `POST /calls` ·
`POST /calls/{id}/turn` (full reply JSON) · `POST /calls/{id}/turn/stream` (**SSE**) ·
`GET /calls/{id}` · `POST /calls/{id}/end` (writeback → Interaction). SSE streams real model
token deltas (`stream=True`) but re-chunks them into **compliance-guarded whole sentences**
before emitting — a claim sentence never reaches the client/TTS (token-streamed from the
model, sentence-streamed to the client). Loader is `jnj` per `.env` → use rep ids like
`os_001`/`is_001` (not `rep1`). **Full endpoint reference + examples: `README.md`.** Tests
inject the mock provider via `app.state.settings_override` (`tests/integration/test_api.py`).
qa_suite/qa_cli use the real OpenAI models from `.env`; pytest forces `mock` (fully offline) via `tests/conftest.py` (overrides .env, since .env sets real CLASSIFIER/INCALL providers).

## Models (per-job roles, all provider-agnostic via `.env`)
| Role | `.env` | Model | Used for |
|------|--------|-------|----------|
| LARGE | `LARGE_MODEL_ID` | `gpt-5` | agenda generation (slow path) |
| SMALL | `SMALL_MODEL_ID` | `gpt-4.1-mini` | user-facing **phrasing** (every turn) |
| CLASSIFIER | `CLASSIFIER_MODEL_ID` | `gpt-4.1-nano` | per-turn comprehension → **turn intent (drives routing)** + in_domain/AE/objection/fills/notes; reads short replies IN CONTEXT; regex = safety backstop only |
| EXTRACT | `EXTRACTOR_MODEL_ID` | `gpt-4.1-mini` | **in-call rolling** extraction (runs during the call → must be fast) |
| WRITEBACK | `WRITEBACK_MODEL_ID` | `gpt-5` | **end-of-call** write-back (post-call, no latency constraint → strongest model); falls back to EXTRACT |
| INCALL | `INCALL_MODEL_ID` | `gpt-4.1-mini` | §4a in-call reasoning + product-checklist **coverage** pruning |

`Settings.provider_for(role)`/`model_for(role)` dispatch; unset CLASSIFIER/EXTRACT/INCALL
fall back to SMALL/LARGE. nano underperforms at *phrasing* (drops SURFACE bridges, reuses
skeletons) but is fine for *classification* — keep them on separate roles.
**Model access:** this project's key has NO access to plain `gpt-4.1` / `gpt-5.1` /
`gpt-5.4-nano` (403). Accessible: `gpt-5`, `gpt-4.1-mini`, `gpt-4.1-nano`.

## Architecture (phase × intent, two-speed)
- **Routing core** — `dialogue_manager.py` (`process_turn`): an explicit conversation
  **PHASE state machine** (`models.Phase`: GREETING→IDENTIFY→CAPTURE→WRAP→CLOSED on
  `CallSession.phase`) × an LLM **turn intent** (`TurnAnalysis.intent`, closed set in
  `models.INTENTS`, from the nano CLASSIFIER) → `BotAction`. **Routing is NOT regex** — the
  old regex/elif soup was replaced by `_route` + per-phase handlers (`_h_identify/_h_capture/
  _h_wrap/_h_closed`, `_capture_action`, `_offer_wrap`). Each phase defines its legal actions,
  so the "anything else?" loop, post-wrap agenda bleed, and confusion-as-fabricated-concern
  are impossible by construction. Only safety backstops remain (AE detector + `_OFFDOMAIN_RE`,
  fail-open). The bot **initiates** the call (`open_call` greets first). Short replies are read
  IN CONTEXT (a "no" answering "any barriers?" = provide_info, not a wrap — see classifier
  `_SYSTEM`). DON'T add routing regexes (user directive); fix mis-routes via the classifier
  prompt or phase logic.
- **IDENTIFY → product-driven debrief** — IDENTIFY confirms the **HCP + account FIRST** (the
  identity question; never name a product/brand there). The **product is NOT asked — it's
  derived SILENTLY from the graph** (`store.products_for_hcp` matches HCP `disease_group` →
  `Product`; we already know it, so no "is this INLEXZO?" step), then loads the **debrief
  queue**: cross-visit CONTINUITY (last call's commitments/objections, via
  `surfacer.continuity_followups`) + the product's PREDEFINED topics (`Product.followups` — the
  per-brand query graph in `data/jnj.py`; e.g. INLEXZO → insertion procedures, Tremfya →
  step-edit/injection-training). CAPTURE walks the queue, rendered as DEBRIEF prompts ("did this
  come up?"), never the raw clinical question.
  **Coverage is a HYBRID LLM judgment, never hard-coded skip rules**: on-path the phraser sees
  the open pool + what's discussed and picks the next genuinely-open topic (skip covered,
  re-ask per-patient); off-path §4a prunes covered topics from the queue.
- **Latency — classifier OFF the blocking path (speculation)**: every turn, the API phrases an
  LLM-FREE phase-default action (`process_turn(..., speculative=True)`; phase-aware intent,
  store-free, side-effect-free) IN PARALLEL with the real nano classifier; if the real route
  matches (the common CAPTURE case), the speculative phrasing is reused → wall-clock ~0.9s
  (was ~1.7s). Divergence safely re-phrases (never wrong, never slower than baseline); falls
  back to the sync path on any error. Phrasing always degrades to the instant PassthroughPhraser
  if the live model stalls.
- **Three slow/background lanes (all OFF the latency path)** — in `session.py`:
  1. **§4a in-call reasoning** (`reasoner`, INCALL): continuous propose/dispose between
     turns, consumed opportunistically — surfaces relevant barriers AND judges product-checklist
     coverage (`covered_topics`, common-sense/per-patient) to prune the debrief queue off-path.
  2. **Rolling extraction** (`extractor`, EXTRACT): every N turns re-extracts the
     transcript in the background and folds it (monotonically) into `slot_state` +
     `covered_agenda_ids`, keeping the agenda thread authoritative mid-call. Runs DURING the
     call → fast model (gpt-4.1-mini).
  3. **End-of-call writeback** (`end_call`, `writeback_extractor`, WRITEBACK role): post-call
     authoritative commit → store → regenerate agenda → snapshot. No latency constraint →
     gpt-5. Split from the in-call EXTRACT lane so each is sized to its own budget.
- **In-memory GraphRAG** — `store.py` (networkx DiGraph + O(1) dicts), per-rep stores
  served by `warming.py` `GraphWarmer` (LRU+TTL, lazy fallback). `data/jnj.py` builds the
  synthetic J&J dataset (accounts/HCPs/reps/barriers/insights).
- **Composition root** — `container.py` (`build_system`) wires everything from `Settings`;
  every component is behind an ABC + registry (pluggable, provider-agnostic).

## Key modules
`dialogue_manager.py` (phase×intent routing) · `turn_classifier.py` (LLM comprehension →
intent) · `surfacer.py` (entity-triggered barriers/insights, product/continuity lookups) ·
`phraser.py` (instant PassthroughPhraser — also the speculation/stall fallback) ·
`compliance.py` (AE detection + output guard) · `incall_reasoner.py` (§4a + coverage) ·
`session.py` (lifecycle + slow lanes + enrichment) · `store.py` · `warming.py` ·
`agenda*` · `extractor*` · `models.py` (pydantic v2; `Phase`, `INTENTS`, `BotAction`) ·
`config.py` · `data/jnj.py` (brands + per-product query graph) · `apps/` (api — LLM phrasing +
parallel speculation; qa_cli — `_bot_prompt`; qa_suite, live_demo, forensics).

## Conversation-quality invariants (don't regress — see auto-memory)
- **Bot initiates** the call and greets the rep **by name** (from the warmed graph).
- Opener order: greet → **confirm HCP + account FIRST** (the identity question; never name a
  product/brand there) → **product derived SILENTLY from the graph** (not asked/confirmed) →
  product-specific debrief. Never inject the product/barrier agenda question into the opener.
- **Short replies are read IN CONTEXT** (the bot's last line): a "no" answering "any barriers?"
  is *"no barriers"* (`provide_info`, keep walking the checklist), NOT `decline_more`/wrap.
  `decline_more`→wrap only when declining an open "anything else?".
- An in-call **commitment** ("I'll send the dossier") is opened as a commitment, **never a
  barrier** — even when it names prior-auth/formulary (`_COMMIT_TRIGGER` guards `enrich_from_utterance`).
- Post-wrap empty turns ("no"/"yes") terminate with a brief `WRAP_UP(final=True)` sign-off —
  never loop "Anything else to log?".
- SURFACE must bridge from the rep's line AND name the specific barrier.
- Concern turns ENGAGE the concern (ACK_CONCERN); don't surface an unrelated note.
- A forward commitment is logged (ACKNOWLEDGE), not probed.
- Concrete facts ("I left N samples") are acknowledged that turn, never overridden.
- Off-domain (traffic/car/lunch) is politely DECLINED + steered back (`_OFFDOMAIN_RE`
  backstop catches what the classifier misses).
- AE_ACK / ACK_CONCERN vary phrasing; ACK_CONCERN offers to route, never fabricates
  pharma specifics or generates clinical content.
- An HCP "side-effect profile concern" is NOT a patient AE conversationally, but the
  regex backstop still routes it to the safety queue (fail-open; a human triages).

## Performance reality (measure, don't assume)
- The nano classifier (~0.9–1.0 s) is the dominant on-path cost. It's **no longer in front of
  phrasing**: the API phrases the LLM-free phase-default IN PARALLEL with it (speculation) and
  reuses that when the real route matches. **Wall-clock ≈ 0.9 s on common CAPTURE turns**;
  divergent turns (control intents / SURFACE / recall) re-phrase at ~1.5–1.7 s. Wall-clock is
  **noisy run-to-run** (the nano call itself varies ~0.9–1.2 s) — don't over-read one run.
- The QA suite's per-turn `first-token | full` numbers are **phrasing only** (~0.5 s / ~0.8 s
  p50) — they exclude the classifier; for true latency measure **wall-clock** request→reply.
- §4a in-call reasoning + rolling extraction are **off** the path (inter-turn gap). Agenda gen
  (gpt-5, ~50–110 s) and end-of-call writeback (gpt-5) are off the hot path (one-time / post-call).
- **Not yet built:** the voice loop (ASR / endpointing / TTS) — the one real gap. Realistic
  end-to-end time-to-first-audio ~1.5–2.5 s. Remaining on-path win: extend speculation to more
  divergent turns. See `docs/SOLUTION_DESIGN.md` §6.

## Testing
`pytest` (236 tests, offline/mock — incl. `tests/integration/test_api.py`). For
conversation quality, run `qa_suite` scenarios 0–19 (OS/IS reps × brands × themes ×
barrier/clean) and judge: contextual_relevance, naturalness, off_domain, adverse_event,
barrier_surfacing, access_engagement, samples_ack, no_repeat, response_time (flag non-first
turn full > 2000 ms). Latest realistic run (§4a + rolling active): 20/20.
