# BUILD SPEC — Conversational Call-Logging Assistant

> A build brief for an autonomous coding agent (Claude Code). It is self-contained: it assumes no prior conversation. Read it top to bottom, then build in the phase order given in §12. Run the tests in §13 after each phase.

---

## 0. How to use this document

- Drop this file into the repo root as `BUILD_SPEC.md`. Create a short `CLAUDE.md` that points to it and restates the conventions in §5.
- Build **phase by phase** (§12). Do not start a later phase until the current phase's acceptance tests (§13) pass.
- The whole system is buildable and testable **without any audio hardware or telephony**: voice is isolated behind adapters, and a text-mode harness (§8.12) drives a full conversation from the terminal. Build and verify everything in text mode first; real voice adapters are a clearly-scoped later phase.
- Where a choice is left open, a **default** is given so you are never blocked. Use the default unless told otherwise. Open decisions are listed in §15.

---

## 1. Overview & objective

Build a **voice-first assistant that lets pharmaceutical sales representatives log their visits ("calls") with healthcare professionals (HCPs) by talking**, instead of filling in forms.

The product must be two things at once:

1. **Fast** — turn latency low enough to feel like a natural conversation.
2. **Interesting over time** — questions that are specific to each HCP's history and do not repeat visit after visit, or reps stop using it.

The central engineering idea that makes both possible is a **two-speed design**:

- A **slow path** (a larger LLM) does the heavy reasoning **off the critical path** — both *after* a call (producing the next visit's agenda) and *continuously during* a call in the background, hidden behind the natural latency of human speech (§4a). It never runs at the turn boundary.
- A **fast path** (a small model) runs the live conversation, doing only cheap work: pick the next pre-computed question and say it.
- Both paths share one **in-memory GraphRAG store** (the hub) holding each HCP's working set, history, and the cached question agenda.

### 1.1 Naming: "interesting" means *useful / "it remembered"*, not *novel*

The second goal is written above as "interesting / non-repeating." Treat that as shorthand, not the target. The real lever is **relevance and continuity**: questions that prove the system remembered the last visit and help the rep follow through and look prepared in front of the HCP (e.g. *"Last time Dr. Sharma wanted comparison data before deciding — did you share it?"*). That question works because it is *grounded and remembered*, not because it is new. Novelty is a **byproduct** of grounding in real history, never a goal in itself.

This matters operationally: optimizing for variety pushes the agenda generator toward ungrounded or invented questions, which collides head-on with the grounding + `source_facts` compliance rules (§9.1, §14). With thin history the two pulls — "don't repeat" vs "stay grounded" — actively fight; **relevance wins, every time.** Wherever this spec says "interesting" or "non-repeating," read it as **"relevant and continuous, grounded in this HCP's actual history."** Divergence and adherence remain diagnostics, never optimization targets (§8.11).

---

## 2. Glossary

| Term | Meaning |
|---|---|
| **HCP** | Healthcare professional (e.g., a doctor) the rep visits. |
| **Call / visit** | One interaction between a rep and an HCP that gets logged. |
| **Rep** | Sales representative using the assistant. |
| **Slot** | A field the conversation must fill (products discussed, samples, next steps, etc.). See §7. |
| **Agenda** | Ranked list of pre-phrased candidate questions for an HCP's *next* visit. |
| **Agenda item** | One candidate question + metadata (target slot, rationale, priority, source facts). |
| **In-memory GraphRAG store** | The shared in-RAM store: graph of entities/relationships + dictionaries for fast lookup + the cached agenda. The hub of the system. |
| **Working set** | The slice of data loaded into the store for one session (one rep's HCPs, products, recent history) — not the whole company. |
| **Writeback** | The background pass after a call: structure the log, enrich the graph, and generate the next-visit agenda. |
| **Resolve-after** | Extract raw mentions during the call; resolve them to known entities deterministically afterward. |
| **Divergence** | How far a rep's utterance is from the current agenda/slots; derived from the matcher's score. A diagnostic, never a target. |
| **ASR / TTS** | Automatic speech recognition (speech→text) / text-to-speech (text→speech). |

---

## 3. Goals & non-goals

**Goals**
- A working conversational logging loop that fills the slot schema through natural dialogue.
- Questions sourced from each HCP's history → structurally non-repeating and occasionally insightful.
- Heavy reasoning kept off the real-time turn loop (two-speed design).
- The system gets sharper with use: each call's writeback improves the next call's questions.
- Adverse-event (AE) detection and basic compliance guardrails (§14).
- Clean module boundaries so ASR/TTS/LLM are swappable.

**Non-goals (v1)**
- Open-ended general chit-chat.
- Real telephony / production-grade streaming audio (adapters are stubbed; real adapters are a later phase).
- Any external "system of record" integration. Persistence in v1 is a local snapshot of the store (§15). Do **not** build a CRM integration.
- Clinical decision support or generating medical/efficacy claims (explicitly forbidden — §14).
- Maximizing how closely reps follow suggested questions (adherence is not a success metric).

---

## 4. Architecture

```mermaid
flowchart TB
  subgraph SLOW["Slow path — runs after the visit, off the call"]
    LLM["Larger LLM<br/>reasons over HCP history"]
    EXT["Extraction<br/>structure the finished log"]
  end

  STORE[("In-memory GraphRAG store + cache<br/>working set · history · cached agenda")]

  subgraph FAST["Fast path — the live conversation"]
    ASR["Rep speaks<br/>ASR (speech to text)"]
    DM["Dialogue manager<br/>select question + track state"]
    SLM["Small model<br/>phrase + speak (TTS)"]
  end

  LLM -- "writes next-visit agenda" --> STORE
  EXT -- "enrich graph" --> STORE
  STORE -- "context + cached agenda" --> DM
  ASR --> DM
  DM --> SLM
  SLM -- "next turn" --> ASR
```

The **in-memory GraphRAG store is the hub**. The slow path writes into it (agenda + enrichment); the fast path reads context and the cached agenda from it on every turn. "Cache" is not separate from the graph — it is the cached-agenda + warmed-working-set layer of that same store.

---

## 4a. In-call background reasoning (three-tier model)

§4 reads as "two-speed: slow = after, fast = during." That under-describes the design. The large model also reasons **during** the call, in the background, exploiting the dead time in human conversation — while the rep is speaking, while TTS is playing, during pauses — as free compute. By the time the rep finishes a turn, the next action is **already computed**; the fast path only reads the freshest result and speaks.

This is **latency hiding, not latency reduction.** The compute takes just as long; it happens under the cover of speech, the way a person forms a reply while still listening. The §8.4 `rerank` hook and §10 "rerank runs async during rep speech" are this mechanism — promoted here from a footnote to a first-class tier.

State the system as **three tiers, not two**:

- **(a) Post-call deep reasoning** — full extraction, enrichment, next-visit agenda generation. Batchable, truly offline. The **safety floor**.
- **(b) In-call background reasoning** — continuous large-model passes during the call: re-rank the agenda, draft new candidate items, parse messy multi-fact utterances, raise divergence/AE flags. Writes **proposals** into the store. The **differentiator**.
- **(c) Turn-boundary commit** — deterministic, cheap, no reasoning: read the freshest proposal from the store, reconcile the last delta, phrase and speak.

```mermaid
flowchart TB
  subgraph A["(a) Post-call deep reasoning — offline, batchable, the floor"]
    EXT2["Extraction + enrichment"]
    GEN["Next-visit agenda generation"]
  end
  subgraph B["(b) In-call background reasoning — continuous, hidden behind speech latency"]
    BG["Large model: re-rank agenda · draft candidates · parse messy utterances · flag divergence/AE"]
  end
  STORE2[("In-memory GraphRAG store<br/>single source of truth + sync point")]
  subgraph C["(c) Turn-boundary commit — deterministic, cheap, no reasoning"]
    PICK["Pick freshest proposal + reconcile last delta"]
    SAY["Phrase + speak"]
  end
  A -- "writes agenda + enrichment" --> STORE2
  B -- "PROPOSES: re-ranked agenda, new items, flags" --> STORE2
  STORE2 -- "freshest proposal" --> C
  C -- "DISPOSES: commits at turn boundary" --> STORE2
  SAY -. "speech time = compute budget for (b)" .-> B
```

### 4a.1 The think-time inequality
The design pays off only while:

> **(large-model time per useful pass) < (typical speech-turn duration)**

With ~3–5s passes and 10–20s rep turns you fit 2–4 passes per turn; a 15s pass barely fits one and commits stale. This **constrains the choice of background model**: it must close a useful pass inside a speech window, so it is *not* necessarily the same (possibly slowest) model used for post-call agenda generation, and must never be the slowest available. Config key `incall_model_id` (defaults to `large_model_id`).

### 4a.2 Propose / dispose — the store is the only authority
Two loops now run (continuous background reasoner + turn-boundary committer); they must never fight. Rule:

- The background reasoner **only proposes** — it writes re-ranked agenda, new `AgendaItem`s, and flags into the store. It **never speaks directly** and **never mutates `slot_state` as authoritative truth** (it may *suggest* slot fills; the fast path confirms).
- The fast path **disposes** — at the turn boundary it commits from whatever is currently in the store.

The store stays the single source of truth **and** the synchronization point. "Help navigate the discussion" is realized by *changing what's available to pick*, not by the big model steering speech directly — that is what keeps the two loops coherent.

### 4a.3 Anytime with a guaranteed baseline (staleness handling)
The background plan is always built on a slightly past view of the conversation. Discipline:

- The fast path commits from the **last coherent** proposal and cheaply reconciles the final-utterance delta before speaking — drop any proposed item the rep just resolved ("overtaken by events" check). Divergence is therefore **bidirectional**: not only "did the rep go off-agenda" but "did my plan go stale vs the rep."
- If the rep answers in ~2s and no fresh pass finished, **fall back to tier (a)'s last committed / precomputed agenda.** Tier (a) is the floor that guarantees there is always something good to say; tier (b) is opportunistic improvement on top, **never a dependency**.
- Background reasoning must tolerate **streaming/partial ASR that may be revised**; treat its input as a growing, mutable prefix, not final text.

### 4a.4 AE fast-path tripwire
Because tier (b) runs during the call, adverse-event detection (§14) gains a **mid-call tripwire**: the background reasoner flags a suspected AE within a turn or two and writes it to the store, rather than waiting for post-call writeback. Post-call extraction still re-checks and remains authoritative for the persisted record.

### 4a.5 Cost note — own it on purpose
Continuous large-model inference moves the dominant cost **into** the call and into **peak concurrency** (the end-of-day logging surge), and most speculative passes are **discarded** as the conversation moves on. The §4 "no one is waiting, so slow is free" cost story **no longer covers tier (b)**. This can be the right trade (compute is cheaper than rep churn) but it must be deliberate: make the cadence configurable (`incall_rerank_min_interval_ms`) and allow tier (b) to be **disabled**, degrading gracefully to pure precompute (tiers a + c) via `incall_reasoning_enabled`.

### 4a.6 Testability — simulate speech-time
The text harness (§8.12) has **no dead time**, so it **cannot demonstrate latency hiding** — the core benefit. Add a test mode that injects artificial think-windows (a simulated speech duration per turn) and asserts that a **fresher proposal was available at commit than at turn start**. Without this, the suite can pass while never exercising the central claim. (See §13.)

---

## 5. Tech stack, conventions & rationale

Defaults (swap only with reason):

- **Language:** Python 3.11+. Richest ecosystem for LLM orchestration, graphs, embeddings, fuzzy matching.
- **Models:** Pydantic v2 for all data models.
- **Graph / store:** in-process — a Python object holding dicts (fast lookups) + `networkx` for relational/history traversal. Persistence via JSON snapshot to disk (no external DB in v1).
- **Fuzzy entity resolution:** `rapidfuzz`.
- **Utterance↔slot/agenda matching:** pluggable `Matcher` interface. Default implementation: local sentence-embedding similarity (`sentence-transformers`) with a cosine threshold; a small-LLM classifier is an alternative implementation behind the same interface.
- **LLM provider:** pluggable `LLMClient` interface. Default: Anthropic via the official Python SDK. Two roles, **`large`** (agenda generation, extraction) and **`small`** (real-time phrasing, optional classification). Model IDs come from config/env — do **not** hardcode model strings in logic.
- **Service (optional, Phase 5):** FastAPI for an HTTP/WebSocket interface.
- **Voice adapters:** `ASR` and `TTS` interfaces with mock text implementations for dev/test; real streaming adapters are a later phase.
- **Tests:** `pytest`. **Lint/format:** `ruff` + `black`. **Types:** `mypy` (aim for typed public interfaces).
- **Config:** `pydantic-settings`, env-overridable. Secrets via env only; never commit keys.

Use current stable versions of all libraries; do not pin to versions named here.

**Conventions**
- Every external dependency (LLM, ASR, TTS, embeddings) sits behind an interface in `interfaces.py` with at least one mock implementation, so the whole system runs offline in tests.
- All LLM calls that must return structured data use tool/function-calling or a strict "JSON only" contract, and are validated against a Pydantic model before use; on validation failure, retry once then fail loudly.
- Keep the **fast path cheap**: the dialogue manager must do no LLM reasoning to *select* a question — only matching + ranking lookups. The small model is used only to *phrase* (and may be skipped when an agenda item is already phrased).
- All heavy reasoning lives in the slow path (`agenda_generator`, `extractor`).
- Log structured telemetry for every turn (§8.11).

---

## 6. Repository structure

```
callbot/
  __init__.py
  config.py            # settings (model IDs, thresholds, paths)
  interfaces.py        # ABCs: LLMClient, Matcher, ASR, TTS, StorePersistence,
                       #       GraphStore, GraphRetriever, VectorIndex,
                       #       WorkingSetLoader (§19),
                       #       SessionStore, WorkQueue, EventBus, AESink,
                       #       EmbeddingProvider, SecretsProvider, TenantContext (§17)
  models.py            # Pydantic models (§7)
  store.py             # InMemoryGraphStore (the hub) + snapshot persistence
  resolver.py          # deterministic resolve-after entity resolution
  matcher.py           # default embedding Matcher (+ optional LLM matcher)
  dialogue_manager.py  # real-time turn orchestration (fast path)
  phraser.py           # small-model phrasing of selected agenda item
  agenda_generator.py  # large-model next-visit agenda (slow path)
  extractor.py         # large/small-model transcript -> structured log + enrichment
  compliance.py        # AE detection + medical-claim guardrails
  telemetry.py         # per-turn/call/rep metrics + divergence aggregation
  session.py           # CallSession lifecycle: start / turn / end (ties it together)
  llm/
    anthropic_client.py  # default LLMClient
    mock_client.py       # deterministic mock LLM for tests
  voice/
    asr.py             # ASR interface + MockTextASR
    tts.py             # TTS interface + MockTextTTS
  apps/
    cli.py             # text-mode conversation harness (primary demo)
    service.py         # FastAPI app (Phase 5)
  data/
    seed.py            # seed working set: sample reps, HCPs, products, history
tests/
  unit/ ...
  integration/
    test_two_visit_scenario.py   # the acceptance scenario (§13)
fixtures/
  hcps.json  products.json  history.json
BUILD_SPEC.md
CLAUDE.md
pyproject.toml
README.md
```

---

## 7. Data models (`models.py`)

Use Pydantic. Field lists are the contract; add fields if needed, don't remove these.

- **`Product`**: `id`, `name`, `aliases: list[str]`.
- **`HCP`**: `id`, `name`, `aliases: list[str]`, `specialty`, `tier`, `segment`, `territory_id`.
- **`Rep`**: `id`, `name`, `territory_id`, `hcp_ids: list[str]`, `product_ids: list[str]`.
- **`Commitment`**: `id`, `hcp_id`, `text`, `created_call_id`, `status: open|closed`, `due`.
- **`Objection`**: `id`, `hcp_id`, `text`, `created_call_id`, `status: open|addressed`.
- **`Interaction`** (a logged call): `id`, `hcp_id`, `rep_id`, `date`, `products_discussed: list[str]`, `samples: list[{product_id, qty}]`, `key_points: str`, `objections: list[str]`, `commitments: list[str]`, `sentiment: enum`, `adverse_event_flag: bool`, `raw_transcript: str`.
- **`AgendaItem`**: `id`, `hcp_id`, `target_slot: str`, `phrased_question: str`, `rationale: str`, `priority: float`, `source_facts: list[str]`.
- **`SlotSchema`** / **`SlotState`**: the fields a call must fill and their fill status. Required slots in §10.
- **`CallSession`**: `id`, `hcp_id`, `rep_id`, `slot_state`, `agenda: list[AgendaItem]`, `covered_agenda_ids: set`, `transcript: list[Turn]`, `status`.
- **`Turn`**: `speaker: rep|bot`, `text`, `timestamp`.
- **`TurnTelemetry`**: `session_id`, `turn_index`, `top_match_score: float`, `matched_slot: str|None`, `matched_agenda_id: str|None`, `novel_entities: list[str]`, `question_unanswered: bool`.

---

## 8. Component specifications

### 8.1 `store.py` — InMemoryGraphStore (the hub)
Responsibility: hold the working set and cached agenda in RAM; the single read/write hub.
Interface (illustrative):
- `hydrate(rep_id) -> None` — load this rep's working set (HCPs, products, history) into memory.
- `get_hcp_context(hcp_id) -> HCPContext` — history slice: interactions, open commitments, open objections, product coverage, segment. Used by agenda generator and (lightly) the dialogue manager.
- `get_cached_agenda(hcp_id) -> list[AgendaItem]`
- `set_cached_agenda(hcp_id, items)`
- `add_interaction(interaction)` + enrichment helpers `open_commitment(...)`, `close_commitment(...)`, `add_objection(...)`, `address_objection(...)`.
- `products()` / `hcps_for_rep(rep_id)` — master lists for the resolver.
- `snapshot(path)` / `load(path)` via `StorePersistence` (default JSON). This is the only durability in v1.
Keep dict lookups O(1); use `networkx` only for relational/history traversal.

### 8.2 `resolver.py` — resolve-after
`resolve_mentions(raw_mentions, hcp_id) -> ResolvedEntities`. Match raw strings (product names, person names) to master-list ids using `rapidfuzz` over names+aliases, with a confidence threshold. Unmatched → returned as `novel_entities`. No LLM here.

### 8.3 `matcher.py` — utterance matching (divergence source)
`Matcher.match(utterance, slot_schema, agenda) -> MatchResult{top_score, matched_slot, matched_agenda_id}`. Default: embed the utterance and candidate slot/agenda descriptions, take cosine similarity, threshold it. `top_score` below threshold ⇒ utterance didn't map ⇒ the divergence signal. Must run in milliseconds.

### 8.4 `dialogue_manager.py` — fast path orchestrator
Per turn (`process_turn(session, rep_utterance) -> BotAction`):
1. Call matcher → MatchResult; emit `TurnTelemetry`.
2. Update `slot_state`: extract raw mentions (lightweight, can be matcher/regex/small-LLM-tagger), mark filled slots, mark covered agenda items.
3. **Capture before asking**: if the utterance already filled slots, don't re-ask them.
4. Select next action: pick the highest-priority uncovered `AgendaItem` whose target slot is still open; if all required slots filled → `WRAP_UP`; if utterance is novel/divergent → either escalate to small model inline or defer ("noted — we'll come back") per config.
5. Return the chosen `AgendaItem` (or wrap-up) to the phraser.
No heavy reasoning here. Provide an async `rerank(session)` hook intended to run while the rep is speaking.

### 8.5 `phraser.py` — small-model voice
`phrase(action, hcp_context) -> str`. If the agenda item is already well-phrased, may return it directly. Otherwise call the **small** LLM with a short prompt to render a natural one-sentence question grounded only in supplied context. Must pass through `compliance.guard_output` (§14) before returning. Constrained, short output.

### 8.6 `agenda_generator.py` — slow path, large model
`generate(hcp_context) -> list[AgendaItem]`. Runs at writeback. Reasons over the HCP's history slice and produces a ranked, pre-phrased agenda. See LLM contract §9.1. Output validated against `list[AgendaItem]`. Cold start (no/low history) → fall back to segment/territory template questions.

### 8.7 `extractor.py` — slow path, structuring
`extract(transcript, hcp_id, rep_id) -> Interaction`. Turn the finished transcript into a structured `Interaction` (fill all slots), detect AE (§14), and resolve entities (resolve-after via resolver). Then `session.finalize` (§8.7 caller) enriches the store and triggers `agenda_generator` for the next visit. See contract §9.2.

### 8.8 `compliance.py`
- `detect_adverse_event(text) -> bool` (rules + small-LLM check) → sets `adverse_event_flag` and emits an AE record/route hook.
- `guard_output(text) -> text` — reject/rewrite any bot output that gives medical advice or makes product/efficacy claims; output stays descriptive/reflective only. Fail closed (drop the claimy sentence) rather than emit it.

### 8.9 `llm/` clients
`LLMClient.complete(role: large|small, system, messages, response_model=None) -> parsed`. `anthropic_client.py` is the default; `mock_client.py` returns deterministic canned structures for tests (keyed by an intent label) so integration tests need no network.

### 8.10 `voice/`
`ASR.stream(audio) -> text` and `TTS.speak(text) -> audio`, each with `MockTextASR` (returns typed text) and `MockTextTTS` (prints/returns text). Real streaming adapters with barge-in/VAD and a custom pharma vocabulary are a later phase; design the interfaces now so they slot in.

### 8.11 `telemetry.py`
Record `TurnTelemetry` per turn. Aggregate: per-call (agenda coverage, unmatched-content fraction, required-slot completion), per-rep rolling (agenda hit-rate, unmatched fraction, plus engagement: session length, completion, abandonment). Expose a simple report. **Divergence is reported as a diagnostic; never optimized toward.**

### 8.12 `legacy/tools/cli.py` — text-mode harness (primary demo)
A terminal loop that: hydrates the store for a rep, starts a `CallSession` for a chosen HCP (loading cached agenda), then alternates reading typed rep input and printing the bot's phrased questions, until wrap-up. On end, runs the writeback (extract → enrich → regenerate agenda → snapshot). This is how the entire system is exercised end-to-end without audio.

---

## 9. LLM contracts

For each, specify a system prompt that states the role, the exact input it receives, and a strict output schema (validated). Keep prompts short and rely on the schema.

### 9.1 Agenda generator (large)
- **Input:** one HCP's context — recent interactions (summarized), open commitments, open objections, product-coverage gaps, trend signals, segment.
- **Output:** JSON `list[AgendaItem]`, ranked by `priority` desc, each with `target_slot`, `phrased_question` (natural, one sentence), `rationale`, `source_facts`.
- **Rules:** questions must be grounded in supplied facts (every item cites `source_facts`); never invent history; never include medical advice or product claims; prefer unresolved threads (open commitments/objections) and coverage gaps; if context is thin, emit generic segment-appropriate questions and mark them as such.

### 9.2 Extractor (large; small acceptable if accurate)
- **Input:** full transcript + the slot schema + (for resolution) nothing private beyond names spoken.
- **Output:** JSON matching `Interaction` (raw mentions for products/people, not resolved ids — resolution happens after, deterministically).
- **Rules:** set `adverse_event_flag` true if any adverse event/side effect is described; extract only what was said; do not infer claims.

### 9.3 Phraser (small)
- **Input:** one `AgendaItem` (or wrap-up intent) + minimal HCP context.
- **Output:** one natural spoken-style sentence.
- **Rules:** descriptive/reflective only; no advice/claims; must survive `guard_output`.

---

## 10. Runtime flows

**Required slots (v1):** `hcp` (implicit from session), `products_discussed`, `samples`, `key_points`, `objections`, `commitments_next_steps`, `adverse_event_flag`, `sentiment`.

**Session start:** `store.hydrate(rep)` → create `CallSession(hcp)` → load `get_cached_agenda(hcp)` (cold start → template agenda) → optional warm-up rerank.

**Turn loop (fast path):** read rep utterance (ASR/CLI) → `dialogue_manager.process_turn` → `phraser.phrase` → speak (TTS/CLI) → repeat. Telemetry per turn. `rerank` runs async during rep speech.

**Session end / writeback (slow path, off the loop):** `extractor.extract(transcript)` → `compliance.detect_adverse_event` → resolver resolves mentions → `store.add_interaction` + enrichment (open/close commitments, objections) → `agenda_generator.generate` → `store.set_cached_agenda` → `store.snapshot`. This is what makes the *next* visit sharper.

---

## 11. Configuration (`config.py`)
`large_model_id`, `small_model_id`, `llm_provider`, `match_threshold`, `resolve_threshold`, `required_slots`, `divergence_handling: inline|defer`, `snapshot_path`, `embedding_model`. All env-overridable.

**In-call background reasoning (§4a):** `incall_reasoning_enabled` (bool, default true — false degrades to pure precompute, tiers a+c), `incall_model_id` (defaults to `large_model_id`; must satisfy the think-time inequality §4a.1), `incall_rerank_min_interval_ms` (cadence cap to bound cost, §4a.5), `incall_pass_timeout_ms`.

**Enterprise (§17), all optional with safe in-process defaults:** `session_store` (memory|redis|…), `work_queue` / `event_bus` (inproc|sqs|kafka|…), `store_backend` (memory_snapshot|graphdb|…), `ae_sink` (log|webhook|queue), `tenant_id` / `tenant_config_path`, `llm_timeout_ms`, `llm_max_retries`, `circuit_breaker_threshold`, `per_tenant_max_concurrent_calls`, `per_call_token_budget`. Selecting a non-default binds a different implementation of the matching interface (§17.1) — **no core-logic change.**

**Hot-load / warming (§19.8):** `working_set_loader` (seed|mdm|crm|…), `warm_strategy` (eager|scheduled|lazy; default eager in prod, lazy in dev), `warm_on_startup` (bool), `warm_refresh_cron`, `hot_set_ttl` (evict inactive reps), `rep_affinity_routing` (bool), `cdc_enabled` (incremental freshness).

---

## 12. Build plan (do in order)

**Phase 0 — Scaffolding.** Repo structure (§6), `pyproject.toml`, config, interfaces (ABCs), Pydantic models, `mock_client`, mock ASR/TTS, seed data + fixtures. Tooling: ruff/black/mypy/pytest green on an empty skeleton.

**Phase 1 — Store + resolver + matcher.** Implement `InMemoryGraphStore` with snapshot/load, `resolver`, default embedding `matcher`. Unit tests for each.

**Phase 2 — Conversational core (text mode).** `dialogue_manager` (selection + slot tracking + telemetry), `phraser` (with `mock_client`), `session` lifecycle, `legacy/tools/cli.py`. Outcome: a runnable text conversation that fills slots using a *given* agenda. No real LLM yet.

**Phase 3 — Slow path.** `extractor` + `agenda_generator` + writeback wiring + `compliance`. Now a finished call enriches the store and regenerates the next agenda. Cold-start templates.

**Phase 4 — Real LLM + quality.** Implement `anthropic_client` behind `LLMClient`; wire `large`/`small` roles via config. `telemetry` aggregation + a divergence report. Tune thresholds.

**Phase 5 — Voice + service (optional).** FastAPI WebSocket loop; real streaming ASR/TTS adapters with barge-in, VAD/endpointing, custom pharma vocabulary; stream ASR→small-LLM→TTS. Keep the text harness working.

Each phase ends with its tests passing and a short note in `README.md` on how to run it.

---

## 13. Testing & acceptance

**Unit:** resolver fuzzy matching (incl. aliases + misspellings); matcher scores above/below threshold; store CRUD + snapshot round-trip; schema validation of agenda/extractor outputs; `guard_output` strips a claim sentence.

**Integration — the two-visit scenario** (`test_two_visit_scenario.py`, using `mock_client` so it runs offline):
1. Seed HCP "Dr. Sharma" with **no** prior history.
2. **Visit 1:** run a scripted text conversation. Assert the agenda used is cold-start/generic (no history-derived questions yet). The rep mentions leaving samples and that Dr. Sharma wants comparison data before deciding. Run writeback.
3. Assert the store now holds: an `Interaction`, an open `Commitment` (share comparison data), products discussed, and that a fresh agenda was generated and cached.
4. **Visit 2:** start a new session. Assert the cached agenda now contains at least one **history-derived** item referencing the open commitment (e.g., targets the comparison-data thread) and that it is **not identical** to Visit 1's questions.
5. Have the rep mention a side effect during Visit 2; assert `adverse_event_flag` is set after writeback.
6. **Divergence:** feed an off-agenda utterance; assert telemetry records a low `top_match_score` and `matched_agenda_id is None`, while required slots can still be completed (divergence does not break completion).

**Acceptance (Definition of Done, v1):** Phases 0–4 complete; the integration scenario passes; `ruff`/`black`/`mypy`/`pytest` all green; `README.md` shows how to run `legacy/tools/cli.py` for a live text demo and how to run the suite.

---

## 14. Compliance requirements (functional, not optional)

- **AE detection:** any verbalized adverse event/side effect sets `adverse_event_flag` and emits an AE record via a routing hook (a logged event/callback in v1).
- **No medical/efficacy claims, no advice:** `guard_output` runs on every bot utterance; descriptive/reflective only ("you said…", "they raised…"). Fail closed.
- **Grounded questions only:** agenda items must cite `source_facts`; the generator must not invent history.
- **Auditability:** persist raw transcript, structured interaction, and per-turn telemetry; agenda items keep their `source_facts`.
- Treat HCP/rep data as sensitive: no secrets in code, snapshots stay local in v1.

> Regulatory specifics (pharmacovigilance timelines, consent, data-retention rules) require human sign-off and are out of scope for code; build the hooks, not the policy.

---

## 15. Open decisions & defaults

- **System of record / durable storage:** v1 uses a local JSON snapshot of the store; no external system (no CRM). Design `StorePersistence` as an interface so a durable backend can be added later. **Default: local snapshot.**
- **Small-model hosting:** default to a hosted small model via `LLMClient`; a self-hosted/fine-tuned small model can replace it behind the same interface later. **Default: hosted.**
- **Matcher:** default embedding similarity; LLM-classifier alternative allowed behind the interface. **Default: embeddings.**
- **Divergence handling mid-call:** `inline` vs `defer`. **Default: defer**, surface in writeback.

---

## 16. What "done" looks like

A developer clones the repo, sets a provider key, runs `python -m callbot.legacy.tools.cli`, and has a spoken-style (typed) logging conversation with the assistant. After ending the call, the next conversation with the same HCP asks visibly sharper, history-aware questions. The test suite proves the two-visit "gets sharper with use" behavior, AE flagging, and divergence telemetry — all offline.

---

## 17. Enterprise architecture — modularity, scalability & resiliency

### 17.0 Principle: design for scale, ship the simple impl behind seams
v1 stays **buildable and fully offline** (in-process store, JSON snapshot, mock voice, in-proc queue) — that is what Phases 0–4 validate. Enterprise-readiness is **not** a rewrite; it is achieved by making every cross-tier boundary a **swappable seam (interface)** so a scaled, resilient implementation drops in with zero change to core logic. The rule for all v1 code: **never bake in an assumption that blocks the swap** — no process-local session state that can't be externalized, no synchronous-only writeback, no single-tenant globals, no unbounded calls. The defaults in §15 still hold for v1; this section defines the target-state topology those defaults grow into.

### 17.1 Module boundaries (bounded contexts) → deployable units
The three tiers of §4a are the natural service boundaries:

| Unit | Tier | State | Scales by |
|---|---|---|---|
| **Turn service** | (c) live turn loop | **stateless** | horizontal replicas behind a load balancer |
| **Reasoning workers** | (a) post-call + (b) in-call | stateless workers | autoscale on queue depth |
| **State hub** | the store | durable + hot cache | shard by tenant/territory; read replicas |
| **Compliance/AE sink** | AE + audit | durable, guaranteed delivery | isolated, independently scaled |

Seams (ABCs in `interfaces.py`) that make this possible: existing — `LLMClient`, `Matcher`, `ASR`, `TTS`, `StorePersistence`; **added** — `SessionStore` (externalize live session), `WorkQueue`/`EventBus` (decouple writeback + in-call passes), `AESink` (guaranteed AE routing), `EmbeddingProvider` (in-proc or shared service), `SecretsProvider` (env → KMS/vault), `TenantContext` (tenant-scoped config/data/limits). Each ships an in-process default so the monolith runs unchanged.

### 17.2 Statefulness & the scaling unit
- **The fast path must be stateless.** `CallSession` lives behind `SessionStore`; any turn-service replica can serve the next turn, and a crashed replica loses nothing. v1 default: in-memory `SessionStore`; prod: Redis/equivalent.
- **Working set is a hot, hydrated cache.** The in-process `dict` + `networkx` store is the **v1 implementation of an interface**; at scale it is hydrated per session from a durable graph/KV backend (`store_backend`), shardable by tenant → territory → rep. The cached agenda is just the warm layer (already §4).

### 17.3 Scalability strategy per component
- **Turn service (c):** light CPU/IO → horizontal, stateless. The latency budget (§4a.1) is protected by keeping reasoning off this path.
- **In-call reasoning (b):** LLM throughput + **cost** is the bottleneck (and it runs at peak concurrency — §4a.5). Worker pool autoscaled on queue depth; **per-tenant concurrency caps**, **per-call token budget**, cadence throttle (`incall_rerank_min_interval_ms`). Best-effort: shed load by skipping passes, never by blocking the call.
- **Post-call writeback (a):** bursty at end-of-day. A **durable queue absorbs the surge**; workers drain asynchronously. Latency-tolerant → scale workers, not realtime infra.
- **Matcher/embeddings:** cache embeddings of the static slot/agenda descriptions; batch; optionally a shared `EmbeddingProvider` service.
- **LLM provider:** client-side rate limiter honoring provider quotas; multi-region / multi-provider failover **behind `LLMClient`** — core code never sees it.

### 17.4 Resiliency contract (applies to every cross-service call)
- **Timeouts everywhere** (`llm_timeout_ms`, store, ASR/TTS) — never unbounded.
- **Retries** with exponential backoff + jitter for transient faults; the existing "validate structured output, retry once, then fail loud" (§5) stands for schema faults.
- **Circuit breakers** around the LLM provider: when open, the fast path **degrades to the tier-(a) precomputed agenda (the floor)** and the call continues. This is the resiliency dividend of the anytime + guaranteed-baseline design (§4a.3) — make it explicit, not incidental.
- **Bulkheads:** an in-call reasoning (b) or worker outage is **isolated** from the live turn loop; it must never drop an active call.
- **Graceful degradation ladder:** `full (a+b+c)` → `reasoning down → precompute only (a+c)` → `store unreachable → minimal templated slot-filling (c only)`. At every rung the rep can still **complete the log** — completion never depends on the smart tiers.
- **Graceful shutdown:** drain in-flight calls; never hard-kill an active session.

### 17.5 Durability, delivery & idempotency
- **Writeback is a durable job** (at-least-once) keyed by `call_id` as an **idempotency key** — a retry never double-writes interactions/commitments/objections.
- **Transactional outbox** for AE events and store enrichment so "DB write" and "event publish" cannot diverge.
- **Raw transcript is persisted before writeback begins** — the audit floor (§14); no transcript loss on crash.
- Persistence evolves **behind `StorePersistence`**: v1 JSON snapshot → enterprise append/event log that makes state reconstructable. No caller changes.

### 17.6 Compliance-critical paths get stronger guarantees
- **AE routing (§14, §4a.4):** guaranteed delivery via `AESink`, **fail-closed**, dead-letter queue + alerting on sink failure — **never silently dropped.** Mid-call tripwire (b) and post-call extraction (a) both feed it; post-call is authoritative for the record.
- **Auditability:** immutable, append-only log of raw transcript + structured `Interaction` + per-turn `TurnTelemetry` + agenda `source_facts`.
- **`guard_output` fails closed** at *every* output boundary — including degraded modes (§17.4).

### 17.7 Multi-tenancy & security
- **Tenant isolation** end-to-end (pharma org / region) via `TenantContext`: data partitioning, per-tenant config, model routing, and concurrency/cost caps.
- **PII/PHI:** HCP data and *verbalized patient side effects* are sensitive. Encrypt in transit + at rest (field-level where warranted); secrets via `SecretsProvider` (env in v1 → KMS/vault); **least privilege**; **no PHI in logs or telemetry** — metrics store references/IDs, not raw side-effect text.
- **Data residency / GDPR:** tenant-pinned regions; retention/erasure **hooks** (policy stays human-owned per §14 — build the hooks, not the policy).

### 17.8 Observability & SLOs
- **Distributed tracing:** one trace per call; spans per turn (c) and per reasoning pass (a/b).
- **Ops metrics:** turn-latency p50/p95/p99, time-to-first-audio, in-call **fresh-at-commit %** (does tier (b) actually beat the baseline — the §4a.6 signal in prod), LLM tokens/cost per call, queue depth, error & circuit-breaker rates, writeback lag, AE-route success rate.
- Relationship to §8.11: `telemetry.py` is the **product-metric** layer; this is the **ops-SLO** layer on the same event stream — one pipeline, two consumers.

### 17.9 Build-order impact
Phases 0–4 are unchanged — they prove correctness *behind the seams*, offline. Enterprise concerns become one hardening phase, slotting after voice:

**Phase 6 — Enterprise hardening.** Externalize `SessionStore` + durable `WorkQueue`/`EventBus`; swap `StorePersistence`/`store_backend` to a durable, shardable backend; add timeouts, retries, circuit breakers, bulkheads, and the degradation ladder; AE outbox + DLQ; tracing/metrics/SLOs; multi-tenancy, `SecretsProvider`/KMS, residency hooks. **Acceptance: no change to core component logic — only new seam implementations and config — and the §13 offline suite still passes against the in-process defaults.** That last clause is the proof the architecture stayed modular.

---

## 18. Component model — every component is an interface + a wired implementation

§5 put I/O behind interfaces; §17 added infra seams. This section makes the rule **total**: *every* component — including the algorithmic core (resolver, selection policy, agenda generator, extractor, compliance, in-call reasoner, phraser) — is defined as an **ABC in `interfaces.py`** with one or more interchangeable implementations, selected by config and wired at a single composition root. No component imports a concrete sibling; they depend only on interfaces (dependency inversion).

### 18.1 The full pluggability matrix
Every row is swappable without touching any other component. v1 ships the **default**; alternatives slot in behind the same ABC.

| Component | Interface (ABC) | v1 default | Pluggable alternatives | Selected by |
|---|---|---|---|---|
| LLM | `LLMClient` | `MockClient` (tests) / `AnthropicClient` | OpenAI, Azure, Bedrock, self-hosted | `llm_provider`, `*_model_id` |
| Entity resolution | `ResolverStrategy` | `RapidFuzzResolver` | embedding/LLM/hybrid resolver | `resolver_impl` |
| Utterance matching | `Matcher` | `EmbeddingMatcher` | `LLMClassifierMatcher`, keyword | `matcher_impl` |
| Fast-path selection | `SelectionPolicy` | `PriorityUncoveredSlotPolicy` | learned/bandit, rules | `selection_policy` |
| In-call reasoning | `InCallReasoner` | `LLMReasoner` | `NoopReasoner` (disabled) | `incall_reasoning_enabled`, `incall_model_id` |
| Phrasing | `Phraser` | `LLMPhraser` / `PassthroughPhraser` | template phraser | `phraser_impl` |
| Agenda generation | `AgendaGenerator` | `LLMAgendaGenerator` (+ template cold-start) | template-only, hybrid | `agenda_generator_impl` |
| Extraction | `Extractor` | `LLMExtractor` | small-LLM, rules+LLM | `extractor_impl` |
| Compliance | `ComplianceEngine` (`detect_adverse_event` + `guard_output`) | `RulesPlusLLMCompliance` | rules-only, per-jurisdiction packs | `compliance_impl` |
| Graph store | `GraphStore` | `NetworkxGraphStore` + JSON snapshot | Neo4j, Memgraph, Neptune, ArangoDB | `graph_backend` |
| Graph retrieval | `GraphRetriever` | `DeterministicTraversalRetriever` | embedding+graph hybrid, community-summary (GraphRAG) | `graph_retriever` |
| Vector index | `VectorIndex` | `InMemoryVectorIndex` | pgvector, Qdrant, Neo4j/Neptune native | `vector_index` |
| Working-set source | `WorkingSetLoader` | `SeedLoader` (fixtures) | MDM / CRM / Veeva / warehouse + alignment feed | `working_set_loader` |
| Persistence | `StorePersistence` | JSON snapshot | append/event log, durable backend | `store_backend` |
| Session state | `SessionStore` | `InMemorySessionStore` | Redis | `session_store` |
| Work/eventing | `WorkQueue` / `EventBus` | `InProcQueue` | SQS, Kafka, Celery | `work_queue` / `event_bus` |
| AE routing | `AESink` | `LogAESink` | webhook, queue, safety system | `ae_sink` |
| Embeddings | `EmbeddingProvider` | `LocalSentenceTransformers` | shared service, hosted API | `embedding_provider` |
| ASR / TTS | `ASR` / `TTS` | `MockTextASR` / `MockTextTTS` | streaming vendor adapters | `asr_impl` / `tts_impl` |
| Telemetry | `TelemetrySink` | in-memory / stdout | OpenTelemetry, Prometheus, Kafka | `telemetry_sink` |
| Secrets | `SecretsProvider` | `EnvSecrets` | Vault / KMS | `secrets_provider` |
| Tenant | `TenantContext` | `SingleTenant` | multi-tenant resolver | `tenant_*` |

### 18.2 Wiring: registry + composition root (the "pluggable" mechanism)
Pluggability needs more than ABCs — it needs **one place that turns config into objects**:

- **Registry** (`registry.py`): a `name → class` map per interface. Implementations self-register (decorator `@register("rapidfuzz", ResolverStrategy)`), so adding a variant is *additive* — no edit to existing code (open/closed).
- **Composition root** (`container.py` / `bootstrap.py`): the **only** module that names concrete classes. It reads `config`, looks each choice up in the registry, instantiates it (resolving its own dependencies), and assembles the graph. `legacy/tools/cli.py` and `apps/service.py` call it once at startup; tests call it with a test config to get all-mock wiring.
- **Constructor injection only:** every component receives its collaborators as constructor args typed to the ABC. No component imports a concrete dependency, reaches for a global, or news-up a sibling. This is precisely what makes each row independently swappable *and* trivially mockable in unit tests.
- **Optional external plugins:** the registry may also load Python entry-points, so a customer can ship, e.g., their own `AESink` or jurisdiction-specific `ComplianceEngine` as a separate pip package — discovered at startup, zero core changes.

### 18.3 Repo additions
```
callbot/
  registry.py          # name -> implementation map per interface (+ @register)
  container.py         # composition root: config -> wired components
```
Group multi-variant components into packages so impls live beside their interface, e.g. `resolver/{base.py,rapidfuzz.py,llm.py}`, `matcher/{base.py,embedding.py,llm.py}`, `compliance/{base.py,rules_llm.py}`, `agenda/{base.py,llm.py,template.py}`. The ABC stays in `interfaces.py` (or `*/base.py`); concretes register themselves.

### 18.4 Test that modularity holds (add to §13)
- **Swap test:** run the §13 two-visit scenario twice — once with default wiring, once with an alternate impl swapped in for at least one algorithmic component (e.g. `SelectionPolicy` or `Matcher`) — and assert the scenario still passes. Proves a component is replaceable without touching others.
- **Isolation test:** every component is constructed in a unit test with *only mock collaborators* (no real LLM/IO). If a component can't be built from mocks, it has a hidden concrete dependency — fix it, don't mock around it.
- **Composition-root test:** `container.build(test_config)` returns a fully-wired system with all-mock implementations and no network.

---

## 19. The graph solution — model, GraphRAG retrieval & backends

The store is the hub (§4), and its graph nature is what makes the "relevant / it-remembered" goal (§1.1) achievable: good next-visit questions come from *traversing connected history* (open commitments, recurring objection themes, product-coverage gaps), not from row lookups. This section pins down the graph model, splits it into clean pluggable interfaces, and scopes "GraphRAG" honestly.

### 19.0 Honest scope of "GraphRAG"
"GraphRAG" in §4 is aspirational shorthand. Be precise about what v1 actually is and what is an upgrade path:
- **v1 = a property graph + deterministic traversal retrieval.** The agenda generator's context is assembled by *fixed graph queries* (this HCP's open commitments, recent interactions, coverage gaps, segment peers). This is genuine graph-grounded retrieval — but it is *not* embedding-over-graph or community summarization.
- **Upgrades, behind the same `GraphRetriever` interface:** (1) **embedding+graph hybrid** — vector search to find relevant nodes, then graph expansion; (2) **community-summary GraphRAG** (Microsoft-style) — precomputed thematic summaries per HCP/segment/territory for cross-entity insight. These are the flywheel/insight layer (ties to the cross-HCP learning gap noted earlier). Do **not** build them in v1; design the seam so they slot in.

### 19.1 Graph model
- **Nodes:** `Rep`, `HCP`, `Product`, `Interaction`, `Commitment`, `Objection`, `Territory`, and (upgrade) `Theme/Topic`.
- **Edges:** `Rep —covers→ HCP`, `Rep —carries→ Product`, `HCP —in→ Territory`, `Interaction —with→ HCP`, `Interaction —discussed→ Product`, `Interaction —raised→ Objection`, `Interaction —made→ Commitment`, `Product —competes/relates→ Product`, (upgrade) `Interaction —about→ Theme`.
- The graph is what powers the relevance queries; dicts remain the O(1) id-lookup layer over the same nodes (§4: "cache is not separate from the graph").

### 19.2 Two interfaces, not one
Split storage from retrieval so each scales and swaps independently:
- **`GraphStore`** — CRUD + bounded traversal: `upsert_node/edge`, `neighbors(node, edge_type, depth)`, `get_hcp_context(hcp_id)`, plus the §8.1 enrichment helpers (`open_commitment`, `add_objection`, …). Pure structure; no LLM.
- **`GraphRetriever`** — RAG context assembly: `retrieve(hcp_id, intent|slot) -> RetrievedContext` (the subgraph + summaries fed to the agenda generator/in-call reasoner). v1 default `DeterministicTraversalRetriever` calls `GraphStore` with fixed queries. The retrieval *strategy* is where embeddings/community-summaries plug in later — without touching `GraphStore` or the generator.

### 19.3 No backend leakage (the rule that makes the graph swappable)
**No component imports `networkx` or any backend driver.** Every graph access goes through `GraphStore`/`GraphRetriever`. `networkx` is an *implementation detail* of `NetworkxGraphStore`, exactly as Neo4j/Cypher would be of `Neo4jGraphStore`. If a component reaches into `networkx` directly, swapping backends breaks it — that's the one mistake §13's swap test (§18.4) must catch for the graph.

### 19.4 Scale: per-rep working-set hydration is the key insight
You **never load the company graph** — only each rep's **working subgraph** (their panel of HCPs/accounts ~100s, products carried, recent history) lives in the in-memory `GraphStore`. Because speed is vital, that subgraph is **pre-warmed proactively, not hydrated lazily at session start** (§19.8): it is resident in RAM *before* the rep places a call, so session start and every turn read from already-loaded memory. This bounds live memory to one rep's panel regardless of total graph size and keeps fast-path traversals millisecond-cheap.
- **Durable full graph** (all reps/tenants) lives in the graph backend; the in-memory store is a hydrated **hot cache**.
- **Sharding:** tenant → territory → rep. Cross-territory edges are rare; co-prescribing/competitor edges that cross can live in the durable backend and be pulled on demand.
- **Writeback** updates both the hot working set and (async, via the §17 queue) the durable backend.

### 19.5 Vector index
Embeddings (for the `Matcher` and for hybrid `GraphRetriever`) sit behind a `VectorIndex` interface, fed by `EmbeddingProvider`. v1 default is in-memory; at scale it's pgvector/Qdrant or the graph DB's native vector index (Neo4j/Neptune), so vectors and graph can co-locate. Kept separate from `GraphStore` so either can be swapped alone.

### 19.6 Consistency & resiliency
- **Eventual consistency is fine:** a rep largely owns their HCPs, so write conflicts are rare; the writeback queue + `call_id` idempotency (§17.5) handle ordering/retries.
- **Degradation (ties §17.4):** if the durable backend is unreachable, the live call runs entirely on the **already-hydrated working set**; writeback is queued for later. The JSON **snapshot** remains the v1 durability + crash-recovery floor — load it to reconstruct the working set.
- **Schema/versioning:** node/edge types carry a schema version so the graph can migrate as `Theme` and richer edges are added, without breaking older snapshots.

### 19.7 Build-order note
v1 (Phases 1–4): `NetworkxGraphStore` + `DeterministicTraversalRetriever` + `InMemoryVectorIndex`, JSON snapshot — exactly the offline, testable system already specified, now behind the right seams. Enterprise (Phase 6, §17.9): swap to a durable graph backend + native vector index; add hybrid/community-summary retrievers. **No change to the agenda generator, dialogue manager, or any consumer — they only ever saw `GraphStore`/`GraphRetriever`.**

### 19.8 Hot-load / pre-warmed in-memory graph (the data-tier speed strategy)
Speed is vital, so the data tier follows one rule: **the hot path reads in-process RAM only — never a network hop per traversal.** The durable graph backend (§19.4) is the cold source of record; the in-memory `GraphStore` is a **pre-warmed hot serving layer** for the field force and their accounts. This is the data-tier twin of §4a: §4a hides *compute* latency behind speech; hot-load removes *data-access* latency from the turn loop entirely.

**Warm proactively, don't hydrate lazily.** Lazy hydration on session start pays the load cost on the rep's first turn — exactly when latency is most visible. Instead, each active rep's working subgraph is resident *before* they place a call.

**What is warmed — the working set, defined by alignment.** Pharma-commercial reality: a rep's reachable universe is set by **alignment / call-plan** (rep → territory → accounts → HCPs). So warming loads, per rep: aligned **accounts (HCOs)** + their **HCPs** and affiliations, **products carried**, and **recent history** (interactions, open commitments/objections) + the cached agenda. "Account data" = the HCO/account master plus alignment, not just individual HCPs.

**`WorkingSetLoader` interface** sources this from the system of record — v1 `SeedLoader` (fixtures); enterprise: MDM / CRM / Veeva / data warehouse + the alignment feed. Pluggable like everything else (§18).

**Warming triggers (config `warm_strategy`):**
- **Node/shard startup** — bulk-load the working sets of all reps assigned to that node.
- **Scheduled refresh** (`warm_refresh_cron`) — e.g. nightly per region/time-zone, so the day starts warm.
- **On rep login / shift start** — warm that rep's panel if not already hot.
- **Continuous CDC** (`cdc_enabled`) — an event/change stream from the SoR keeps the hot graph fresh incrementally (alignment changes, new HCPs) without a full reload.

**Affinity routing.** A rep's calls route to the node holding their hot subgraph (consistent hashing / session affinity by `rep_id`). This is what lets the graph stay **in-process** (no remote graph call on the hot path) while the whole field force is large — each node holds only its assigned reps' panels.

**Memory bounding & eviction.** The hot set = currently-active reps (shift/time-zone aware); `hot_set_ttl` + LRU evict inactive reps. Size each node to its assigned reps' panels — bounded and predictable (§19.4).

**Freshness vs speed.** Define staleness tolerance per data type: alignment/account master changes slowly (refresh nightly); commitments/objections change per call (writeback updates the hot copy **immediately**, durable backend async via the §17 queue). CDC covers in-between updates.

**Resiliency floor.** If a rep's set isn't warm yet (cold node, brand-new alignment, eviction), fall back to **lazy on-demand hydration** for the needed HCP — warm cache is an optimization, lazy hydration is the floor, both behind `GraphStore.hydrate`. This is a rung on the §17.4 degradation ladder, not a failure.
