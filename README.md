# callbot - Field Call Assistant

A voice assistant for pharmaceutical field reps, built around a visit to a doctor:

| | When | What the bot does | Endpoints | CLI |
|---|---|---|---|---|
| **Pre-call prep** | before the visit | briefs the rep on what is on file (patients, what's coming up, what they promised, open barriers), asks 2-3 short questions and saves a **visit plan** | `/precalls/...` | `nbq precall` |
| **Post-call debrief** | after the visit | walks the domain team's question tree and logs the visit (patients, decisions, scheduling, barriers, adverse events), then writes the call log and remembers it for the next visit | `/calls/...` | `nbq chat` |

**Both run in one server, one after another, with no restart.** The validation page at `/ui` has a switch between
them.

Both are **tree-based**:
- The questions and their wordings are the domain team's, stored as data (a JSON tree per flow).
- Small model readings understand each reply, and the tree and the record decide the next question.
- The model never writes a question. The only generated speech is a short restatement, and it must pass a
  faithfulness check before it's said.

---

## 1. Set up (once)

**Needs:** Python 3.11 or newer (3.12 is what the team uses), and an OpenAI API key (or the `.env` you were given).

**Windows (Git Bash)**

```bash
python -m venv .venv
./.venv/Scripts/python.exe -m pip install -e ".[api,dev]"
cp .env.example .env            # then put your key in .env - or use the .env you were given
```

**macOS / Linux**

```bash
python3 -m venv .venv
./.venv/bin/python -m pip install -e ".[api,dev]"
cp .env.example .env
```

All settings live in **`.env`**; nothing is set on the command line. `.env` is git-ignored, so never commit it. The
settings that matter:

| Setting | Value | Why |
|---|---|---|
| `OPENAI_API_KEY` | your key | the models |
| `DIALOGUE_CORE` | `debrief` | the post-call core the domain team validated (`legacy` = the first core) |
| `PRECALL_ENABLED` | `true` (the default) | the pre-call route; `false` turns it off |
| `DEBRIEF_ACCOUNT_BARRIERS` | `true` | the debrief brings up barriers documented at the account |
| `LARGE_*` / `SMALL_*` / `CLASSIFIER_*` / `MEMORY_*` | `gpt-5.4` / `gpt-5.4-nano` / `gpt-5.4-mini` / `gpt-5.4-mini` | the validated model set (see `.env.example`) |

> Settings set as **operating-system environment variables override `.env`**. If a setting seems ignored, check your
> environment (on Windows: System > Environment Variables).

**In the commands below,** `PY` stands for the venv's Python:
- **Windows (Git Bash):** `PYTHONUTF8=1 ./.venv/Scripts/python.exe`
- **Windows (cmd / PowerShell):** `.venv\Scripts\python.exe`
- **macOS / Linux:** `./.venv/bin/python`

## 2. Run it

```bash
PY -m callbot.apps.api                 # the server, both flows: http://127.0.0.1:8000
```

Then use any of these:
- **Browser:** **http://127.0.0.1:8000/ui**. Pick **Post-call debrief** or **Pre-call prep** at the top right, pick
  the rep, and start. Type as the rep would. Under every bot line you see how the reply was read. Add reviewer notes
  at any point, see what would be saved at the end, and download the export (`.md` and `.json`).
- **Swagger:** **http://127.0.0.1:8000/docs**, every endpoint with a "try it out" form.
- **CLI,** in a second terminal. It starts the server itself if none is running. Exports go to `nbq_exports/`.

  ```bash
  PY -m callbot.apps.nbq chat                                # post-call debrief: you have just seen the doctor
  PY -m callbot.apps.nbq precall --rep os_001                # pre-call prep: you are about to see a doctor
  PY -m callbot.apps.nbq run docs/postcall/nbq/scripts/domain6_no_new_patients_sure.txt   # replay a scripted debrief
  ```

  With more than one tree, pick one with `chat --brand <BRAND> --role <ROLE>`; `PY -m callbot.apps.nbq trees` lists them.
  In the CLI: `/note TEXT`, `/end`, `/quit`; plus `/plan` and `/export` in `precall`, and `/save`, `/where`, `/help`
  in `chat`.

**Reps to try:** `os_001` (Carlos), `os_002` (Sofia), `os_003` (Priya). For example:
- **Pre-call:** prep `os_001` for **Dr. Elena Marsh**, who has a full history on file, or `os_003` for **Dr. Franklin
  Hayes**, a first visit with nothing on file.
- **Post-call:** debrief **Dr. Matthew Fulton**, the domain team's own regression doctor, or Dr. Marsh, who has an
  account barrier on file.

The full list is in [`docs/precall/PRECALL.md`](docs/precall/PRECALL.md).

**The two flows feed each other.** A debrief's `/end` writes what it learned to the doctor's visit file, and the next
pre-call brief reads it. A prep's `/end` saves the plan on the same file.

## 3. Endpoints

| | Post-call debrief | Pre-call prep |
|---|---|---|
| start | `POST /calls` `{"rep_id":"os_001"}` | `POST /precalls` `{"rep_id":"os_001"}` |
| one turn | `POST /calls/{id}/turn` `{"utterance":"..."}` (`/turn/stream` = SSE) | `POST /precalls/{id}/turn` (`/turn/stream`) |
| state | `GET /calls/{id}` | `GET /precalls/{id}` - the brief and the plan |
| reviewer note | `POST /calls/{id}/note` `{"text":"..."}` | `POST /precalls/{id}/note` |
| export | `GET /calls/{id}/export?fmt=md\|json` | `GET /precalls/{id}/export?fmt=md\|json` |
| end | `POST /calls/{id}/end` - the call log, the stage, the visit file | `POST /precalls/{id}/end` - the plan, saved on the visit file |
| who can be used | `GET /targets` | `GET /precalls/reps` |

**Shared endpoints:**
- `GET /health`: the core, `precall` on or off, the models, the build.
- `GET /ui`: the validation page.
- `GET /accounts/{id}/barriers`: the barriers documented at an account.
- `GET /reps/{rep}/hcps`: a rep's HCPs.

**More detail:**
- Examples, payloads and troubleshooting: [`docs/FASTAPI.md`](docs/FASTAPI.md).
- The pre-call endpoints: [`docs/precall/PRECALL.md`](docs/precall/PRECALL.md).

## 4. Test

```bash
PY -m pytest                       # everything, offline: the model is a scripted stand-in, no key needed
PY -m pytest tests/postcall        # the post-call debrief
PY -m pytest tests/precall         # the pre-call prep
```

**Live checks on the real models:**
- `PY -m callbot.postcall.tools.debrief_call_check`: one real debrief over HTTP.
- `PY -m callbot.postcall.tools.barrier_check`: the account-barrier scenarios.
- The debrief's quality gates (script agreement, grounding, off-script behaviour) are listed in [`CLAUDE.md`](CLAUDE.md)
  under *Run* and *Gates*.

## 5. Project layout

Each flow keeps its own code, tree, docs and tests in its own folder. What both use stays shared.

```
callbot/
  precall/        PRE-CALL prep: brief.py (what is said from the file), engine.py, service.py, history.py, api.py (/precalls)
  postcall/       POST-CALL debrief: engine.py, policy.py (the tree walk), service.py, inventory.py, corpus.py
    tools/        its quality gates, evals and live checks   -> PY -m callbot.postcall.tools.<name>
  core/           SHARED by both: comprehend.py (the model readings of a reply), record.py, tree.py, conditions.py, safety.py
  apps/           SHARED entry points: api.py (one server, both flows), nbq.py (the CLI), review.py (notes + export), web/ (/ui)
  legacy/         the first post-call core (DIALOGUE_CORE=legacy) and its tools
  account_barriers.py  compliance.py  config.py  container.py  store.py  warming.py  models.py  llm/  data/   (shared)
fixtures/jnj/
  precall/        the pre-call tree + the mock visit history
  postcall/       the post-call tree
  accounts/       accounts, doctors and the barriers documented at them (both flows)
docs/             postcall/ · precall/ · legacy/ · shared guides (see section 6)
tests/            postcall/ · precall/ · legacy/ · unit/ + integration/ (shared)
```

## 6. Where to read more

| You want to ... | Read |
|---|---|
| run the service, use every endpoint, deploy it (container, settings, troubleshooting) | [`docs/FASTAPI.md`](docs/FASTAPI.md) |
| **build a UI** on the API: every endpoint a UI needs, request/response shapes, streaming, a suggested layout | [`docs/API_FOR_UI.md`](docs/API_FOR_UI.md) |
| understand the **pre-call prep**: the conversation, the rules, what is saved | [`docs/precall/PRECALL.md`](docs/precall/PRECALL.md) |
| follow one pre-call prep through the code, file by file | [`docs/precall/CODE_WALKTHROUGH.md`](docs/precall/CODE_WALKTHROUGH.md) |
| understand the **post-call debrief**'s design | [`docs/postcall/DEBRIEF_SOLUTION_DESIGN.md`](docs/postcall/DEBRIEF_SOLUTION_DESIGN.md) |
| follow one debrief call through the code, file by file | [`docs/postcall/CODE_WALKTHROUGH.md`](docs/postcall/CODE_WALKTHROUGH.md) |
| see the domain team's latest flow changes (barriers up front, the follow-up budget) | [`docs/postcall/DOMAIN_FLOW.md`](docs/postcall/DOMAIN_FLOW.md) |
| validate as the **domain team** (CLI guide, scripted calls, labelling sheets) | [`docs/postcall/nbq/README.md`](docs/postcall/nbq/README.md) |
| configure **account barriers** (the fixture fields, the speak rules, the settings) | [`docs/ACCOUNT_BARRIERS.md`](docs/ACCOUNT_BARRIERS.md) |
| replace the hosted models with in-house ones (the data science plan) | [`docs/postcall/SLM_PLAN.md`](docs/postcall/SLM_PLAN.md) and `training_data/` |
| work on the **legacy** core (React cockpit, its API examples, its tools) | [`docs/legacy/LEGACY_GUIDE.md`](docs/legacy/LEGACY_GUIDE.md), [`docs/legacy/SOLUTION_DESIGN.md`](docs/legacy/SOLUTION_DESIGN.md) |
| contribute (conventions, every command, measured decisions) | [`CLAUDE.md`](CLAUDE.md) |

## 7. Before real users

- **There is no authentication.** Put the service behind the platform's authentication, or restrict it to the
  reviewers' network.
- **The memory between visits is in-process.** It's lost on restart and not shared between replicas, so run one
  instance until durable storage is wired.
- **Keep `TEST_ENDPOINTS_ENABLED=false`** on anything shared.
- **Details** (container, capacity): [`docs/FASTAPI.md`](docs/FASTAPI.md), §2 and §6.

**Compliance.** The assistant logs, briefs and routes. It gives no medical advice, makes no efficacy or safety claims,
and never names a patient. Adverse events go to a human-reviewed safety queue (fail-open: words that only look like one
go there too).
