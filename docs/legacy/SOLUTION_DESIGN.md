# Field Call-Logging Voice Assistant — Solution Design

> This describes the first ("legacy") core. The product now runs the debrief core: see
> **`docs/postcall/DEBRIEF_SOLUTION_DESIGN.md`**.

## 1. Problem definition

**Technical solution requirement.** Build the engine behind a voice-first, conversational
**call-logging assistant**: it must turn a rep's spoken post-visit debrief into a **structured,
compliant record in real time** — extracting products, samples, access/formulary barriers,
objections, commitments, adverse events, and account insights from natural speech, while
surfacing relevant account context in the moment (no form-filling). The product and business
case are taken as given and are out of scope here; this document specifies and justifies the
**engineering solution**, which must hold three properties *simultaneously*: **conversational
low latency**, **genuine in-the-moment usefulness** (account memory, not mere transcription),
and **safety in a regulated domain**.

**Why this is a hard engineering problem (not just a form or a transcriber):**

1. **Latency is product-critical.** If the assistant feels slow, reps won't use it. Turn
   responses must feel conversational, not like waiting on a form to submit.
2. **It must be genuinely useful, not just a transcriber.** The value is in *remembering*
   the account — surfacing the right barrier/insight at the right moment, without derailing
   the rep or repeating itself.
3. **Open-world language.** Reps speak naturally and off-script (traffic, brand mentions,
   patient symptoms, access jargon). Brittle keyword rules misfire; the system must
   *comprehend*.
4. **Regulated domain.** AE signals must be captured with high recall (fail-open to a human
   queue); the bot must never give medical advice or fabricate clinical/efficacy claims.
5. **Scale & data gravity.** Each rep has a large, account-specific knowledge graph
   (HCPs, accounts, products, barriers, insights). That context must be instantly available
   at call time across thousands of reps.

**In scope (this prototype):** the reasoning + dialogue + data engine — turn handling,
comprehension, context surfacing, structured extraction, compliance, and the account graph.
**Out of scope (next phase):** telephony/ASR/TTS speech pipeline, downstream write-back
integration (how the structured record lands — data warehouse, EAI/iPaaS, or CRM — is
integration-specific), production auth/SLOs.

---

## 2. Goals

- Conversational latency on every turn.
- Reliably capture the structured call record — products, samples, access/formulary
  **barriers**, objections, commitments, **adverse events**, and account **insights**.
- Surface relevant account context (barriers / insights) in-flow, without repetition.
- Comprehend natural speech (not keyword scripts).
- Provider-agnostic, model-portable, pluggable.

---

## 3. Solution overview — the two-speed architecture

The core insight: **separate what must be instant from what can think.** Conversational
latency and deep reasoning pull in opposite directions, so we never make one model do both.
The system runs at two speeds:

- a **fast path** that executes on *every* turn inside a tight latency budget — comprehend →
  decide → phrase — using small models and a deterministic policy; and
- **slow / background lanes** that reason during the natural gap between turns (the rep is
  talking) and at call boundaries, and **never block a turn** — their results are folded in
  opportunistically when ready, and the turn proceeds without them if not.

The graph (§4) sits underneath both, supplying account context to the fast path on every turn
and to the background lanes as they reason.

**Core solution architecture**

```mermaid
flowchart TB
  REP(["Rep — spoken debrief<br/>ASR / TTS = next phase"])

  subgraph FAST["FAST PATH · every turn · low latency"]
    direction LR
    C["① Comprehend<br/>gpt-4.1-nano → turn INTENT<br/>(regex = AE/off-domain safety only)"]
    D{"② Decide<br/>phase × intent state machine<br/>deterministic · no new LLM"}
    P["③ Phrase<br/>gpt-4.1-mini · streamed<br/>(speculated ∥ ① — off the blocking path)"]
    GD["compliance<br/>output guard"]
    C --> D --> P --> GD
  end

  subgraph BG["BACKGROUND LANES · off the latency path"]
    R4A["§4a in-call reasoning<br/>gpt-4.1-mini"]
    ROLL["rolling extraction<br/>gpt-4.1-mini"]
  end

  subgraph SLOW["ONCE PER CALL · slow / post-call"]
    AG["agenda generation<br/>gpt-5 · cached"]
    WB["end-of-call write-back<br/>gpt-5"]
  end

  subgraph GL["In-memory GraphRAG · hot cache"]
    GRAPH[("Per-rep account graph<br/>HCP → account → barriers / insights<br/>+ history · constant-time indexes")]
    WARM["GraphWarmer<br/>LRU+TTL · affinity routing · lazy-warm"]
  end

  AEQ["AE safety queue · fail-open"]
  SINK[("Downstream sink<br/>warehouse / EAI / CRM")]

  REP -->|utterance| C
  GD -->|reply / SSE| REP

  WARM --- GRAPH
  GRAPH -. context .-> D
  GRAPH -. context .-> R4A
  AG ==> GRAPH

  D -. between turns .-> R4A
  P -. transcript · every N turns .-> ROLL
  R4A -. propose · next turn .-> D
  ROLL -. refresh slots + agenda .-> D

  D -->|AE detected| AEQ
  WB ==> SINK
  WB ==> GRAPH
```

The same system, viewed by **latency band** — each band sized to a different budget:

```
ON THE TURN  — must be instant (target ≈ 1 s; ~0.9 s wall on common turns)
   rep ─▶ (ASR*) ─▶ ① COMPREHEND ─▶ ② DECIDE ─────────▶ ③ PHRASE ─▶ (TTS*) ─▶ reply
                     gpt-4.1-nano     phase × intent       gpt-4.1-mini
                     → turn intent    no new LLM (rules)   stream ~0.5 s to 1st token
                          ╎              │ reads               ▲ speculative phrasing runs
                          ╎              └─ in-memory graph ────┘   ∥ ①, reused when routes match
                          └─ classifier OFF the blocking path (overlapped with ③) ─┘

BETWEEN TURNS — background, hidden in the human gap (never blocks a turn)
   §4a in-call reasoning   gpt-4.1-mini   "surface barrier X / wrap up?"  ─▶ used next turn
   rolling extraction      gpt-4.1-mini   re-extract transcript          ─▶ refresh slots + agenda

ONCE PER CALL — slow path (cached / post-call)
   agenda generation       gpt-5          grounded opening questions (at call start, cached)
   end-of-call write-back  gpt-5          final structured commit ─▶ downstream sink + graph + snapshot

(* ASR / TTS = next-phase speech layer; today the engine is validated on text in / out)
```

**Anatomy of one turn (the fast path).** Every turn runs the same three steps inside the
latency budget:

1. **Comprehend** — a small classifier (gpt-4.1-nano) reads the utterance *in context* and
   returns a *structured* judgment: a closed **turn intent** (`provide_info | affirm |
   decline_more | end_call | question | confusion | correction | off_domain`), plus a *patient*
   adverse event vs. an *HCP's* tolerability concern, objection/barrier, and which record fields
   it filled. **Comprehension drives routing — not regex.** Short replies are read relative to
   the bot's last line (a "no" answering "any barriers?" is *"no barriers"*, not a wrap). A
   regex layer survives only as a **fail-open safety backstop** for AEs and off-domain drift.
2. **Decide** — an explicit **conversation-phase state machine** (`GREETING → IDENTIFY →
   CAPTURE → WRAP → CLOSED`) × the turn intent maps to exactly one action: `ASK`, `ACKNOWLEDGE`,
   `ACK_CONCERN`, `SURFACE`, `AE_ACK`, `DECLINE`, `RECAP`, or `WRAP_UP`. This dispatch is
   **deterministic and adds no model call** — instant and auditable. Because each phase defines
   its *legal* actions, whole failure classes are impossible by construction (the "anything
   else?" loop, post-wrap agenda bleed, a fabricated barrier when the rep is merely confused).
3. **Phrase** — a small model (gpt-4.1-mini) renders that one action as a natural sentence and
   **streams** it token-by-token; the text passes a compliance output-guard before it reaches
   the client/TTS.

The policy never invents content — comprehension reads intent, the phase machine selects an
action, the small model only *words* it. That separation is what keeps the hot path fast,
predictable, and safe.

**The conversation, by phase.** The bot **initiates** the call (greets the rep *by name* from
the warmed graph). IDENTIFY confirms **who** (HCP + account) first; the **product is never
asked — it's derived silently from the graph** (HCP `disease_group` → product). CAPTURE then
walks a **product-specific debrief checklist** — a per-brand *query graph* of the topics a rep
would cover for that product (e.g. INLEXZO → eligible patients / barriers / insertion
scheduling; a psoriasis biologic → step-edits / injection training — *insertion is asked for
one, never the other*), preceded by **cross-visit continuity** items ("last time you said you'd
send the dossier — any update?"). Topics are framed as **debrief prompts** ("did this come up?"),
never the raw clinical question. **Coverage is an LLM judgment, never hard-coded skip rules**:
the phraser (on-path) and §4a (off-path) decide which topics are genuinely covered — so a topic
is skipped once answered but legitimately re-opens for a *different patient*.

**Latency — the classifier off the blocking path (speculation).** The nano comprehension call
is the dominant on-path cost (~1 s). Rather than sit *in front of* phrasing, every turn phrases
an **LLM-free phase-default action in parallel** with the real classifier; when the real route
matches (the common CAPTURE case), the speculative phrasing is reused → wall-clock ~0.9 s
(≈ classifier time, phrasing overlapped) instead of classifier + phrasing. Divergence safely
re-phrases — never wrong, never slower than the sync baseline — and any error falls back to the
synchronous path. Phrasing also always degrades to an instant deterministic line if the live
model stalls.

**Slow lanes (think in the background, never block a turn):**
- **§4a in-call reasoning** — a larger model reasons about the conversation *during the
  gap* and proposes high-value moves (e.g., surface a specific account barrier). Validated
  against current state and only used if still relevant.
- **Rolling extraction** — periodically re-derives the authoritative structured log from the
  transcript *during* the call (fast model), so the agenda/thread stays correct mid-call and
  the live slot state is accurate before the call ends.
- **End-of-call write-back** — emits the final structured interaction to a **pluggable
  downstream sink** (e.g. data warehouse, EAI/iPaaS, or CRM — integration-specific) and
  folds it back into the account graph.

**In-memory GraphRAG.** Each rep's account knowledge (HCPs → accounts → barriers/insights →
products) lives in an in-memory graph, **pre-warmed** ("hot-loaded") so context retrieval at
call time is sub-millisecond, with lazy-warm fallback for cold reps. Mechanics in §4.

### Lane mechanics — concurrency, snapshots & consistency

The fast path is **synchronous and single-threaded per turn**; the background lanes run on a
small thread pool, coordinated by a **propose / dispose** pattern keyed by session:

- **Schedule (end of turn N).** After replying, the manager submits the background work — a
  §4a proposal, and every *N* turns a rolling extraction — against a **deep-copied snapshot**
  of the session, so a worker can never race or mutate live state.
- **Consume (start of turn N+1).** The manager checks the future **non-blocking** (`done()`):
  if a result is ready it's folded in; if not, the turn proceeds without it. Nothing on the
  hot path ever waits on a background lane.
- **Consistency by construction.** Two invariants make stale background results *safe*:
  - **Monotonic merges** — rolling extraction only ever *fills* slots / marks agenda items
    covered, never the reverse, so an out-of-date result can't un-capture newer fast-path state.
  - **Relevance gating** — a §4a proposal (computed from the *prior* turn) is applied only if
    it still matches what the rep just said; otherwise it is discarded. No stale pivots.
- **Failure isolation.** A background timeout or error is swallowed; the deterministic fast
  path is the floor, so the call continues uninterrupted.

This is the core of being fast *and* smart: the intelligence is **eventually-consistent and
best-effort**, layered over a deterministic core that is always correct on its own.

### Why a different model per lane

The guiding principle: **size each model to its lane's latency budget and quality bar — not
to the system's worst case.** The flagship model runs only where it's cheap to (once per
call, cached); the per-turn hot path uses the smallest models that clear the bar; and the
single most latency- and compliance-critical step — *deciding what to do* — uses **no model
at all**.

| Lane / job | Runs | Model | Why this size |
|---|---|---|---|
| **Decide** (dialogue policy) | every turn | **none** — rules + graph | the latency- and compliance-critical step is deterministic and auditable: nothing to wait on, nothing to drift |
| **Comprehend** (classify) | every turn, blocking | **gpt-4.1-nano** | smallest/fastest that classifies reliably; precision isn't critical because a regex backstop fail-opens AE / off-domain |
| **Phrase** (reply) | every turn, streamed | **gpt-4.1-mini** | user-facing quality — nano measurably dropped SURFACE bridges and reused sentence skeletons; mini reads natural and varied |
| §4a in-call reasoning | between turns (bg) | **gpt-4.1-mini** | strong enough to reason over graph context, cheap/fast enough to finish *inside* the inter-turn gap |
| Rolling (in-call) extraction | every N turns, during the call (bg) | **gpt-4.1-mini** | runs *while the call is live*, so it must be fast; mini gives reliable JSON fidelity cheaply |
| Agenda generation | once per call (cached) | **gpt-5** | can afford the strongest/slowest model *because* it's rare and off the hot path — a well-grounded plan compounds across the whole call |
| End-of-call write-back | once per call, *post-call* | **gpt-5** | **no latency constraint** (the call is over) → use the strongest model for max extraction fidelity; its own role, split from the in-call rolling lane above |

Every lane is provider-agnostic via `.env` (`Settings.provider_for/model_for`), so any lane
can be swapped or escalated independently — e.g. move phrasing to a different vendor, or run
the classifier in parallel to take it off the blocking path (§6). The flagship's cost lands
once per call; the hot path stays cheap and fast on every turn.

### Worked example — one short call through the lanes

A six-turn call. Rep *Maria* just saw *Dr. Lee*; the account carries one known barrier —
*"Darzalex needs P&T committee review (Q3)."* Each row shows the fast path (comprehend →
decide → phrase); the right column shows which background lane fires in the gap.

| Rep says | Fast path → bot reply | Lane at work |
|---|---|---|
| "Hi, just wrapped up with Dr. Lee." | comprehend: opener → **decide:** `ASK` → *"Hey Maria — how did the visit go?"* | fast path only |
| "We spent a lot of time on Darzalex." | §4a (computed in the prior gap) proposes raising the P&T barrier → `SURFACE` → *"Nice — any movement on the Darzalex P&T review due in Q3?"* | **§4a in-call reasoning** |
| "I left 6 samples." | comprehend: samples = 6 → `ACKNOWLEDGE` → *"Got it — 6 Darzalex samples noted. Anything else?"* | **rolling extraction** refreshes slots in the background |
| "A patient had a rash after the first dose." | comprehend: **patient AE** → `AE_ACK` → *"Thanks — I've flagged that rash for the safety team."* | **AE routed** to the safety queue (fail-open) |
| "Traffic was brutal getting there." | comprehend: off-domain → `DECLINE` → *"Sounds rough! Let's stick to the visit — anything else?"* | fast path only |
| "That's it, good visit." | comprehend: positive, done → `WRAP_UP` → *"All logged — that covers it."* | — |

When the call ends, the **write-back lane** (gpt-5, post-call) reads the whole transcript and
commits one structured record:

```json
{
  "products_discussed": ["Darzalex"],
  "samples": [{ "product": "Darzalex", "qty": 6 }],
  "adverse_event_flag": true,
  "sentiment": "positive",
  "key_points": "Darzalex discussed; 6 samples left; patient rash after first dose (flagged to safety); P&T Q3 review surfaced.",
  "objections": [],
  "commitments": []
}
```

That record is emitted to the downstream sink **and folded back into the graph** — so Dr. Lee's
*next* agenda already knows about the open P&T review and the flagged adverse event. Every lane
showed up in six turns: the fast path on every turn, §4a surfacing the barrier (turn 2), rolling
extraction keeping slots authoritative (turn 3), AE routing (turn 4), and write-back at the end.

### Interfaces (how it plugs in)

- **Upstream (data in).** Account data loads through a pluggable `WorkingSetLoader` into the
  per-rep graph (§4) — a new org/dataset is a new loader, not an engine change.
- **Rep-facing (the turn loop).** Today an **HTTP API** (FastAPI) exposes the full pipeline —
  `start call → per-turn (JSON or SSE token streaming) → end call` — so the engine can be
  driven and validated end-to-end *now*, before the voice layer exists. Tomorrow the same
  turn interface sits behind ASR/TTS. The SSE stream emits **compliance-guarded whole
  sentences** (not raw tokens), so a stripped medical-claim sentence never reaches the
  client/TTS — token-streamed from the model, sentence-streamed to the client.
- **Downstream (data out).** The end-of-call structured record is emitted to a **pluggable
  sink** (data warehouse / EAI/iPaaS / CRM — integration-specific) and folded back into the
  graph.

---

## 4. Account knowledge graph (in-memory GraphRAG)

The "useful / it remembers" half of the product is powered by a **graph**, not flat-document
vector search. Each rep's commercial world is modeled as a typed graph and kept **in memory**
for call-time speed.

**Graph model & indexes.** A **typed directed graph**: nodes are *Reps, HCPs, Accounts,
Products/Brands, Barriers, Insights*, plus per-rep history (*Interactions, Commitments,
Objections*); edges are typed relations (`rep —carries→ product`, `hcp —at→ account`,
`account —has→ barrier/insight`, `hcp —has→ interaction/commitment/objection`). It is held in
a `networkx` DiGraph alongside **O(1) `id → node` dictionaries and per-relation adjacency**,
so node lookups and one-hop traversals are constant-time — no query planner, no scan.

**Retrieval is a bounded traversal, not a search.** `get_hcp_context(hcp)` walks one-to-two
hops — HCP → account → {barriers, insights}, and HCP → {recent interactions, open commitments,
objections} — and returns a typed `HCPContext`. Cost is **O(neighbors)**; the result is the
*exact* connected subgraph with **provenance** (which fact came from which node). There is no
embedding step, no approximate-nearest-neighbor index, and no similarity threshold to tune.

**Why a graph (vs. vector RAG).** Pharma commercial context is inherently *relational* — an
HCP sits under accounts, barriers/insights attach to accounts, products are carried by reps.
A graph traversal returns exactly those connected facts, **deterministically and explainably**,
with no embedding drift and no recall/precision knob. Vector RAG would flatten this relational
structure into chunks, retrieve by fuzzy similarity, and lose the *which-fact-from-where*
provenance — unacceptable when the retrieved context is used to ground **compliant** prompts
and an auditor must trace every surfaced claim (§9). Structure, not similarity guesswork.

**Loading different datasets (pluggable).** Data ingestion sits behind a `WorkingSetLoader`
interface (registry pattern). Two loaders ship today — a small `seed` demo panel and a
synthetic **J&J** dataset (Darzalex/Tremfya/Tecvayli/Talvey/Carvykti, real OS/IS role
taxonomy, accounts with barriers & insights) — selectable via one `.env` setting. Onboarding
a new customer, brand portfolio, or upstream data source is **a new loader, not an engine
change**; `build_org_graph()` / `working_set_for(rep)` assemble per-rep working sets.

**Hot cache & warming (the speed substrate).** Speed *is* the product, so the graph is
**resident in memory**, not fetched per call. A `GraphWarmer` keeps a per-rep store cache with
four properties:

- **Working-set scoping** — each rep gets only their own subgraph (`working_set_for(rep)`:
  their accounts, HCPs, products, history), so a rep's footprint is small (hundreds of nodes,
  KBs–low-MBs) and many thousands of reps fit per node.
- **Bounded eviction** — **LRU + TTL** (`max_hot_reps`, `hot_set_ttl_seconds`) keeps resident
  memory flat under churn.
- **Affinity routing** — a consistent hash over `rep_id` (`node_id` / `num_nodes`) **pins a
  rep to a node**, so their hot graph is reused across calls (cache locality) with no
  cross-node fetch and no duplicated working sets.
- **Lazy-warm floor** — a cache miss (cold rep, failover, scale-out) **builds the working set
  on demand** rather than failing. Warming is an optimization, never a hard dependency.

Net effect: **sub-millisecond, in-process context retrieval at call time**, with memory and
placement that scale horizontally by node count.

**How the graph is used contextually (the closed loop):**
1. **Agenda grounding (slow path).** At call start the agenda is generated from the HCP's
   graph context (open commitments, prior objections, account barriers/insights, recent
   visits) — questions are grounded in real account facts, not generic.
2. **Entity-triggered surfacing (fast path).** When the rep mentions a carried brand or an
   access topic, the surfacer walks HCP → account → barriers/insights and raises the most
   relevant *un-raised* barrier in-flow — bridged to what the rep said, never repeated.
3. **§4a in-call reasoning (background).** The reasoner reads the same graph context to
   propose the next high-value move (surface a specific named barrier, or wrap up) during
   the inter-turn gap.
4. **Write-back enriches the graph.** End-of-call extraction adds the interaction, opens
   commitments, and records objections **back into the graph** — so the *next* visit's
   agenda and surfacing are smarter.

```
account graph (HCP→account→barriers/insights, history)
   │  retrieve — traverse typed edges, O(neighbors)
   ▼
agenda grounding · entity-triggered surfacing · §4a reasoning
   │  conversation
   ▼
end-of-call write-back ──enriches──▶ account graph   (closed-loop memory across visits)
```

That loop — graph → ground/surface/reason → write-back → graph — is what makes the assistant
*remember* across visits rather than merely transcribe one.

## 5. Key design decisions & trade-offs

| Decision | Why | Trade-off |
|---|---|---|
| **Two-speed (fast deterministic path + background LLM lanes)** | Latency and "intelligence" pull in opposite directions; separating them gets both | More moving parts; background results can be stale (handled: relevance-gated, monotonic merges) |
| **Phase × intent state machine (not a regex/elif policy)** | Routing by an explicit phase + LLM intent makes failure classes (loop, agenda bleed, fabricated concern) impossible by construction; ended the "add-a-regex" whack-a-mole | The routing core depends on the classifier intent being right (mitigated: context-aware prompt + safety backstops) |
| **Comprehension model over keyword rules; intent drives routing** | Open-world speech; rules misfire ("headaches" missed, "side-effect profile" false-fires). Short replies read *in context* ("no" to "any barriers?" = none, not a wrap) | An LLM call per turn on the hot path (~0.9 s) — mitigated by speculation, see §6 |
| **Speculative phrasing (classifier off the blocking path)** | The nano call dominates on-path latency; overlap it with phrasing instead of stacking | Speculation diverges on control/store-bound turns → re-phrase (safe; never wrong/slower) |
| **Product-specific query graph + silent product derivation** | What to debrief differs by product (insertion for INLEXZO, step-edit for a biologic); the graph already maps HCP→product, so don't ask | Curated per-brand follow-up sets to maintain; coarse `disease_group` match can return several heme brands |
| **Coverage as LLM judgment, never hard-coded skip rules** | "Already covered?" needs common sense (a topic re-opens for patient #2) — rules can't tell | Coverage depends on the model; off-path §4a + on-path phraser both contribute |
| **Regex as fail-open *backstop*, not primary** | Safety: AE/off-domain must not be silently missed if the model errs | Occasional over-capture (e.g., HCP tolerability concern routed to AE queue — by design; human triages) |
| **Right-sized model per job** | Cost/latency: don't pay flagship prices for phrasing/classification | More config surface (mitigated: one `.env`, provider-agnostic) |
| **Provider-agnostic + pluggable (registry/composition root)** | Avoid vendor lock-in; swap models without code changes | Thin abstraction layer to maintain |
| **In-memory graph, pre-warmed** | Sub-ms context at call time; speed is the product | Memory footprint per hot rep; needs warming/eviction strategy (built: LRU+TTL) |
| **No-fabrication guardrail** | Regulated domain; never invent clinical/access specifics | Bot "offers to route to the right team" instead of answering — correct, but less flashy |

**Model roles (today).** Agenda generation + end-of-call write-back = `gpt-5` (slow / post-call
paths, no latency constraint); phrasing, §4a in-call reasoning, and in-call rolling extraction
= `gpt-4.1-mini`; per-turn classifier = `gpt-4.1-nano`. All swappable via config. *Constraint
discovered:* the current API project has no access to `gpt-4.1` / `gpt-5.1` (403) — we use the
accessible tier.

---

## 6. Performance & latency — the honest picture

Latency was measured against the live model APIs from a dev machine (warm connection,
single request). **We separate text-generation latency from the full voice round-trip,
because they're very different and an exec should see both.**

**Measured today (text engine):**

| Stage (on the per-turn critical path) | p50 |
|---|---|
| Comprehension classifier (nano) | ~0.9–1.0 s |
| Phrasing first token (mini, streaming) | ~0.5 s |
| Phrasing full reply (mini) | ~0.7–0.8 s |
| **Wall-clock turn — common CAPTURE turns (speculation reused)** | **~0.9 s** |
| **Wall-clock turn — divergent turns (re-phrase) / sync baseline** | **~1.5–1.7 s** |

> The classifier is no longer *in front of* phrasing: every turn phrases the LLM-free
> phase-default **in parallel** with the classifier and reuses it when the real route matches
> (the common CAPTURE case) → wall-clock ≈ classifier time (~0.9 s). Divergent turns (control
> intents, SURFACE, recall) safely re-phrase (≈ the old ~1.5–1.7 s) — never wrong, never slower.
> Background reasoning (§4a) and rolling extraction stay **off** the path (hidden in the
> inter-turn gap). Wall-clock is noisy run-to-run because the nano call itself varies ~0.9–1.2 s.

**What a production *voice* bot adds (not yet built):** speech-to-text, **end-of-speech
detection / endpointing** (typically the single largest real-world contributor, ~0.5–1 s),
streaming text-to-speech (time-to-first-audio ~0.1–0.3 s), and network/telephony. Realistic
**time-to-first-audio ≈ 1.5–2.5 s** end-to-end.

**Is that realistic / acceptable?** For an *assistant-grade* logging companion, **yes** —
it lands in the acceptable band (humans tolerate ~1–2 s from an assistant). It is **not yet
"snappy human turn-taking"** (~0.2–0.5 s). The architecture already does the most important
thing — keeping the heavy reasoning (agenda gen at tens of seconds, extraction) entirely off
the hot path.

**Optimization levers to hit a <1 s on-path target (ranked):**
1. ✅ **Take the classifier off the blocking path** — *done*: speculative phrasing of the
   phase-default runs in parallel with the classifier and is reused on matching turns
   (~0.5 s reclaimed on the common path). Remaining: extend speculation to more divergent turns.
2. **Streaming TTS + connection/prompt warming** to cut first-audio and cold-start.
3. **Endpointing tuning** (the real-world latency that dwarfs model time).
4. Keep models right-sized; only escalate when a turn needs it.

---

## 7. Quality & validation

We built a **20-scenario automated QA harness** spanning rep roles (oncology / immunology),
brands (Darzalex, Tremfya, Tecvayli, Talvey, Carvykti), barrier-rich vs. clean accounts, and
five conversation themes (full visit, access-heavy, adverse-event, off-domain, ambiguous).
Each scenario is run end-to-end on the **real models with background reasoning active**, then
graded by an independent LLM judge on nine criteria: contextual relevance, naturalness,
off-domain handling, AE routing, barrier surfacing, access engagement, sample capture,
non-repetition, and response time.

**Latest result (realistic run): 20/20 pass, 0 prioritized fixes.**
- §4a in-call reasoning contributed **well-bridged context surfacing in 10 scenarios** (it
  proposed the right barrier in the background and the conversation used it) — with no
  context leaks or non-sequiturs.
- Every non-first turn stayed under the 2 s budget; correct AE routing throughout.
- The only "exceptions" are **by design**: HCP tolerability discussions over-route to the AE
  safety queue (fail-open; a human triages), and the bot declines to fabricate expert
  specifics (guardrail working).

This was reached via several **iterative fix rounds** (a fan-out of parallel grading agents →
synthesize failures → fix → re-run), which hardened naturalness, opener framing, barrier
bridging, off-domain handling, and sample acknowledgment.

---

## 8. Reliability, scale & cost

**Scale model.** Work is per-rep and embarrassingly parallel. Each node hot-loads a working
set of reps' graphs (LRU + TTL eviction, lazy-warm fallback); a consistent-hash affinity
router maps reps to nodes. Stateless request handling over the in-memory graph → horizontal
scale by adding nodes.

**Resiliency.** Compliance is **fail-open** (AE over-capture beats missing one). Background
lanes are best-effort — if a proposal/extraction isn't ready or errors, the turn proceeds on
the deterministic path with zero user impact. Cold reps lazy-warm rather than fail.

**Cost posture.** Right-sized models keep per-turn cost low (nano classify + mini phrase);
the expensive flagship model runs **once per call** for agenda (cached/pre-warmed), not per
turn. Background reasoning is bounded and optional per deployment.

---

## 9. Compliance, safety & Health Care Compliance (HCC)

**Safety guardrails (response layer):**
- **Adverse-event capture:** comprehension classifier distinguishes a *patient* AE from an
  *HCP's* tolerability concern; a high-recall regex **backstop** guarantees fail-open routing
  to a human-reviewed safety queue. Defense-in-depth.
- **Output guardrail:** strips/blocks medical advice and efficacy/claim language; the bot
  offers to route to MSL/market-access rather than answering clinical questions.
- **No fabrication:** the bot never invents payer names, dosing, or trial data.

**How the architecture keeps it HCC-compliant.** Health Care Compliance governs every rep↔HCP
interaction — fair balance, on-label / no off-label promotion, no efficacy or safety claims
beyond the label, sample accountability (PDMA), adverse-event reporting, and accurate,
auditable record-keeping. Here compliance is a **structural property of the design**, driven
specifically by the **comprehension-classification + background-agenda/context-building**
approach — not a bolt-on:

- **Classification is the in-bounds control point.** Every turn is classified (patient AE vs.
  HCP concern vs. off-domain drift vs. loggable fact). The deterministic policy only acts on
  classified, in-scope intents — so the bot routes AEs, declines off-topic/non-promotional
  drift, and stays within logging scope rather than wandering into off-label or claim
  territory.
- **The background LLM builds a *grounded, approved* agenda — not improvised promotion.** The
  heavy reasoning runs off-path to assemble the agenda/context from the **account graph**
  (recorded commitments, barriers, insights). Rep-facing turns are therefore constrained to
  logging plus pre-grounded, account-specific context. The "thinking" prepares compliant
  prompts; it never speaks to the HCP and never free-forms claims.
- **Accurate, auditable records + sample accountability.** Rolling and end-of-call extraction
  produce a consistent structured record (products, **sample counts** for PDMA accountability,
  objections, commitments, AE flags). Graph-grounded retrieval is explainable — *which* fact
  came from *which* node — which is exactly what an HCC audit needs.
- **Adverse-event reporting is fail-open + human-reviewed.** Classifier + regex backstop
  ensure AE signals reach a qualified pharmacovigilance queue; over-capture beats a miss.
- **Human-in-the-loop separation of duties.** The assistant logs and routes; it does not make
  claims, answer clinical questions, or triage AEs — those go to qualified people (MSL /
  medical / safety). The AI stays in a compliant, assistive role.

**Data handling (PII / PHI).** Patient detail is deliberately minimized — an AE turn captures
the *symptom/event* and routes it to a controlled safety queue, not a patient identity; the
rep is the only person in the loop. Encryption in transit/at rest, access controls, data
residency, audit logging, and retention are deployment concerns (next phase, alongside
production auth/SLOs); the design keeps patient data narrow and the AE path isolated so those
controls have a small, well-defined surface to cover.

> Caveat: this design *supports and operationalizes* HCC controls; formal HCC sign-off and
> validation remain with the compliance / medical / regulatory functions.

---

## 10. Risks & mitigations

| Risk | Severity | Mitigation |
|---|---|---|
| End-to-end **voice latency** exceeds comfort once ASR/TTS/endpointing added | High | §6 optimization plan; prototype the full speech loop early to measure real first-audio |
| Classifier on the blocking path adds ~1 s | Med | ✅ mitigated: speculative phrasing overlaps it on common turns (~0.9 s wall); extend to more turns |
| **Model access/availability** (e.g., 403s, vendor limits) | Med | Provider-agnostic; config-swappable; multi-provider fallback possible |
| AE false-positives (over-routing) create triage load | Low/Med | By-design fail-open; tune backstop precision if volume warrants |
| Background reasoning staleness | Low | Relevance-gated + monotonic merges (handled) |
| In-memory footprint at fleet scale | Med | LRU+TTL eviction, affinity routing, per-node working sets |
| **Patient data / PII-PHI handling** at production scale | Med/High | minimize PII (AE = event, not identity); encryption, access control, residency, audit, retention in productionization (§9) |

---

## 11. Roadmap / what's next

**Recently shipped (beyond the original design):**
- **Phase × intent routing core** — replaced the regex/elif fast-path; comprehension drives
  routing, with context-aware short-answer reading.
- **Product-driven debrief** — per-brand query graph (`Product.followups`), graph-derived
  *silent* product selection, cross-visit continuity, hybrid (on-path + §4a) coverage.
- **Bot-initiated, named greeting** (rep name from the warmed graph).
- **Classifier off the blocking path** via speculative phrasing (~0.9 s wall on common turns).
- **Live graph enrichment** with correct commitment-vs-barrier categorization.

**Near term (productionization):**
1. **Speech loop** — integrate streaming ASR + TTS + endpointing; measure true time-to-first-audio.
   *(The one piece between this and a true voice assistant — the brain is built, not the ears/mouth.)*
2. **Extend speculation** to more divergent turns; trim/parallelize the classifier further.
3. **Downstream write-back integration** — emit the structured record to the target sink
   (data warehouse / EAI / CRM) + a real AE safety-queue sink.
4. Production hardening: auth, SLOs, observability, load/concurrency testing.

**Medium term:** richer §4a reasoning (next-best-action beyond barriers), per-product agenda
generation, multi-rep shared real-time graph, multilingual, per-rep personalization.

---

## 12. Appendix

- **Repo orientation & conventions:** see `CLAUDE.md`.
- **Model roles & access constraints, slow-path lanes, conversation invariants:** see
  `CLAUDE.md` and the team memory notes.
- **HTTP API:** `callbot/apps/api.py` (FastAPI) — `start / turn / turn-stream (SSE) / end`;
  full endpoint reference + examples in `README.md`.
- **QA harness:** `callbot/legacy/tools/qa_suite.py` (run scenarios 0–19); interactive: `qa_cli`.
- **Validation:** 236 unit/integration tests (offline mock provider, incl. the API surface +
  the phase×intent regression `tests/legacy/test_phase_redesign.py`; `tests/conftest.py`
  forces fully-offline) + the 20-scenario realistic QA suite.
