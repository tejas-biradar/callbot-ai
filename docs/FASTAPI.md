# FastAPI service - setup, start-up and testing

The call-debrief bot runs as one FastAPI service. It serves the API, the validation page at `/ui`, and interactive
API docs at `/docs`. This guide covers a local setup, a container, and how to check that a running service works.

Everything below was run against this repository. Commands are for Git Bash on Windows (`./.venv/Scripts/python.exe`);
on Linux or macOS use `.venv/bin/python`.

---

## 1. Setup

**Needs:** Python 3.11 or newer, an OpenAI API key. Optional: Docker (for the container), Node 22+ and Chrome (for the
browser check of the page).

```bash
python -m venv .venv
./.venv/Scripts/python.exe -m pip install -e ".[api,dev]"
cp .env.example .env          # then edit .env
```

All configuration lives in `.env` (read by pydantic-settings); nothing is set on the command line. The settings that
matter for the service:

| Setting | Value | What it does |
|---|---|---|
| `DIALOGUE_CORE` | `debrief` | the conversation core the domain team validated (`legacy` is the older core) |
| `OPENAI_API_KEY` | your key | keep it out of git - `.env` is ignored |
| `LARGE_PROVIDER` / `LARGE_MODEL_ID` | `openai` / `gpt-5.4` | used after the call and by the quality gates |
| `SMALL_PROVIDER` / `SMALL_MODEL_ID` | `openai` / `gpt-5.4-nano` | the short spoken restatements |
| `CLASSIFIER_PROVIDER` / `CLASSIFIER_MODEL_ID` | `openai` / `gpt-5.4-mini` | reads each reply |
| `MEMORY_PROVIDER` / `MEMORY_MODEL_ID` | `openai` / `gpt-5.4-mini` | reads the conversation per question - the next question is decided from it |
| `DEBRIEF_HEAR_AHEAD` | `2` | starts those readings while the reply is being read (speed, costs ~10% more tokens; what the bot says is unchanged - `apps/ahead_ab`) |
| `DEBRIEF_WARM_UP` | `true` | one tiny request per model client at start-up, so no rep pays connection set-up on the first turn |
| `DEBRIEF_FILE_DAYS` | `120` | how old a fact from an earlier visit may be and still be said back |
| `API_HOST` / `API_PORT` | `127.0.0.1` / `8000` locally, `0.0.0.0` in a container | where the service listens |
| `TEST_ENDPOINTS_ENABLED` | `false` anywhere shared | `true` only on a test machine: enables `POST /test/reset` |

---

## 2. Start-up

```bash
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.api
```

It listens on `API_HOST:API_PORT` from `.env`. The same app can also be started with uvicorn directly:

```bash
./.venv/Scripts/python.exe -m uvicorn callbot.apps.api:app --host 127.0.0.1 --port 8000
```

Check it is up and which core and models answer:

```bash
curl -s http://127.0.0.1:8000/health
# {"status":"ok","models":{...,"memory":"openai:gpt-5.4-mini"},"core":"debrief","warm_up":{"reader":"3151 ms",...},"build":"...",...}
```

Then open:

- **`http://127.0.0.1:8000/ui`** - the validation page: pick who to call as, talk as the rep, see how every reply was read,
  add reviewer notes, end the call to see what would be logged, download the export.
- **`http://127.0.0.1:8000/docs`** - Swagger, every endpoint with a "try it out" form.

**Start-up takes a few seconds longer, the first call does not.** Before the service accepts a call it sends one tiny
request through each model client a turn uses (`DEBRIEF_WARM_UP=true`): the first request of each pays its connection
set-up, and without the warm-up the first turn after a start took 30 seconds (measured). The warm-up takes about 3
seconds, in parallel; `/health` reports each client's time under `warm_up` (`"failed ..."` there means the first call
will pay instead - the service still starts).

### Container

```bash
docker build --build-arg BUILD_ID=$(git rev-parse --short HEAD) -t callbot .
docker run -d -p 8000:8000 -v /secure/path/prod.env:/app/.env:ro --name callbot callbot
curl -s http://127.0.0.1:8000/health
```

The image listens on `0.0.0.0:8000`, contains the tree files the core reads (`fixtures/`), and reports `BUILD_ID` in
`/health` and in every export. `.dockerignore` keeps `.env` out of the image.

**Mount the settings file; do not use `docker run --env-file`.** `--env-file` keeps inline comments as part of the
value (`RESOLVE_THRESHOLD=80   # rapidfuzz score` becomes the text `80   # rapidfuzz score`), and the service refuses
to start. The mounted `/app/.env` is read by the app's own loader, which handles comments. Plain environment variables
from an orchestrator's secret store also work.

---

## 3. Testing

Run them in this order - each needs a little more than the one before.

### 3.1 Offline tests - no network, no key (seconds)

```bash
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m pytest
```

614 tests, about 8 seconds. `tests/conftest.py` forces a mock model, so nothing is sent anywhere. The service's own
endpoints are covered by `tests/integration/test_api_debrief.py`: the call lifecycle, streaming, the page, targets,
reviewer notes, the export, and what is remembered between visits.

### 3.2 One real call over HTTP (about a minute, uses the key)

With the service running:

```bash
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.debrief_call_check
```

A scripted rep who answers the question actually asked, with four replies deliberately off-script: a tangent, an
adverse event mentioned in passing, a barrier in the opening, a correction at the recap. It prints the whole
conversation, per-turn time and what was written at the end. The exit code covers only what cannot be argued with - the
call closed, the log and stage were written, no model call failed - so **read the transcript**.

### 3.3 The validation page in a real browser (about two minutes)

```bash
node callbot/apps/ui_check.js out/          # UI_URL=http://<host>:8000/ui to test another server
```

Headless Chrome, driven over the DevTools protocol - no npm packages. It plays the domain team's own review call through
`/ui`: the target list, every turn with its reading, a reviewer note, the end-of-call log and the export. It writes a
screenshot (`out/ui_call.png`) and the export (`out/ui_export.md`), and exits 1 if anything failed or the page threw a
JavaScript error.

### 3.4 As the domain team does it

```bash
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.nbq chat --brand INLEXZO --role OS
```

The command-line client. Type as the rep; `/note`, `/save`, `/end`, `/help`. It is a thin client of the same service as
`/ui`, so a call made either way exports the same record.

### 3.5 How many calls at once (no model, no key, about two minutes)

```bash
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.load_check --calls 4,8,16,32
```

Starts the real service in-process with a fake model that takes as long as a real one (0.6-1.4 s per reading), runs N
calls at the same time and reports per-turn time and any turn that HUNG (exit code 1). Nothing is sent anywhere.
Measured on one process: no call hangs up to 32 at once; turns slow as the reading pool fills - p50 about 1.5 s at 4
calls, 2-2.7 s at 16, 3-5 s at 32.

### 3.6 Quality gates (engineering, before a change is merged)

These measure conversation quality, not the service, and call the models many times:

```bash
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.deviation_eval --repeats 3             # off-script behaviour, ~3 min
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.live_judge_eval --set sealed --n 12   # unseen calls, judged, ~2 min
```

Look for `*** INVALID RUN ***` before believing a number: a failed model call reads as an empty reply. See `CLAUDE.md`
for what each gate measures.

**Not for this core:** `python -m callbot.apps.api_check` checks the *legacy* core's response contract. Run against
`DIALOGUE_CORE=debrief` it reports about 14 failures that are legacy fields, not faults.

---

## 4. Endpoints at a glance

```bash
BASE=http://127.0.0.1:8000
curl -s $BASE/targets                                              # who a call can be made as
SID=$(curl -s $BASE/calls -H 'content-type: application/json' -d '{"rep_id":"os_001"}' | python -c "import json,sys;print(json.load(sys.stdin)['session_id'])")
curl -s $BASE/calls/$SID/turn -H 'content-type: application/json' -d '{"utterance":"Yes, ready."}'
curl -s $BASE/calls/$SID/note -H 'content-type: application/json' -d '{"text":"expected it to ask about scheduling"}'
curl -s "$BASE/calls/$SID/export?fmt=md"                           # the call so far, readable
curl -s -X POST $BASE/calls/$SID/end                                # what is logged; the export stays available
```

| Method | Path | What it does |
|---|---|---|
| `GET` | `/health` | status, core, build, the model per role |
| `GET` | `/ui` | the validation page |
| `GET` | `/targets` | rep and HCP a validation call can be made as |
| `POST` | `/calls` | start a call - returns the greeting |
| `POST` | `/calls/{id}/turn` | one turn: the reply, and `debrief.notes` on how it was read |
| `POST` | `/calls/{id}/turn/stream` | the same turn as server-sent events, a sentence at a time |
| `GET` | `/calls/{id}` | the call's state |
| `POST` | `/calls/{id}/note` | a reviewer's comment at this point |
| `GET` | `/calls/{id}/export?fmt=md\|json` | the call so far - also after it ended |
| `POST` | `/calls/{id}/end` | end the call: the log, the stage, what is remembered for the next visit |

---

## 5. Troubleshooting

| What you see | Why | What to do |
|---|---|---|
| The service does not start in a container: `validation errors for Settings ... unable to parse string as a number` | `--env-file` passed inline comments as values | mount the file at `/app/.env` instead |
| Nothing answers from outside a container | it listens on `127.0.0.1` | `API_HOST=0.0.0.0` (the image sets it) |
| `/health` says `"core": "legacy"`, `/targets` is empty | `DIALOGUE_CORE` is not `debrief` | set it in `.env`, restart |
| A gate prints `*** INVALID RUN ***` | model calls failed (key, quota, network) | fix the cause; the numbers are not a measurement |
| The first turn takes 10-30 seconds | the warm-up is off or failed (`/health` -> `warm_up`) | `DEBRIEF_WARM_UP=true`; check the key and network - see Start-up |
| Every call stops answering under load | a build from before 2026-09-21: readings guessed ahead could hold every reading worker (24 calls at once hung it) | upgrade; `load_check` (3.5) shows it |
| `POST /test/reset` returns 404 | test endpoints are off (the right default) | `TEST_ENDPOINTS_ENABLED=true` on a test machine only |
| The second call to a doctor does not say "Last time you logged ..." | the service was restarted in between | what was remembered is held in the running process |

---

## 6. Before real users reach it

- **No authentication.** Anyone who can reach the port can start calls and read exports. Put it behind the platform's
  authentication, or restrict it to the reviewers' network.
- **The between-visit memory is in-process.** It is lost on restart and not shared between replicas: run **one instance**
  until durable storage is wired (the state already travels in the document the SQL backends persist).
- **`TEST_ENDPOINTS_ENABLED=false`** on anything shared.
- **Capacity of one process:** turns stay near 1.5-2.5 s up to about 16 calls at once and slow to 3-5 s at 32 (measured
  with `load_check`, section 3.5). Scaling out needs the shared state first (the point above).
