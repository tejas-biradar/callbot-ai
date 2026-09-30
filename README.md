# callbot — Field Call-Logging Voice Assistant

A conversational assistant that lets a pharma sales rep **log an HCP visit by talking**.
The rep debriefs naturally; the bot captures structured data (products, samples,
access/formulary barriers, objections, commitments, **adverse events**) and **surfaces
relevant account context in the moment** ("you discussed Talvey — any update on the
Darzalex P&T committee review?").

Two design goals: **fast** (conversational turns) and **useful** (it remembers the account
and reasons about it). Built on a **two-speed architecture** — a deterministic low-latency
fast path per turn, with slower LLM reasoning running in the background, off the latency
path — over an **in-memory GraphRAG** of each rep's accounts.

- **Executive design doc:** [`docs/SOLUTION_DESIGN.md`](docs/SOLUTION_DESIGN.md)
- **Contributor / agent orientation:** [`CLAUDE.md`](CLAUDE.md)

---

> New to the code? `docs/CODE_WALKTHROUGH.md` follows one call through the debrief core, file by file;
> `docs/DEBRIEF_SOLUTION_DESIGN.md` explains the design.

## Getting started

> **Running the service - setup, start-up, container and testing, step by step:** [`docs/FASTAPI.md`](docs/FASTAPI.md).

The system is two pieces you run together: the **Python backend** (FastAPI engine on
`:8000`) and the **React frontend** (Vite cockpit on `:5173`). The frontend is optional —
the backend is fully usable on its own via `curl` or Swagger.

> **Validating the debrief core (`DIALOGUE_CORE=debrief`)?** Open **`http://<host>:8000/ui`** - a page served by the
> API itself, with the same capability as the domain team's `nbq chat`: talk as the rep, see how every reply was read,
> add reviewer notes, see what would be logged, download the export. Nothing to build or install. See
> [Validation page and deployment](#validation-page-and-deployment). (The React cockpit below was built for the legacy
> core and does not show the debrief core's per-turn reading.)

### 1. Backend — Python / FastAPI

```bash
# from the repo root
python -m venv .venv
./.venv/Scripts/python.exe -m pip install -e ".[api,dev]"   # add ,postgres and/or ,otel if needed

cp .env.example .env        # then set OPENAI_API_KEY=sk-...
                            # (or set every *_PROVIDER=mock to run fully offline, no key)

PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.api  # http://127.0.0.1:8000  (Swagger: /docs)
```

> **Windows:** prefix commands with `PYTHONUTF8=1` for clean UTF-8 console output.
> **macOS / Linux:** use `./.venv/bin/python` in place of `./.venv/Scripts/python.exe`.
>
> Optional extras: `.[postgres]` (durable Postgres graph backend, see *Configuration*),
> `.[otel]` (OpenTelemetry metrics export), `.[embedding]` (sentence-transformers matcher).

### 2. Frontend — React / Vite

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
[`web/README.md`](web/README.md).

### 3. Run both (typical dev loop)

| Terminal | Directory | Command | Opens |
|---|---|---|---|
| **1 — backend** | repo root | `python -m callbot.apps.api` | http://127.0.0.1:8000 (`/docs`) |
| **2 — frontend** | `web/` | `npm run dev` | http://localhost:5173 |

Open the cockpit at **http://localhost:5173**, pick a rep (`os_001` / `is_001`) and an HCP,
and debrief a visit live. Prefer no UI? Drive the exact same pipeline straight from Swagger
at **http://127.0.0.1:8000/docs**.

---

## Validation page and deployment

### The page, and why the CLI is thin

`GET /ui` serves one self-contained HTML page (no build step, no external downloads - it works on a closed network).
It talks to the same endpoints as the domain team's CLI, `python -m callbot.apps.nbq chat`, and both are **thin
clients**: the record of a call - every turn with how the bot read it, the reviewer's notes, the end-of-call log and
the export (`nbq-export/1`, a readable `.md` plus a `.json` with every raw response) - is kept by the **server**
(`callbot/apps/review.py`), next to the call. A call made in the page and one made in the CLI export identically, and a
new client needs no logic of its own.

Re-check the page against any running server - a real headless Chrome plays the domain team's own call through it
(targets, per-turn reading, a reviewer note, the end-of-call log, the export; exit 1 on a JavaScript error):

```bash
node callbot/apps/ui_check.js out/      # UI_URL=http://<host>:8000/ui to point it elsewhere; Node >= 22 + Chrome
```

What a reviewer can do on the page: pick who to call as, talk turn by turn, read under every bot line what it recorded
and what it asks next, add a note at any point, end the call and see what would be logged, and download the export at
any moment. The bot remembers the last visit to a doctor **while the service keeps running**: a second call to the same
doctor opens with what it already has.

### Configuration a deployment needs

| `.env` / environment | Value | Why |
|---|---|---|
| `DIALOGUE_CORE` | `debrief` | the tree-walk core the domain team validated (`legacy` is the older core) |
| `API_HOST` / `API_PORT` | `0.0.0.0` / `8000` in a container | the default `127.0.0.1` is unreachable from outside a container |
| `OPENAI_API_KEY` | a secret | from the platform's secret store - never baked into the image |
| `LARGE_*`, `SMALL_*`, `CLASSIFIER_*` | `openai` · `gpt-5.4` / `gpt-5.4-nano` / `gpt-5.4-mini` | the validated set |
| `MEMORY_PROVIDER` / `MEMORY_MODEL_ID` | `openai` / `gpt-5.4-mini` | reads the conversation per question (the decision rests on it) |
| `DEBRIEF_HEAR_AHEAD` | `2` | starts those readings while the reply is read (latency for ~10% more tokens; what the bot says is unchanged) |
| `DEBRIEF_WARM_UP` | `true` | one tiny request per model client at start-up (~3 s), so the first turn after a start is not 30 s |
| `DEBRIEF_FILE_DAYS` | `120` | how old a fact from an earlier visit may be and still be said back |
| `TEST_ENDPOINTS_ENABLED` | **`false`** | `POST /test/reset` restores a rep's data - test machines only |

### Docker

```bash
docker build --build-arg BUILD_ID=$(git rev-parse --short HEAD) -t callbot .
docker run -p 8000:8000 -v /secure/path/prod.env:/app/.env:ro callbot     # then open http://<host>:8000/ui
```
The image sets `API_HOST=0.0.0.0`, ships `fixtures/` (the trees the core reads) and records `BUILD_ID`, which
`GET /health` and every export report. `.dockerignore` keeps `.env` out of the build context. Verified: built and run
locally, reachable from outside the container, a real turn and an export served, nothing in the log.

**Mount the settings file rather than using `--env-file`.** `docker run --env-file` does NOT strip inline comments, so a
line in the style of `.env.example` (`RESOLVE_THRESHOLD=80   # rapidfuzz score`) reaches the app as text and it refuses
to start. The app's own settings loader reads the mounted `/app/.env` and handles comments. (Plain environment variables
from an orchestrator's secret store work too - they carry no comments.)

### Before this faces real users

- **The API has no authentication.** Anyone who can reach the port can start calls and read exports. Put it behind the
  platform's authentication or restrict it to the network the reviewers use.
- **What the bot remembers between visits lives in the running process.** It survives a call but not a restart or a
  second replica. It already travels inside the state document the SQL store backends persist
  (`callbot/sql_store.py`), so durable, shared storage is a configuration step, not new code - but it is not wired for
  the debrief core's deployment yet.
- **One process, one instance** until that is done: two replicas would each remember different visits.
- **Capacity of that one process** (measured with `python -m callbot.apps.load_check`, no model or key needed): no call
  hangs up to 32 at once; turns stay near 1.5-2.5 s up to about 16 calls at once and slow to 3-5 s at 32.

## Configuration (`.env`)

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

**Pluggable infrastructure** (every seam is a registry name resolved by the composition
root, so swapping an implementation is a `.env` edit — no code change):

| Key | Options | Notes |
|---|---|---|
| `GRAPH_BACKEND` | `networkx` (default) \| `postgres` \| `sqlite` | durable store. `networkx` always serves the hot in-memory read path; `postgres`/`sqlite` additionally write-through to SQL (system-of-record + a SQL-queryable node/edge projection). Needs `DB_DSN`; Postgres needs the `[postgres]` extra. |
| `DB_DSN` | e.g. `postgresql://user:pass@host:5432/callbot` | DSN for the SQL backends. |
| `DOWNSTREAM_SINK_IMPL` | `null` (default) \| `jsonl` | where the end-of-call record lands (CRM/warehouse/iPaaS). `jsonl` appends NDJSON to `DOWNSTREAM_SINK_PATH`. |
| `TELEMETRY_IMPL` | `memory` (default) \| `otel` | `otel` exports per-turn metrics via OpenTelemetry (needs the `[otel]` extra). |

Component impls are also selectable: `MATCHER_IMPL`, `PHRASER_IMPL`, `CLASSIFIER_IMPL`,
`AGENDA_GENERATOR_IMPL`, `REASONER_IMPL`, … (see `config.py`).

---

## HTTP API

Start the service: `python -m callbot.apps.api` (or
`python -m uvicorn callbot.apps.api:app --port 8000`). Interactive docs at
**`/docs`**. The API exposes the *same validated pipeline* used in the QA suite
(natural phrasing + §4a reasoning + rolling extraction + AE routing + extraction).

> With the default `jnj` loader, valid rep ids look like **`os_001`**, **`is_001`**
> (oncology / immunology), not `rep1`. Use `GET /reps/{rep}/hcps` to discover HCP ids.

### Endpoints 

| Method | Path | Purpose |
|---|---|---|
| `GET`  | `/health` | status, active model roles, background lanes |
| `GET`  | `/reps/{rep_id}/hcps` | list HCPs for a rep |
| `POST` | `/calls` | start a call session |
| `POST` | `/calls/{id}/turn` | one turn (full reply as JSON) |
| `POST` | `/calls/{id}/turn/stream` | one turn (SSE, streamed) |
| `GET`  | `/calls/{id}` | session state (transcript, slots, latency) |
| `POST` | `/calls/{id}/end` | end call → write-back + extracted `Interaction` |
| `GET`  | `/ui` | the validation page (debrief core) - same capability as `nbq chat` |
| `GET`  | `/targets` | which rep and HCP a validation call can be made as, per brand x role |
| `POST` | `/calls/{id}/note` | a reviewer's comment at this point of the call (goes into the export) |
| `GET`  | `/calls/{id}/export?fmt=md\|json` | the call so far - at any moment, also after it ended |
| `GET`  | `/accounts/{account_id}/barriers` | barriers documented at an account: status, history, next-visit topics (debrief core) |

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

---

### The debrief core over the same endpoints (`DIALOGUE_CORE=debrief`)

With `DIALOGUE_CORE=debrief` in `.env` every endpoint above is answered by the tree-walk core
(`callbot/debrief/`, one domain-authored tree file: `fixtures/jnj/debrief/inlexzo_os_tree.json`).
The paths and the lifecycle are unchanged; the payloads carry the visit record instead of slots:

- `POST /calls` -> `{"session_id", "greeting", "core": "debrief", ...}` (no agenda generation, no background lanes).
- `POST /calls/{id}/turn` -> `{"reply", "core": "debrief", "kind": "ASK" | "WRAP_UP" | "CLOSED", "closed",
  "ae_routed", "wall_ms", "read_ms", "read_wave1_ms", "debrief": {...}}`. `debrief` explains the turn in the
  domain team's words: `node` / `topic` now asked, `informs` (the Flow NBQ nodes it feeds), `move` (what the
  reply did), `events` acted on, `filed` (words the rep volunteered, filed where they belong), `cases` /
  `flags` (patients placed on the tree), `stage` (what would be persisted), `notes` (one line per thing that
  happened) and `flow_nbq` (the record projected onto Flow NBQ). The last turn of a call carries a spoken
  sign-off in `reply` with `closed: true`.
- `POST /calls/{id}/turn/stream` -> the same turn as SSE: `meta`, one `token` per sentence (the wording is
  the domain team's, ready the moment the reply has been read), then `done` with the full turn JSON.
- `GET /calls/{id}` -> `{"core": "debrief", "record", "stage", "flow_nbq", "transcript"}`.
- `POST /calls/{id}/end` -> the visit record written as the call log: an `Interaction` (`key_points` = the
  recap the rep confirmed, `objections` = barriers actually raised, `notes` = the rep's own words per
  question with corrections marked, `adverse_event_flag`), the Flow NBQ `stage` derived from the record
  and persisted for the next visit, `written` (`interaction`, `stage`, and `unmatched` = the doctor is not in the
  roster: logged for review, no HCP record and no stage touched), and `latency_ms`. Each turn also carries
  `read_failures` (model calls that failed on that turn).

Before the note closes the rep hears a recap and confirms it; a correction lands on the question it
corrects and the recap is read back again. An adverse event goes to the safety queue on the turn it is
heard (and words that merely look like one go there too - fail-open, a human triages).

### Documented account barriers (debrief core)

When the rep confirms a visit to a doctor whose account has a barrier on file (a prior authorization pending, no
buy-and-bill process, cystoscopy slots booked out ...), the bot brings it up right after the rep confirms the account (or before the close, `DEBRIEF_BARRIER_POSITION=end`) - unless the rep
already said where it stands - and writes the rep's update back to the account. A barrier with no update becomes a
topic for the rep's next visit. Design, rules and the independent review: `docs/ACCOUNT_BARRIERS.md`.

**Where the barriers are set**: `fixtures/jnj/accounts/inlexzo_os_accounts.json`. The same file holds the synthetic US
accounts and doctors they belong to. A doctor is linked to an account by `hcps[].account`, and to the reps who call on
them by `hcps[].reps`; a barrier is linked to the ACCOUNT by `barriers[].account`, and optionally to ONE doctor there by
`barriers[].hcp`.

```json
{
  "accounts": [{"id": "acct_us_uro_01", "name": "Lakeshore Urology Associates", "account_type": "Urology Group Practice",
                "city": "Chicago", "state": "IL", "region_id": "reg_east"}],
  "hcps":     [{"id": "hcp_us_01", "name": "Dr. Elena Marsh", "account": "acct_us_uro_01", "reps": ["os_001"]}],
  "barriers": [{"id": "bar_01a", "account": "acct_us_uro_01", "hcp": "",
                "category": "prior_auth",
                "documented": "Prior authorization for INLEXZO pending with Blue Cross ... (CRM text, never spoken)",
                "say": "the Blue Cross prior authorization still pending for the first two patients",
                "as_of": "2026-09-08", "review_by": "", "logged_by": "os_001", "source": "rep call note",
                "status": "open"}]
}
```

| field | what it does |
|---|---|
| `account` | the account it is documented at (an `accounts[].id`) |
| `hcp` | `""` = about the whole account (asked "from this visit"); a doctor's id = only raised when that doctor is visited, asked "from Doctor X" |
| `category` | `prior_auth`, `coverage`, `formulary`, `buy_and_bill`, `site_of_care`, `capacity`, `staff_training`, `patient_cost`, `contracting`, `clinical_preference` |
| `documented` | the text as logged in the CRM. Never spoken and never returned by the API |
| `say` | the ONLY words the bot speaks about it: short, states the open problem, no pronoun that assumes a gender. No `say` = never raised |
| `as_of` | when it was logged. Older than `DEBRIEF_BARRIER_DAYS` (and not confirmed open since) = not raised |
| `review_by` | optional: after this date the record may be out of date (a P&T review in November) and is not raised |
| `logged_by` | the rep id who logged it, or `""`. With `source: rep call note` and the calling rep, the bot says it as that rep's own note, dated: "Before we wrap up - in September you logged ...". From any other source it is "Before we wrap up, one item on the account's file: ...". Only that rep's "resolved" closes it; anyone else's makes it `reported_resolved` (the rep hears the same line either way) |
| `source` | one of `rep call note`, `another rep`, `account manager`, `field reimbursement manager`, `detection engine` (anything else is never spoken) |
| `status` | `open` (raised), `reported_resolved` / `resolved` (not raised) |
| `confidence`, `reviewed`, `evidence` | detection engine only (`source: detection engine`, a backend that detects barriers and logs them against the account): spoken only when `reviewed` or `confidence` >= `DEBRIEF_DETECTION_MIN_CONFIDENCE`, and always as a question ("The account's file flags ... as a possible issue. Is that the case there?"); `evidence` is never spoken |

Never spoken, by rule, until the compliance team rules otherwise: `category: clinical_preference` and
`source: field reimbursement manager` (both stay on the record). The fixture covers the cases on purpose - an account
with three barriers, one about a single doctor, a resolved one, a stale one, one past `review_by`, ones logged by the
calling rep, another rep and the reimbursement team, a doctor shared by two reps; the Dr. Fulton account used by the
domain regression scripts has none.

**Settings** (`.env`): `DEBRIEF_ACCOUNT_BARRIERS=true` (off in code), `DEBRIEF_BARRIER_POSITION` (`start`: right after the identity, then 'Anything else from the discussion with Dr. X?'; `end`: before the close), `DEBRIEF_MAX_FOLLOWUPS` (follow-up questions after the open question: -1 = the tree's budget of 5, 0 = no limit), `DEBRIEF_DETECTION_MIN_CONFIDENCE` (0.8), `DEBRIEF_BARRIERS_PER_CALL` (1; at most 2: one up front, one at the end),
`DEBRIEF_BARRIER_DAYS` (180), `DEBRIEF_BARRIER_COOLDOWN_DAYS` (14: after a rep answered on a barrier it is not raised
again for that rep for this long; other reps still hear it), `DEBRIEF_BARRIER_STATE` (the JSON file that keeps each
barrier's status and history across restarts, default `.debrief_state/account_barriers.json`). The fixture is the seed;
updates from calls go to the state file, never into the fixture. Delete the state file to start again from the fixture.
The barriers are held once per process (`callbot/account_barriers.py`), shared by every rep's call.

**What a call returns**: `POST /calls/{id}/end` adds `barriers` (per raised barrier: `id`, `outcome` = `resolved` |
`partly_resolved` | `still_open` | `no_update` | `disputed` | `not_answered`, the rep's `words`, `taken` = not asked
because the rep had already said it), `written.barriers`, an Interaction note per barrier and, for `no_update`, a
`commitments` entry "Next visit: follow up on ...".

**Reading them**: `GET /accounts/{account_id}/barriers` returns the speakable barriers at an account with status and
history, and `next_visit` - the ones a rep said had no update, to follow up at the next visit.

Live check (real models, reps' own wording, transcripts to `out/barrier_check/`):
`python -m callbot.apps.barrier_check` (`--list`, `--only a,b`).

## Other entry points

```bash
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.qa_suite <0..19>   # graded scenario, prints transcript + latency
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.qa_suite           # list the 20 scenarios
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.qa_cli --jnj       # interactive streaming CLI
```

---

## Performance note (honest)

The per-turn `first_token_ms` / `full_ms` are **phrasing-model only** (~0.5 s / ~0.8 s p50,
gpt-4.1-mini, streaming). The comprehension **classifier (gpt-4.1-nano, ~0.6 s) runs before
phrasing** on the critical path → **true on-path ≈ 1.15 s to first text token**. §4a
reasoning and rolling extraction are **off** the path (hidden in the inter-turn gap). The
agenda model (gpt-5) runs once per call, cached. The voice loop (ASR / endpointing / TTS) is
not yet built; realistic end-to-end time-to-first-audio would be ~1.5–2.5 s. See
[`docs/SOLUTION_DESIGN.md`](docs/SOLUTION_DESIGN.md) §6.

---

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

---

## Project layout

```
callbot/
  dialogue_manager.py   fast-path policy (no LLM): tag → select → BotAction
  turn_classifier.py    LLM comprehension (primary); regex is a fail-open backstop
  surfacer.py           entity-triggered barrier/insight surfacing from the graph
  compliance.py         AE detection (fail-open) + output guard (no claims/advice)
  incall_reasoner.py    §4a background reasoning (propose/dispose)
  session.py            call lifecycle + the three background lanes
  store.py / warming.py in-memory GraphRAG + per-rep hot-load/warming
  agenda*/extractor*    slow-path agenda generation + structured extraction
  container.py          composition root (build_system); registry-based, pluggable
  config.py             .env settings (pydantic-settings), per-role model dispatch
  data/jnj.py           synthetic J&J dataset (loader)
  apps/                 api.py (FastAPI), qa_suite.py, qa_cli.py, …
docs/SOLUTION_DESIGN.md  executive solution design
tests/                   unit + integration (offline, mock provider)
```

---

## Notes & constraints

- **Model access:** the bundled project key has **no access** to plain `gpt-4.1`,
  `gpt-5.1`, or `gpt-5.4-nano` (HTTP 403). Use `gpt-5`, `gpt-4.1-mini`, `gpt-4.1-nano`.
- **Secrets:** `.env` holds a live API key — it is git-ignored; never commit it.
- **Compliance:** the assistant logs and routes; it does not give medical advice, make
  efficacy/safety claims, or fabricate specifics. Adverse-event capture is fail-open to a
  human-reviewed queue. See `docs/SOLUTION_DESIGN.md` §9.
