# Pre-call prep

Before a rep visits an HCP, the bot gets them ready. It says what is on file and asks a few short questions, and the
result is a **visit plan**.

The pre-call is a separate route from the post-call debrief, with its own tree, endpoints and CLI command. It shares the
readings, record shapes, tree loader and safety helpers in `callbot/core/`, and it reuses the roster check, the account
barrier rules and the HCP's visit file. **Both run in one server, one after another, with no restart.**

The code, file by file, with one prep followed through it: [`CODE_WALKTHROUGH.md`](CODE_WALKTHROUGH.md).

## The conversation

This is a live run on gpt-5.4-mini / gpt-5.4-nano:

```
BOT: Hello Carlos, want to get ready for your next visit?
REP: yes, I will be seeing dr.marsh at lakeshore
BOT: I found Dr. Elena Marsh at Lakeshore Urology Associates in Chicago, IL. Is that who you're seeing?
REP: yes this the same
BOT: Here's where things stand with Doctor Marsh. On your last visit, September 22: 2 patients on INLEXZO - one had a
     dose interruption for urinary symptoms that resolved - and 1 eligible patient with the decision still open. Coming
     up: the third patient's first insertion, planned for the 14th at the ASC. You planned to meet the office manager,
     Maureen, about benefits verification for the eligible patient. I have 1 more on file - want the details, or shall
     we plan the visit?
REP: want that details as well
BOT: In September you logged the Blue Cross prior authorization still pending for the first two patients. What's your
     main goal with Doctor Marsh this time?
REP: I'll just get the info about this as well real quick              <- "this" = the PA just read out
BOT: Okay. Should I put these on your plan too: the third patient's first insertion, planned for the 14th at the ASC,
     and meet the office manager, Maureen, about benefits verification for the eligible patient?
REP: yes
BOT: Will you also see the nurse navigator, Angela?
REP: no
BOT: Your plan for Doctor Marsh: check on the Blue Cross prior authorization still pending for the first two patients,
     confirm the third patient's first insertion, planned for the 14th at the ASC, and meet the office manager, Maureen,
     about benefits verification for the eligible patient. Anything to add before you go?
REP: yes will check whetehr they ahve any new eliguible patient as well
BOT: Added: check whether they have any new eligible patient. Your plan for Doctor Marsh: check on the Blue Cross prior
     authorization ..., confirm the third patient's first insertion ..., meet the office manager, Maureen, ..., and
     check whether they have any new eligible patient. Good luck with the visit, Carlos.
```

## How it works

1. **Greeting, then who.** The rep may name the HCP in reply to the greeting. The roster check is the debrief's own
   (fuzzy match on the rep's HCPs and their aliases).
   - A name that isn't found is asked once more. After that the prep goes on without notes, and nothing is saved.
   - A rejected match is asked again.
2. **The brief is built from data, with no model call** (`callbot/precall/brief.py`). Only authored spoken forms and
   counts are said.
   - **Sources:** a visit file written by a real debrief `/end` wins. Otherwise the mock history is used
     (`fixtures/jnj/precall/visit_history.json`). The account's documented barriers are added under the debrief's speak
     rules: "you logged" is used only for the rep's own note, a detection-engine record is said as a possible issue,
     and FRM or clinical-preference records are never said.
   - **Order:** patients, what's coming up, what the rep promised, open barriers, open education or support asks, then
     a question the doctor asked last time.
   - **Length:** at most 3 items are said. The rest are read out on request ("want the details?").
3. **The goal question** is always asked, unless the rep already gave the plan in reply to the brief.
4. **At most 2 more questions** (the tree's `budget.max_questions` is 3, including the goal). Each is asked only when
   it has a basis and the rep hasn't already covered it:
   - `followup_items`: open items on file the rep hasn't mentioned, at most two in one question.
   - `meeting_who`: the contact an item goes through, if the rep hasn't named them.
   - `support_needed`: MSL, FRM or materials, only when something on file is near a procedure.
5. **The plan is read back as to-dos, then the bot signs off.** If the rep adds something, the bot says what was added
   and reads the final plan.

**How a reply becomes the plan:**
- **Matching replies to items on file.** The goal and the reply to the brief are checked against the open questions
  and the items on file (`Comprehender._route_raw`). That check is given **the line the bot just said**, so "I'll get
  the info about **this**" means the item just read out.
- **Acting vs reporting.** For an item the rep speaks about, a second reading (`Comprehender.acts_on`) decides whether
  the rep will act on it or only report it. "Get the info about this" puts *"check on the Blue Cross prior
  authorization"* on the plan. "The P&T approved it yesterday" doesn't: the rep's words carry the news, and the file's
  out-of-date wording stays off the plan.
- **To-dos.** The rep's words become a short to-do (`Comprehender.as_action`, written by the speaker model, e.g. "yes
  will check whetehr they ahve any new eliguible patient" becomes "check whether they have any new eligible patient").
  - Each to-do is held to its **own check** (`_same_task`): the same action on the same thing, nothing added, and
    uncertainty kept.
  - Measured on real models: correct to-dos were accepted in 13 of 16 runs. To-dos that change the task were rejected
    in 12 of 12 (a dropped "maybe", an added item, a dropped condition, a wrong day).
  - A to-do that fails the check is replaced by the rep's own words, said as theirs: "you said: ...".
  - The debrief's restatement check was the wrong tool here: it rejected correct to-dos for "removing 'will'".
- **When to-dos are written.** The goal's to-do is written between turns, while the next question is asked. An
  addition at the close is written after the reply is read. Starting it in parallel saved about 0.7 s, but the to-do
  then fell back to the raw words more often.
- **Short replies.** A short reply belongs to the question it answered: "no, I'm good" to "will you see Maureen?" is
  not filed as "no support needed". A request for the details never puts an item on the plan.
- **Pauses.** "Hold on" pauses the call, and the reply after the pause is read against the question left open. "Ok, go
  ahead" or "sure" alone leaves it open.
- **Adverse events.** An adverse event the rep mentions is followed up ("has it been reported?") and routed to the
  safety queue, with the same fail-open keyword backstop as the debrief.

**What is saved.** At `/end`, the plan is merged into the HCP's visit state (`OnFile.plan`), and only for a confirmed,
roster-matched HCP. The debrief's own fields are never replaced. Pre-visit news the rep gives is kept in the plan as
the rep's words. It is **not** written to the account; that stays the debrief's job.

## Running it

It's on by default (`PRECALL_ENABLED=true`; `false` turns the `/precalls` route off) and independent of
`DIALOGUE_CORE`. Use `python` from the project's virtual environment:
- **Windows (Git Bash):** `./.venv/Scripts/python.exe`
- **macOS / Linux:** `./.venv/bin/python`

The examples below use the Windows form.

```bash
# 1. the server - post-call AND pre-call, one process; Swagger at http://127.0.0.1:8000/docs
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.api

# 2a. in the browser: http://127.0.0.1:8000/ui -> the "Pre-call prep" switch -> pick the rep -> Start prep
#     (on the right: what is on file for the doctor, and the visit plan as it builds)

# 2b. or the CLI, in a second terminal (type as the rep; /note TEXT, /plan, /export, /end, /quit)
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.nbq precall --rep os_001
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.nbq precall --rep os_002 --script my_lines.txt   # one rep line per line
#     exports land in nbq_exports/PRECALL_<time>_<session>.md and .json
```

**The API on its own:**

```bash
BASE=http://127.0.0.1:8000
curl -s $BASE/precalls/reps                                          # who can prep, and the HCPs each can name
SID=$(curl -s $BASE/precalls -H 'content-type: application/json' -d '{"rep_id":"os_001"}' | python -c "import json,sys;print(json.load(sys.stdin)['session_id'])")
curl -s $BASE/precalls/$SID/turn -H 'content-type: application/json' -d '{"utterance":"yes, I am seeing Dr. Marsh"}'
curl -s $BASE/precalls/$SID                                          # the brief and the plan so far
curl -s $BASE/precalls/$SID/note -H 'content-type: application/json' -d '{"text":"expected it to skip this"}'
curl -s -X POST $BASE/precalls/$SID/end                              # the plan, saved on the HCP's visit file
curl -s "$BASE/precalls/$SID/export?fmt=md"                          # the prep, readable - also after it ended
```

| Method | Path | What it does |
|---|---|---|
| `GET` | `/precalls/reps` | the reps who can prep, and the HCPs each can name |
| `POST` | `/precalls` | start a prep (`{"rep_id": "os_001"}`) - returns the greeting |
| `POST` | `/precalls/{id}/turn` | one turn: the reply, `debrief.notes` on how it was read, `precall` = the brief and the plan |
| `POST` | `/precalls/{id}/turn/stream` | the same turn as server-sent events, a sentence at a time |
| `GET` | `/precalls/{id}` | the brief, what was said of it, the plan so far |
| `POST` | `/precalls/{id}/note` | a reviewer's comment at this point |
| `GET` | `/precalls/{id}/export?fmt=md\|json` | the prep so far - also after it ended |
| `POST` | `/precalls/{id}/end` | end the prep: the plan, saved on the HCP's visit file |

**Good HCPs to try:**

| Rep | HCP | What's on file |
|---|---|---|
| `os_001` | Dr. Elena Marsh | patients on treatment, an insertion coming up, Maureen and benefits verification, the Blue Cross prior authorization |
| `os_001` | Dr. Grace Whitaker | first case, IFU review, in-room support, staff training |
| `os_001` | Dr. Victor Almeida | the buy-and-bill vs specialty pharmacy decision |
| `os_001` | Dr. Nathan Greer | patients being evaluated, an MSL follow-up, buy-and-bill waiting on the J-code |
| `os_002` | Dr. Kevin Tran | formulary / P&T hold |
| `os_002` | Dr. Erik Johansson | J&J withMe pending, a detection-engine prior authorization |
| `os_002` | Dr. Patricia Guerrero | a patient being evaluated, a promised infographic, slow J&J withMe enrolments |
| `os_003` | Dr. Arjun Mehta | a step edit |
| `os_003` | Dr. Hannah Lindqvist | a new procedure suite needing an in-service |
| `os_003` | Dr. Franklin Hayes | nothing on file (the first-visit path) |

**The tests:**
```bash
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m pytest tests/precall      # offline, scripted readings
```

## Files

| What | Where |
|---|---|
| tree (questions, wordings, budget) | `fixtures/jnj/precall/inlexzo_os_precall_tree.json` |
| mock history | `fixtures/jnj/precall/visit_history.json` |
| account barriers (shared with the debrief) | `fixtures/jnj/accounts/inlexzo_os_accounts.json` |
| brief, engine, service, endpoints | `callbot/precall/brief.py`, `engine.py`, `service.py`, `history.py`, `api.py` |
| readings, record shapes, tree loader, safety (shared) | `callbot/core/comprehend.py`, `record.py`, `tree.py`, `conditions.py`, `safety.py` |
| CLI | `callbot/apps/nbq.py` (`cmd_precall`) |
| web page | `callbot/apps/web/index.html` (the "Pre-call prep" switch) |
| tests | `tests/precall/` |

## Open

- **Draft wordings.** All wordings are drafts, for the domain team.
- **Budget.** The budget of 3 questions needs the domain team's sign-off.
- **The plan in the debrief.** The post-call debrief doesn't read the plan yet. It could ask "you planned to check the
  PA - did it come up?"; this is the next step.
- **Matching is by meaning, so it can miss.** "Go over the IFU with her nurses" didn't cover the staff-training barrier,
  so the barrier was still offered.
- **Latency.** Turns take 1-2 s, except two:
  - **The recap turn** waits up to 2 s for the goal's to-do when it isn't ready yet (3.7 s in one run).
  - **The last turn, when the rep adds something,** takes about 3 s, because the to-do is written after the reply.
- **To-do check limit.** The check let a singular-to-plural change through ("patient's" became "patients'").
