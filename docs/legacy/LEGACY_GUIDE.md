# The legacy core - setup, API examples and tools

The first post-call core (`DIALOGUE_CORE=legacy`, code in `callbot/legacy/`): a phase x intent state machine with an LLM
classifier, speculative phrasing and background lanes. The core in use is the debrief (`callbot/postcall/`); this page
keeps the legacy core's reference, moved here from the root README unchanged. Design: [SOLUTION_DESIGN.md](SOLUTION_DESIGN.md).

## The React cockpit (built for this core)

### Frontend — React / Vite

```bash
# from web/ , in a SECOND terminal, with the backend already running on :8000
cd web
npm install
npm run dev                 # http://localhost:5173
```

The Vite dev server proxies `/health`, `/reps`, `/calls`, `/trace` to the backend on
`:8000` (`web/vite.config.js`) — no CORS setup, and SSE streams straight through. To point
the SPA at a backend on a **different origin** (e.g. a deployed API), set `VITE_API_BASE`
(copy `web/.env.example` → `web/.env.local`). UI detail + white-labeling:
[`web/README.md`](../../web/README.md).

### Run both (typical dev loop)

| Terminal | Directory | Command | Opens |
|---|---|---|---|
| **1 — backend** | repo root | `python -m callbot.apps.api` | http://127.0.0.1:8000 (`/docs`) |
| **2 — frontend** | `web/` | `npm run dev` | http://localhost:5173 |

Open the cockpit at **http://localhost:5173**, pick a rep (`os_001` / `is_001`) and an HCP,
and debrief a visit live. Prefer no UI? Drive the exact same pipeline straight from Swagger
at **http://127.0.0.1:8000/docs**.

## Model roles (the legacy core's defaults)

Everything is provider-agnostic and selected per job role — no model IDs are hardcoded.

| Role (`.env`) | Default | Used for |
|---|---|---|
| `LARGE_MODEL_ID` | `gpt-5` | agenda generation (slow path, cached) |
| `SMALL_MODEL_ID` | `gpt-4.1-mini` | user-facing **phrasing** (every turn) |
| `CLASSIFIER_MODEL_ID` | `gpt-4.1-nano` | per-turn comprehension (in_domain / AE / objection / fills) |
| `EXTRACTOR_MODEL_ID` | `gpt-4.1-mini` | in-call **rolling** extraction (runs during the call → fast) |
| `WRITEBACK_MODEL_ID` | `gpt-5` | end-of-call write-back (post-call, not latency-bound); falls back to `EXTRACTOR_*` |
| `INCALL_MODEL_ID` | `gpt-4.1-mini` | §4a in-call background reasoning |

Other useful keys: `*_PROVIDER` (`openai` \| `google` \| `anthropic` \| `mock`),
`WORKING_SET_LOADER` (`jnj` \| `seed`), `INCALL_REASONING_ENABLED`,
`ROLLING_EXTRACTION_ENABLED`, `ROLLING_EXTRACTION_EVERY_N`, `WARM_REPS`.
Set every provider to `mock` to run fully offline with no API key.

## HTTP API with the legacy core

Start the service: `python -m callbot.apps.api` (or
`python -m uvicorn callbot.apps.api:app --port 8000`). Interactive docs at
**`/docs`**. The API exposes the *same validated pipeline* used in the QA suite
(natural phrasing + §4a reasoning + rolling extraction + AE routing + extraction).

> With the default `jnj` loader, valid rep ids look like **`os_001`**, **`is_001`**
> (oncology / immunology), not `rep1`. Use `GET /reps/{rep}/hcps` to discover HCP ids.

### Start a call

```bash
curl -s localhost:8000/calls -H 'content-type: application/json' \
     -d '{"rep_id":"os_001"}'        # optional: "hcp_id":"hcp_0010"
```
```json
{
  "session_id": "f13575c342ab",
  "rep_id": "os_001", "hcp_id": "hcp_0010",
  "specialty": "Hematologist-Oncologist",
  "account_barriers": ["Formulary: Darzalex requires P&T committee review (next review Q3)"],
  "account_insights": ["Strong nurse-navigator team — OCE engagement is high-yield"],
  "agenda": ["...top grounded questions..."],
  "agenda_gen_ms": 0,
  "background_lanes": {"incall_4a": true, "rolling_extraction": true}
}
```

### Take a turn (JSON)

```bash
curl -s localhost:8000/calls/$SID/turn -H 'content-type: application/json' \
     -d '{"utterance":"I left 6 samples of Darzalex."}'
```
```json
{
  "kind": "ACKNOWLEDGE",
  "reply": "Got it, you left 6 samples of Darzalex. Anything else from the visit to note?",
  "via_4a": false,
  "rolling_applied": false,
  "ae_routed": false,
  "first_token_ms": 578,
  "full_ms": 866,
  "slots_filled": ["products_discussed", "samples", "key_points"]
}
```
- `kind` — dialogue action: `ASK` \| `ACKNOWLEDGE` \| `ACK_CONCERN` \| `SURFACE` \| `AE_ACK` \| `DECLINE` \| `WRAP_UP`.
- `via_4a` — the §4a background reasoner's proposal drove this turn (e.g. surfaced a barrier).
- `ae_routed` — an adverse event was routed to the safety queue this turn (fail-open).
- `first_token_ms` / `full_ms` — phrasing-model latency (see *Performance* note below).

### Take a turn (SSE streaming)

`POST /calls/{id}/turn/stream` returns `text/event-stream`:

```
event: meta
data: {"kind":"ACK_CONCERN","via_4a":false,"rolling_applied":false}

event: token
data: {"text":"It sounds like the P&T committee wants more outcomes data — do you know the timeframe?"}

event: done
data: {"kind":"ACK_CONCERN","reply":"...","ae_routed":false,"first_token_ms":1053,"full_ms":1443,"slots_filled":[...]}
```

```bash
curl -N localhost:8000/calls/$SID/turn/stream -H 'content-type: application/json' \
     -d '{"utterance":"She had concerns about cost and coverage."}'
```
```python
import httpx
with httpx.stream("POST", f"http://127.0.0.1:8000/calls/{sid}/turn/stream",
                  json={"utterance": "She had concerns about cost and coverage."}) as r:
    for line in r.iter_lines():
        if line: print(line)
```

**Streaming is wired end-to-end** — the OpenAI client streams real token deltas
(`stream=True`) → the SSE generator → the client. **One deliberate gate:** tokens are
re-chunked into **whole, compliance-checked sentences** before being emitted, so a
medical-claim sentence is never streamed to the client/TTS before the output guard strips
it (sentences are also exactly what TTS consumes). Net: *token-streamed from the model,
sentence-streamed to the client.*

### End the call

```bash
curl -s -X POST localhost:8000/calls/$SID/end
```
```json
{
  "session_id": "f13575c342ab",
  "interaction": {
    "products_discussed": ["Darzalex"],
    "samples": [{"product_id": "Darzalex", "qty": 6}],
    "key_points": "...",
    "objections": ["cost and coverage"],
    "commitments": ["send comparison dossier next week"],
    "sentiment": "positive",
    "adverse_event_flag": true
  },
  "ae_events_routed_total": 1,
  "incall_4a_acted_on": 1,
  "latency_ms": {"first_token_p50": 578, "full_p50": 866, "turns": 7}
}
```
> `/end` runs the authoritative write-back (extract → store → regenerate next-visit agenda
> on the large model → snapshot); it can take tens of seconds — it's the end-of-call slow
> path, off the conversational path.

## Performance note (honest)

The per-turn `first_token_ms` / `full_ms` are **phrasing-model only** (~0.5 s / ~0.8 s p50,
gpt-4.1-mini, streaming). The comprehension **classifier (gpt-4.1-nano, ~0.6 s) runs before
phrasing** on the critical path → **true on-path ≈ 1.15 s to first text token**. §4a
reasoning and rolling extraction are **off** the path (hidden in the inter-turn gap). The
agenda model (gpt-5) runs once per call, cached. The voice loop (ASR / endpointing / TTS) is
not yet built; realistic end-to-end time-to-first-audio would be ~1.5–2.5 s. See
[`docs/legacy/SOLUTION_DESIGN.md`](SOLUTION_DESIGN.md) §6.

## Testing

```bash
# backend — fully offline (mock provider), from the repo root
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m pytest        # 250 passing, offline

# frontend — from web/
npm run test        # Vitest unit tests
npm run lint        # ESLint
npm run format      # Prettier (write)
```
For conversation quality, run `qa_suite` scenarios 0–19 (OS/IS reps × brands × themes ×
barrier/clean) and judge: contextual relevance, naturalness, off-domain handling, AE
routing, barrier surfacing, access engagement, sample capture, no-repeat, response time.
Latest realistic run (with §4a + rolling active): **20/20**.

Its harnesses:

```bash
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.legacy.tools.qa_suite <0..19>   # graded scenario, prints transcript + latency
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.legacy.tools.qa_suite           # list the 20 scenarios
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.legacy.tools.qa_cli --jnj       # interactive streaming CLI
```
