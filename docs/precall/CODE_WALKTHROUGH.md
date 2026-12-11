# Pre-call prep - code walkthrough

This follows **one real prep** through the code, file by file and in the order the code runs. Line numbers are for
`feat/precall` at the time of writing; the function names are the stable reference. For what the prep does and why,
see [`PRECALL.md`](PRECALL.md).

The example is the reviewer's call (rep `os_001`, Carlos, about to see Dr. Elena Marsh):

```
BOT: Hello Carlos, want to get ready for your next visit?
REP: yes, I will be seeing dr.marsh at lakeshore
BOT: I found Dr. Elena Marsh at Lakeshore Urology Associates in Chicago, IL. Is that who you're seeing?
REP: yes this the same
BOT: Here's where things stand with Doctor Marsh. On your last visit, September 22: ... I have 1 more on file -
     want the details, or shall we plan the visit?
REP: want that details as well
BOT: In September you logged the Blue Cross prior authorization still pending ... What's your main goal ...?
REP: I'll just get the info about this as well real quick
BOT: Okay. Should I put these on your plan too: the third patient's first insertion ..., and meet the office manager,
     Maureen, ...?
REP: yes
BOT: Will you also see the nurse navigator, Angela?
REP: no
BOT: Your plan for Doctor Marsh: check on the Blue Cross prior authorization ..., confirm the third patient's first
     insertion ..., and meet the office manager, Maureen, .... Anything to add before you go?
REP: yes will check whetehr they ahve any new eliguible patient as well
BOT: Added: check whether they have any new eligible patient. Your plan for Doctor Marsh: ... Good luck with the visit, Carlos.
```

---

## 1. The map

```mermaid
%%{init: {'theme': 'base', 'themeVariables': {'background': '#ffffff', 'primaryColor': '#ffffff', 'primaryTextColor': '#000000', 'primaryBorderColor': '#000000', 'lineColor': '#888888', 'textColor': '#888888', 'edgeLabelBackground': '#ffffff', 'clusterBkg': '#ffffff', 'mainBkg': '#ffffff', 'nodeBorder': '#000000', 'nodeTextColor': '#000000'}}}%%
flowchart TD
    UI["/ui page or nbq precall<br/>(thin clients)"] --> API["precall/api.py<br/>/precalls router"]
    API --> SVC["precall/service.py<br/>PrepRuntime (once per process)<br/>PrepCall (one per prep)"]
    SVC --> ENG["precall/engine.py<br/>PrepRecord · next_node · PrepEngine"]
    ENG --> BRIEF["precall/brief.py<br/>what is said from the file<br/>(no model)"]
    ENG --> COMP["core/comprehend.py<br/>the model readings"]
    SVC --> HIST["precall/history.py<br/>mock last visit"]
    SVC --> STORE["store.py visit state<br/>account_barriers.py"]
    ENG --> TREE["fixtures/jnj/precall/*_precall_tree.json<br/>questions, wordings, bridges, budget"]
```

| File | What it owns | What it does NOT do |
|---|---|---|
| `callbot/precall/api.py` | the HTTP routes `/precalls/...` and the review record (notes, export) | any conversation logic |
| `callbot/precall/service.py` | one prep's outside world: the roster match, what is on file, AE routing, the per-turn notes, saving the plan | decide the next line |
| `callbot/precall/engine.py` | the conversation: the record, the walk (`next_node`), reading a reply, folding it into the record, building the line | HTTP, storage |
| `callbot/precall/brief.py` | turning what is on file into sentences, in priority order | any model call |
| `callbot/precall/history.py` | the mock "last visit" per HCP, as the debrief's `OnFile` | anything a real debrief wrote (that wins) |
| `callbot/core/comprehend.py` | every model reading (shared with the debrief) | decide anything |
| the tree JSON | the questions, every wording, the bridges, the budget | - |

It's the same design as the debrief: **the record is the state**, a **walk over the record** proposes the next
question, **small readings** understand each reply, and **the tree** holds every wording. The model never writes a
question.

---

## 2. Start-up and starting a prep

**At server start-up** (`callbot/apps/api.py:153-163`):
- When `PRECALL_ENABLED` is true (the default), the lifespan builds one `PrepRuntime`.
- It's handed the debrief's barrier repository when the debrief also runs, so there's one repository per process.
- It warms the model clients, so the first turn doesn't pay the 9-15 s connection set-up.
- The router is included at `api.py:177-179`.

**`PrepRuntime.__init__`** (`service.py:29`) loads, once:
- the tree, through the shared `DebriefTree.load` (`core/tree.py`): the pre-call tree has the same shape as the debrief
  tree;
- the budget (`budget.max_questions`, 3);
- the mock history (`History`, `history.py:43`);
- the barrier repository;
- **its own `Comprehender`** with the pre-call **context line** (`service.py:22`, *"…who is PREPARING for an upcoming
  visit…"*). The same reading code serves both flows; only this first line of every prompt differs.

**`POST /precalls {"rep_id": "os_001"}`** → `api.start` (`precall/api.py:73`):
1. gets the rep's warm store (`s.warmer.get(rep_id)`);
2. creates `PrepCall` (`service.py:60`), which creates `PrepEngine` (`engine.py:171`) and hands it two callbacks:
   - `lookup = PrepCall._match`: the roster;
   - `load = PrepCall._load`: what is on file;
3. calls `PrepCall.open()` → `PrepEngine.open()` (`engine.py:615`) → `_next()` → `next_node()` (`engine.py:132`).
   Nothing has been asked yet, so it returns **`greet_ready`**;
4. `_say` → `_ask("greet_ready")` (`engine.py:204`) picks one of the tree's wordings and fills `{rep}`, giving
   *"Hello Carlos, want to get ready for your next visit?"*;
5. a `ReviewLog` is opened (the record behind notes and export), and the session is kept in `app.state.precalls`.

---

## 3. Every turn: the same five steps

`POST /precalls/{id}/turn` → `api._turn` (`precall/api.py:110`) → `PrepCall.turn` (`service.py:136`) → **`PrepEngine.turn`**
(`engine.py:620`):

```
turn(reply)
  1. which question is this reply read against?   (after 'hold on', the question left open - not the pause line)
  2. read(asked, line, reply)      -> PrepReading      model calls, side by side           engine.py:233
  3. fold(asked, line, reply, r)   -> the record       plain code                          engine.py:311
  4. _next(r, asked)               -> the next line    next_node + _say, plain code        engine.py:573
  5. remember the whole line said  (_spoken)           so 'this' in the next reply can point into it
```

Back in `PrepCall.turn`:
- the adverse-event **backstop** runs on the rep's words (`_route_ae`, `service.py:163`), the same fail-open keyword
  check as the debrief;
- the **notes** are built (`_notes`, `service.py:178`);
- the response carries the reply, `debrief.notes` (the key the page and CLI read), and `precall` (the brief and the
  plan, for the page's right-hand panel).

### What `read` runs (`engine.py:233`)

All of these start at the same moment on the comprehender's pool, so a turn costs about one model call of time, plus a
second look when one is needed:

| Reading (`core/comprehend.py`) | Runs | Answers |
|---|---|---|
| `events` (:390) | every reply | adverse event, product issue, patient name, "are you there?" |
| `move` (:488) | every reply | what the reply did: answers, question, off_topic, stop, resume, will_do ... |
| `waits` (:460) | every reply | is the rep still asking to wait? |
| `identity` (:541) | greeting, `id_who`, `id_not_found` | doctor, account, place |
| `match_reply` (:544) | `id_confirm_match` | CONFIRMS / SAME_DOCTOR_OTHER_PLACE / OTHER_DOCTOR / REJECTS_NO_DETAIL |
| `outcome` (:568) | questions with fixed answers | details/plan, yes/no, needs/none, done/more |
| `_route_raw` (:823) | the brief and the goal question only | which open questions or file items the reply speaks to (given the line just said, so "this" resolves) |
| `_makes_pointless` (:592) | a question the routing would skip | second look before a skip |
| `acts_on` (:842) | a file item the reply speaks to | WILL_ACT (it goes on the plan) or STATUS_ONLY (it doesn't) |
| `_ends_call` (:776) | when `move` says stop | second look before ending |

The topics given to routing come from `_topics` (`engine.py:218`): the questions still open, plus the items on file
not yet covered.

### What `fold` does (`engine.py:311`)

The steps, in order:
1. **Note the exchange:** the question asked, the bot line, and the reply into the record's `convo`. A patient name is
   never stored; it's replaced by a marker.
2. **Events:** open them. A **control** event ("are you there?", a patient name) means the reply isn't an answer: the
   question is un-asked (`_unask`, :362) and comes back.
3. **Wait** ("hold on"), or **resume / will_do** with nothing given: the question stays open.
4. **Routing hits:**
   - a question the reply already answered → `taken` (`_take`, :366);
   - a file item → `covered`, and onto the plan as a to-do only if `acts_on` said WILL_ACT.
5. **The question's own handler**, `_after_<node>`:

| Handler | What the answer does to the record |
|---|---|
| `_after_greet_ready` (:393) | ready; any doctor named → `_apply_identity` (:273) → **roster lookup** |
| `_after_id_who` / `_after_id_not_found` (:402) | the name → lookup; twice nothing → prep without notes |
| `_after_id_confirm_match` (:412) | confirmed → `_confirm` (:297) → **`_load_brief`** (:291); rejected → ask again (twice → without notes) |
| `_after_brief` (:430) | a reply that gives the plan straight away is taken as the goal |
| `_after_visit_goal` (:439) | the goal → `_goal` (:374) |
| `_after_followup_items` (:443) | "yes" → the offered items onto the plan, as to-dos |
| `_after_meeting_who` (:452) | "yes" → "see <contact>" onto the plan |
| `_after_support_needed` (:456) | a need → onto the plan |
| `_after_close` (:460) | an addition → a to-do (`_todo`, :480), then the prep is closed |
| `_after_ae_reported` / `_after_pqc_reported` (:473) | a plan note that it was, or must be, reported |

### What `_next` does (`engine.py:573`)

1. **`next_node`** (`engine.py:132`), the walk, plain code. It returns the first thing that applies:
   1. `greet_ready`
   2. an open event
   3. `pause`
   4. a stop → `close`
   5. the identity steps (`id_confirm_match`, `id_not_found`, `id_who`)
   6. `brief`
   7. `visit_goal`, the only question always asked
   8. then, while fewer than `budget` questions are asked: `followup_items` (open items not covered, `remindable` :101),
      `meeting_who` (a contact not named, `contact_to_ask` :106, compared as names by `_named` :119), `support_needed`
      (only near a procedure, `support_relevant` :127)
   9. `close`
   10. `None`, which means sign off
2. **The line.** `_prefix` (:564) is the steer-back or the requested details. `_say` (:541) fills the wording from the
   tree, plus an optional short ack ("Got it.").
3. **The brief is special.** `_brief_line` (:525) speaks at most `SPOKEN` (3) items. When nothing more is on file, the
   goal question follows in the same breath.

---

## 4. The example, turn by turn

**"yes, I will be seeing dr.marsh at lakeshore"** (asked: `greet_ready`)
- **Readings:** `identity` returns *Dr. Marsh / Lakeshore*, and `outcome` returns *yes*.
- **Lookup:** `_after_greet_ready` → `_apply_identity` → `PrepCall._match` (`service.py:81`). That's a fuzzy match (80
  or better) on the rep's own HCPs and aliases, giving `hcp_us_01`, Dr. Elena Marsh, Lakeshore Urology Associates,
  Chicago, IL.
- **Next:** `next_node` → `id_confirm_match` → *"I found Dr. Elena Marsh at Lakeshore Urology Associates in Chicago,
  IL. Is that who you're seeing?"*

**"yes this the same"** (asked: `id_confirm_match`)
- **Reading:** `match_reply` returns CONFIRMS → `_confirm` → `_load_brief("hcp_us_01")`.
- **What's on file:** `PrepCall._load` (`service.py:98`):
  - Is there a **visit file a real debrief wrote** (`store.get_visit_state`)? If so it wins. If not, the **mock
    history**: `History.for_hcp` → `to_onfile` (`history.py:25`), which turns `days_ago` into dates so it never ages
    out.
  - The **account's barriers:** `PrepCall._barriers` (`service.py:115`) → `BarrierRepository.for_visit(...,
    cooldown_days=0)`, under the speak rules, with each `say` checked by `_names_a_patient` (`core/safety.py:20`).
- **The brief:** `brief.items` (`brief.py:70`) orders it, giving patients, scheduling (the insertion on the 14th),
  commitment (Maureen), and account_barrier (the Blue Cross PA).
- **Next:** `next_node` → `brief` → `_brief_line`:
  - `brief.opening` (:106) gives *"Here's where things stand with Doctor Marsh. On your last visit, September 22:"*.
  - `brief.sentence` (:91) renders each item through the tree's bridges: `item_patients`, `item_scheduling` ("Coming
    up: …"), and `item_commitment_mine` ("You planned to …"). "You" is used only because the rep logged it.
  - One more item is on file, so the line ends with `brief_more`: *"I have 1 more on file - want the details, or shall
    we plan the visit?"*

**"want that details as well"** (asked: `brief`)
- **Reading:** `outcome` returns *details*. Routing ran too (the brief is a routed question), but a request for the
  details never puts an item on the plan (`fold`).
- **Line:** `_prefix` → `_details_line` (:535) gives *"In September you logged the Blue Cross prior authorization …"*
  (`account_barrier_mine`, dated because it's the rep's own note). `next_node` → `visit_goal` → *"What's your main goal
  with Doctor Marsh this time?"*
- **Remembered:** the **whole** line said (details + question) is kept as `_spoken`.

**"I'll just get the info about this as well real quick"** (asked: `visit_goal`)
- **Routing:** `_route_raw(topics, reply, said_before=<the whole line just said>)` files the reply under
  `barrier:bar_01a`, because "this" means the PA just read out. `acts_on` returns WILL_ACT, so `fold` puts *"check on
  the Blue Cross prior authorization still pending for the first two patients"* on the plan (`_TODO`, `engine.py:33`).
- **The goal:** `_after_visit_goal` → `_goal` keeps the rep's words as a raw goal and **starts its to-do in the
  background**: `as_action(words, about=<the line>, already=<the PA to-do>)`. The model answers NONE ("nothing beyond
  the PA"), so the vague sentence won't be read back.
- **Next:** `next_node` → `followup_items`: `remindable` gives the two items not covered → *"Should I put these on your
  plan too: …"*

**"yes"** → `_after_followup_items` puts both on the plan. **"no"** to `meeting_who` puts nothing on it.

**At `close`:** `_say("close")` → `_recap` (:509):
- `_settle_goal` (:489) takes the background to-do if it's ready (up to 2 s): **ok** replaces the raw words, **none**
  drops the goal, and **fail** keeps the rep's words, said as theirs ("you said: …").
- The plan is then read as to-dos: `plan_recap` → *"Your plan for Doctor Marsh: …. Anything to add before you go?"*

**"yes will check whetehr they ahve any new eliguible patient as well"** (asked: `close`)
- **The to-do:** `outcome` returns *more* → `_after_close` → `_todo` (:480) → `as_action` (`core/comprehend.py:857`):
  1. the **speaker** model writes *"Check whether they have any new eligible patient"*;
  2. it's checked for no question mark, at most 16 words, and the compliance guard;
  3. then **`_same_task`** (:888) checks it's the same action, nothing added, and uncertainty kept.
  - **Why its own check:** the debrief's restatement check (`_check`) rejected correct to-dos for "removing *will*".
- **Sign-off:** `next_node` → `None` → the line names the addition (`added_what`), reads the final plan, and signs off
  → `_finish`.

**`POST /precalls/{id}/end`** → `PrepCall.end` (`service.py:204`):
- **Saving:** only for a **confirmed, roster-matched** HCP, the plan is merged into that HCP's visit state as
  `OnFile.plan` (`core/record.py:126`). The debrief's fields are never replaced.
- **What it returns:** the `interaction`-shaped log (the plan as commitments), so the review record and the exports
  look like the debrief's.

---

## 5. The tree file

`fixtures/jnj/precall/inlexzo_os_precall_tree.json` is in the same shape as the debrief tree, so `DebriefTree.load`,
the readings and the events work unchanged.

| Key | What the prep uses it for |
|---|---|
| `frame` | every node, `id` → `ask` (wordings, with slots like `{rep}`, `{dr}`, `{items}`, `{contact}`) and `outcomes` (for the `outcome` reading) |
| `questions` | `asks_for` per question: what routing and the second look are told the question asks for |
| `bridges` | every sentence that isn't a question: the brief's openings and items, `plan_recap`, `plan_goal`, `added_what`, `signoff`, `steer_back` … |
| `events` | which events are read and which node follows them up (`ae_reported`, `no_identifiers`, `presence_repeat`, `pause`) |
| `moves` | the labels `move` chooses from |
| `budget.max_questions` | how many questions after the brief (the goal included) |
| `branches` | empty: the prep's walk is `next_node` in `engine.py`, not a branch walk |

**To change a wording:** edit the tree. **To add a question:** add a frame node, its `asks_for`, an `_after_<node>`
handler, and its place in `next_node`.

---

## 6. Tests

| Test | What it proves |
|---|---|
| `tests/precall/test_precall_brief.py` | the brief's order, freshness and speak rules ("you planned" only for the rep's own note, a detection as a question); the mock history never ages out and names no patient; `next_node`'s skips and budget |
| `tests/precall/test_api_precall.py` | over HTTP with scripted readings: a full prep with history; a question already answered isn't asked; first visit; a name not in the roster; "hold on"; an adverse event; **"this" after the details puts the PA on the plan and the ending says what was added**; a status report isn't a to-do; pre- and post-call on one server |

```bash
PY -m pytest tests/precall
```

---

## 7. Adding brands and roles

The prep is tree-driven, but a few things are still written for the one tree we have today (INLEXZO / OS). These are
the places to make per-tree when a second tree arrives:

| Where | What is specific | Make it |
|---|---|---|
| `service.py:21` `TREE` (and `config.py` `precall_tree_path`) | one tree path | one tree per (brand, role), chosen by the rep's role, as the debrief's trees are |
| `service.py:22` `CONTEXT` | "a urologist about INLEXZO" in every reading's first line | a `context` field in the tree |
| `brief.py:22` `_PHASE_WORDS` | "on INLEXZO" in the patient line | from the tree (`phases`) or a brief bridge |
| ~~`api.py` `start` / `reps`~~ | done: the brand label now comes from the tree's `product_id` (`_brand`) | - |
| `history.py:15` `HISTORY` | one mock-history file | one per tree (or none, once real visit files exist) |

Nothing else in the engine names a brand. The questions, wordings and budget already come from the tree.
