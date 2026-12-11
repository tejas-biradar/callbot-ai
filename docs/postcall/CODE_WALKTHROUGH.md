# Code walkthrough: the debrief core

For engineers joining the project. It follows one call through the code, from the HTTP request to the call log, and
then covers the supporting pieces: the tree file, the backend, account barriers, safety, tests and tools.

What the product does and why it is built this way: `docs/postcall/DEBRIEF_SOLUTION_DESIGN.md`. Setup and the HTTP API:
`README.md`. This document is about **where things are in the code**.

The debrief core lives in `callbot/postcall/` and is switched on with `DIALOGUE_CORE=debrief` in `.env`. The rest of
`callbot/` (the dialogue manager, phraser, surfacer, query graphs) is the first ("legacy") core; the HTTP API serves
either one.

---

## 1. The map

| File | Lines | What it holds |
|---|---|---|
| `callbot/core/tree.py` | ~240 | `DebriefTree`: loads the domain team's tree file; nodes, branches, events, wordings, question definitions |
| `callbot/core/record.py` | ~420 | `VisitRecord` (everything known about the visit) and the Pydantic schema of every model reading |
| `callbot/core/comprehend.py` | ~960 | `Comprehender`: every model call ("reading"), the cache, the reading log |
| `callbot/postcall/engine.py` | ~890 | `fold` (a reply into the record), `hear_for` (the memory), `DebriefEngine` (one call: read, decide, say) |
| `callbot/postcall/policy.py` | ~250 | `next_node` (the tree walk) and `decide` (the walk plus the memory) |
| `callbot/core/conditions.py` | ~140 | the condition language wordings and questions use (`said:`, `outcome:`, `barrier:` ...) |
| `callbot/postcall/inventory.py` | ~150 | every wording the bot may say, rendered with slots; matches a spoken line back to its question |
| `callbot/postcall/service.py` | ~530 | `DebriefRuntime` (per process) and `DebriefCall` (per call): roster lookup, safety routing, write-back |
| `callbot/postcall/corpus.py` | ~100 | reads the domain team's 1,407 scripted calls (for the gates) |
| `callbot/account_barriers.py` | ~160 | `BarrierRepository`: barriers documented at accounts, one per process |
| `callbot/apps/api.py` | | the FastAPI service; delegates every call endpoint to `DebriefCall` when the core is `debrief` |
| `callbot/apps/review.py`, `callbot/apps/web/` | | the server-side call record and export; the `/ui` validation page |
| `fixtures/jnj/postcall/inlexzo_os_tree.json` | | **the tree**: the domain's questions, wordings, outcomes, conditions |
| `fixtures/jnj/accounts/inlexzo_os_accounts.json` | | synthetic US accounts, urologists and documented barriers |

Two rules hold everywhere and explain most of the code's shape:

1. **The model never writes a question.** Every question is a wording from the tree. Models only *read* (classify,
   extract, judge); the only generated speech is a short restatement, checked before it is used.
2. **Nothing is acted on without proof.** A reading that changes the record or the next line must quote the rep's own
   words, and costly decisions (skip a question, end the call, pass over a barrier) get a separate second look.

---

## 2. One call, end to end

### 2.1 Start: `POST /calls`

`apps/api.py` creates a `DebriefCall` (`service.py:DebriefCall.__init__`) with:

- the process-wide `DebriefRuntime` (`service.py:DebriefRuntime`): the tree, the inventory, the `Comprehender` with its
  three model clients (reader, speaker, memory), and the `BarrierRepository` when enabled. It is built once at start-up;
  `warm_up()` sends one tiny request per model client so the first rep does not pay the connection set-up;
- the rep's store (`store.py`, per rep, from `warming.py`): the roster, the visit files, the Flow NBQ stage.

`DebriefCall.open()` calls `DebriefEngine.open()`, which runs the walk once (`_next`) and returns the greeting: the
tree's `greet_ready` wording with the rep's first name.

### 2.2 A turn: `POST /calls/{id}/turn`

```
apps/api.py  ->  DebriefCall.turn(text)                       service.py
                   DebriefEngine.turn(reply)                  engine.py
                     1. fold(record, tree, comprehender, ...)     read the reply, update the record
                           Comprehender.read(...)                 comprehend.py: the readings, two waves
                     2. _next(reading, reply)
                           decide(record, tree, env, ..., hear)   policy.py: which question next
                              next_node(...)                      the tree proposes
                              hear_for(...)                       engine.py: the memory decides
                           _say(node_id, reading, reply)          engine.py: build the spoken line
                   safety routing, turn notes, latency            service.py
```

#### Step 1: read the reply (`engine.py:fold` -> `comprehend.py:Comprehender.read`)

`fold` takes the question just asked and the rep's reply. It works out which question the reply is read against
(`_read_against`: after a pause or a presence check it is the question still pending), then calls
`Comprehender.read`.

`read` runs several **small, scoped readings in parallel**, each one narrow question with a Pydantic schema from
`record.py`:

| wave 1 | what it answers |
|---|---|
| `events` | adverse event, product issue, patient identifier, hold on, presence check, cut-off reply ... |
| `move` | what the reply does: answers, more_info, correction, question, off_topic, stop, resume, will_do |
| the node's own reading | `outcome` (its closed answers), `placement` (patients at the opener), `identity`, `match_reply` |
| `answers` | did it answer an open question |
| `waits`, `said`, routing (`_route_raw`) | still asking to wait; facts stated; later questions it already speaks to |

| wave 2, only when needed | |
|---|---|
| second looks | `_is_identifier`, `_makes_pointless`, `_eligibility_established`, `_ends_call`, ... |
| `asks_about` | what kind of question the rep asked back |
| `reflect` | the short "Noted - ..." restatement, then `_faithful` checks it |

Everything is merged into one `TurnReading` (`record.py`). Rules applied inside `read`, worth knowing:

- a `stop` is kept only if `_ends_call` finds the rep's own words asking to end the call;
- a question whose tree entry says `no_outcome_unless_answered` gets no outcome from a reply that is a question back,
  a wait, an aside or a stop;
- a move outside the tree's moves becomes `answers`.

Back in `fold`, each step owns one concern:

| function | what it does |
|---|---|
| `_begin` | bookkeeping on the line just asked |
| `_raise_events` | events to follow up now (an adverse event, a hold on) - never the content |
| `_only_flow` | "hang on" / "okay, go ahead" / "sure, one sec": nothing to record; the question stays open |
| `_take_content` | corrections, patients, volunteered answers, the answer itself |
| `_take_identity` | who was visited, the roster verdict (the rep's word wins: `_rep_wins`), other physicians |
| `_take_closure` | ready, confirmed, closed |

The conversation is kept word for word in `record.convo` (a patient identifier or small talk is replaced by a marker
before it is stored: `_memorable`).

#### Step 2: decide the next question (`policy.py:decide`)

`next_node` is a **pure walk of the tree over the record**, no model: the ready check, an event just raised, a
question asked but not answered (once more), identity (`_identity`, `_as_provided`), the broad opener, then the
branches whose `applies` rule holds for the record (`_walk`: each node once, in the domain's order, depth through
`when`, conditions through `needs`), then documented account barriers (`_account_barrier`), then the close.

`decide` wraps it with **the memory**. For each question the walk proposes, `hear_for` (engine.py) asks
`Comprehender.hear`: what has the rep ALREADY said to this question anywhere in the call? The answer is nothing, part
or all, with the rep's words (words not found in the rep's own lines count as nothing), plus whether they ruled out
what the question presumes. Then:

- premise ruled out -> not applicable, recorded with the rep's words, **said back**;
- all given (and a second look agrees) -> taken as answered, the words filed under it, **said back**;
- otherwise -> asked, and the line may build on what was heard ("You mentioned ...").

Nothing is skipped silently: what was taken or dropped goes into `record.say_back` and is spoken on the next line, so a
wrong reading can be corrected.

`hear_ahead` starts the memory readings for the likely next questions while the reply is still being read (a latency
optimisation; the same readings, earlier). `_aim_after_wave1` re-aims them once the first wave knows the branch.

#### Step 3: say it (`engine.py:DebriefEngine._say`)

The line is built from data, in this order:

1. a prefix about the reply just heard (`_prefix`): a restatement, "I've corrected that", a steer back, a barrier
   status;
2. what must be said back (`_heard_prefix`) and what the last visit left on file (`_file_prefix`);
3. the question itself: the most specific wording whose conditions the record confirms (`tree.tiers`,
   `inventory.render`), with slots filled (`_slots`: the doctor's name, counts, barrier text);
4. at the close, the recap (`record.recap`).

Special cases: `will_do` -> "Go ahead." and wait; a question back -> the tree's clarification plus the question's
short form (`_clarify_line`, `_short`); a re-ask -> "Coming back to my question - ...".

### 2.3 End: `POST /calls/{id}/end` -> `DebriefCall.end`

The record **is** the call log:

- an `Interaction`: the recap the rep confirmed, the barriers raised, the rep's words per question (with corrections
  marked), what was not asked and why, the adverse-event flag, next-visit commitments;
- the Flow NBQ stage derived from the record (`record.stage`, the tree's `persist` map);
- the visit file for the next call with this doctor (`_save_file`, merged onto whatever is stored at write time);
- updates to documented account barriers (`_write_barriers`).

A doctor not on the roster gets an unmatched visit: no HCP record and no stage are touched.

---

## 3. The tree file

`fixtures/jnj/postcall/inlexzo_os_tree.json` drives the whole conversation. Loaded by `tree.py:DebriefTree.load`.

| key | used by |
|---|---|
| `frame` | questions every call can ask: ready, identity, opener, safety follow-ups, account barriers, close |
| `branches` | groups of questions with an `applies` rule (`has` / `any` / `lacks` over patient phases and flags) - `policy._walk` |
| node fields | `ask` (wordings), `level` (richness), `when` (parent outcomes that open it), `needs` (what the question presumes), `builds_on` (what each wording assumes), `outcomes` (closed answers) |
| `questions` | per question: `asks_for`, `premise`, `parts`, `clarify`, `short`, and flags such as `answered_by_outcome` - read by the memory and `_say` |
| `events`, `moves` | what `events` and `move` choose from (the prompts are built from these definitions) |
| `facts` | things a rep may state that later wordings build on |
| `bridges` | the glue the bot says: acknowledgements, say-backs, pause, recap, sign-off |
| `persist`, `recap` | record -> Flow NBQ stage; what the recap reads back |
| `draft_wordings` | engineering wordings awaiting domain approval (used only as a fallback) |

**Conditions** (`conditions.py:holds`): `said:<fact>`, `outcome:<node>=<v>`, `answered:<node>`, `event:<e>`,
`phase:<p>`, `flag:<f>`, `known:<field>`, `single:<phase>`, `on_file:<...>`, `barrier:<n>[_mine|_doctor|_dated]`,
`not:`, `a|b`. A wording is said only when the record confirms every condition it names; `problems()` validates a
condition against the tree (used by the authoring tests).

To add a question: add a node to the right branch with its wordings and conditions, and its `asks_for` under
`questions`. The unit tests (`tests/postcall/test_debrief_core.py`) check that every condition names something that exists
and that every question can always be said.

---

## 4. The backend and memory across calls

- **Roster** (`store.py`, per rep): reps, doctors, accounts. `DebriefCall._match` finds the doctor the rep named
  (fuzzy name match over the rep's own HCPs); `_lookup` is the visited doctor's lookup and also loads the visit file
  and binds barriers. `_lookup_name` looks up other physicians without loading anything.
- **Visit file** per (doctor, product): `record.py:OnFile`, stored with `store.get_visit_state` / `set_visit_state`
  inside the store's backend-neutral state document (file snapshot, SQLite or Postgres). It is an expectation, never an
  answer: counts are read back at the opener, open items before their question.
- **Every fact carries provenance** (`FileEntry`: words, the short spoken form, date, rep, call).

---

## 5. Documented account barriers

Design: `docs/ACCOUNT_BARRIERS.md`.

- `account_barriers.py:BarrierRepository`: seeded from the fixture, one per process (not per rep), status and history
  persisted to `DEBRIEF_BARRIER_STATE`. `for_visit` filters (open, speakable, fresh, not past `review_by`, not in the
  rep's cooldown) and orders them; `record` appends a history entry and applies the status rules.
- `service.py:_bind_barriers` binds up to `DEBRIEF_BARRIERS_PER_CALL` barriers to the tree's two slot nodes
  (`account_barrier_1`, `_2`) in `record.account_barriers`.
- `policy.py:_account_barrier` proposes a bound barrier right after the identity (`early=True`, before `opener_broad`) or before the close, only on a confirmed identity; a barrier deferred up front comes back once before the close. The follow-up budget (`next_node`, `_exempt`) and the explicit patient question (`patients_check`) are in the same file (docs/postcall/DOMAIN_FLOW.md).
- `engine.py`: `question_for` shows each reading the barrier's own words; `_barrier_said_back` and
  `_barrier_taken_line` say the status that will be written; `hear_for` passes a barrier over only when the rep stated
  where it stands AND `Comprehender.about_item` confirms the words are about that item.
- `service.py:_barrier_updates` / `_write_barriers` write the outcome back; `GET /accounts/{id}/barriers` reads them.

---

## 6. Safety

- **Adverse events**: the `events` reading on every reply; `DebriefCall.turn` also runs the fail-open backstop
  (`compliance.detect_adverse_event`) and routes to the safety queue (`ae_sink`) on the turn it is heard.
- **Patient identifiers**: never stored (`engine._memorable`); `service._names_a_patient` is a second, independent
  check before anything durable is written.
- **Generated speech**: the restatement passes the compliance guard and `_faithful`; a failure falls back to the rep's
  own words or a plain line.
- **Failed model calls** are counted (`comprehend.FAILURES`, `failure_report`); a failed call reads as an empty answer,
  so every gate prints `*** INVALID RUN ***` when any call failed.

---

## 7. Models and configuration

All in `.env` (`config.py:Settings`). Roles used by the debrief core: `CLASSIFIER_*` (the reader), `MEMORY_*` (the
memory reading), `SMALL_*` (the restatement), `LARGE_*` (offline judging and test generation). Providers are pluggable
(`llm/openai_client.py`, `llm/factory.py:build_llm_from_settings`): OpenAI, Azure, MiniMax, Google, Anthropic, mock.
Development runs on MiniMax-M3; validation on OpenAI.

Readings are cached per model in `.debrief_cache/readings.<model>.jsonl` (by prompt), so the gates re-run cheaply.
`Comprehender.log_path` switches on the reading log used to build training data (off in the service).

---

## 8. Tests and tools

| | |
|---|---|
| `pytest` | offline, mock models (`tests/conftest.py`). Debrief core: `tests/postcall/test_debrief_core.py`, `test_account_barriers.py`; over HTTP: `tests/postcall/test_api_debrief.py`, `test_api_account_barriers.py` |
| `postcall/tools/replay_eval` | the script gate: next-question agreement with the domain's scripts |
| `postcall/tools/deviation_eval`, `deviation_random`, `grounding_eval`, `live_judge_eval` | off-script behaviour, false claims, a model-played rep (sealed sets are reported only) |
| per-reading evals | `answers_eval`, `filing_eval`, `outcome_eval`, `identity_eval`, `facts_eval`, `recap_eval` |
| `postcall/tools/barrier_check`, `barrier_wording_eval` | account barriers: 29 live scenarios in reps' wording; the wording judged in context |
| `postcall/tools/debrief_call_check` | one live call over HTTP |
| `postcall/tools/latency_profile`, `load_check` | where a turn's time goes; concurrency with a fake model |
| `apps/nbq`, `/ui` | the domain team's tools: chat, run scripts, export |
| `postcall/tools/reading_replay`, `training/` | the logging replay and the training data for in-house models (`training/README.md`) |

Commands for each: `CLAUDE.md` ("Run") and `README.md`.

---

## 9. Where to start reading

1. `fixtures/jnj/postcall/inlexzo_os_tree.json`: skim the frame, one branch and the `questions` block.
2. `record.py:VisitRecord` and `TurnReading`: the state and one turn's reading.
3. `engine.py:DebriefEngine.turn` -> `fold` -> `_next` -> `_say`.
4. `policy.py:next_node`, then `decide`.
5. `comprehend.py:Comprehender.read`, then `hear`.
6. `service.py:DebriefCall.turn` and `end`.

Run one call yourself: `python -m callbot.apps.api` with `DIALOGUE_CORE=debrief`, open `http://127.0.0.1:8000/ui`,
and read the per-turn notes, which name the question asked and how each reply was read.
