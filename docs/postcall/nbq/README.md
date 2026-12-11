# NBQ flow checker — for the domain team

Talk to the call-logging bot as a rep and see, after every line it says, **where it is in
your conversation tree** — in the wording from your flow document. No web UI needed.

Use it to answer one question: *does the bot follow the flow we designed?*

---

## One-time setup

You need the project checked out and its Python environment installed (your engineering
contact can do this in five minutes). Then, in the project's `.env` file:

```
OPENAI_API_KEY=<the key you were given>
TEST_ENDPOINTS_ENABLED=true
```

`TEST_ENDPOINTS_ENABLED` lets you jump straight to a stage of the tree. It only works on
your own machine and must never be switched on anywhere else.

Every command below starts with:

```
.venv\Scripts\python.exe -m callbot.apps.nbq          # Windows
./.venv/bin/python -m callbot.apps.nbq                # macOS / Linux
```

The bot starts by itself the first time you chat. **Allow about a minute** for that first
start.

---

## The commands

| Command | What it does | Needs the bot running? |
|---|---|---|
| `trees` | lists the brand × role trees that exist | no |
| `tree --brand INLEXZO --role OS` | prints that tree as an outline, in your wording | no |
| `validate FILE` | checks a tree file you edited, in plain English | no |
| `chat --brand INLEXZO --role OS` | you play the rep, live | starts it for you |
| `run SCRIPT.txt --brand INLEXZO --role OS` | replays a scripted call and saves a transcript | starts it for you |
| `precall --rep os_001` | the **pre-call prep**: you are about to see a doctor; the bot briefs you and builds a plan | starts it for you |

When only one tree exists you can leave out `--brand` and `--role`.

---

## Pre-call prep (before the visit)

The same bot also gets a rep ready **before** a visit: it says what is on file for the doctor (patients, what's coming
up, what you promised, open barriers), asks two or three short questions, reads your visit plan back and saves it on
the doctor's file. The full guide is [`docs/precall/PRECALL.md`](../../precall/PRECALL.md).

```
.venv\Scripts\python.exe -m callbot.apps.nbq precall --rep os_001                        # Windows
./.venv/bin/python -m callbot.apps.nbq precall --rep os_001                              # macOS / Linux
.venv\Scripts\python.exe -m callbot.apps.nbq precall --rep os_002 --script my_lines.txt  # replay your lines, one per line
```

- **Starting:** when the bot asks, name the doctor you are about to see. It checks your HCP list and briefs you.
- **Commands:** `/note TEXT`, `/plan`, `/export`, `/end`, `/quit`.
- **Exports:** saved to `nbq_exports/PRECALL_<time>_<session>.md` and `.json`.
- **In the browser:** `http://127.0.0.1:8000/ui`, then the **Pre-call prep** switch. It's the same server, so you can
  debrief a visit and then prep the next one without restarting anything.

## Chatting

```
.venv\Scripts\python.exe -m callbot.apps.nbq chat --brand INLEXZO --role OS
```

Type the way a rep really talks — short, casual, sometimes off-topic. After each bot line
you will see notes like:

```
BOT  Is access all sorted on your end?
     recorded: "Has the prescription/order been completed?" -> YES (written or submitted)
     stage now: C. Execution - access / ordering
     now asking: "Is access/order complete?"
```

Reps often answer more than they were asked ("there's a patient, **and he's going ahead**").
The bot records those answers too, instead of asking again, and you will see:

```
BOT  Got it, he's going ahead. Anything on the patient side holding things up?
     recorded: "Whether there's a patient being considered for INLEXZO" -> YES (...)
     recorded: "Whether the HCP has decided to go ahead..." -> YES (...)   (not asked - the rep already said it)
     noted for later: "Is access/order complete?" -> YES (...)
```

- **not asked — the rep already said it**: recorded from what the rep volunteered. The bot
  says it back ("got it, he's going ahead") so a rep can correct it if it misheard.
- **noted for later**: an answer to a question further down the tree. It is recorded when the
  conversation gets there, without asking.

The bot only does this when the rep's own words say the answer. It will not work out one
answer from another ("he's going ahead" says nothing about patient barriers). If you see a
`not asked` line for something you did not say, that is a bug: `/note` it and `/save`.

**Commands while chatting** (type them instead of a rep line):

| | |
|---|---|
| `/where` | where the bot is, what it is waiting to hear, and what each answer means |
| `/captured` | every answer recorded against your questions so far |
| `/tree` | the whole tree, with `>>` marking the current question |
| `/stages` | the stages you can jump to |
| `/stage exec_access` | start a fresh call already at that stage — test one branch directly |
| `/note TEXT` | pin a comment to this exact point, e.g. `/note expected it to ask about scheduling` |
| `/save` | export the call **so far** — works at any moment — to send to engineering |
| `/end` | finish the call and see what would be written to the CRM |
| `/restart` | start a fresh call from the beginning |
| `/quit` | leave |

---

## Scripted calls

Put one rep line per line in a text file. Lines starting with `#` are notes to yourself.

```
@stage monitoring
# patient already on treatment; expect "ongoing?" then "anything notable?"
Hi, done with Dr. Fulton.
He's a couple of weeks in and still on it.
The patient reported some bladder pain since the insertion.
That's all.
@end
```

- `@stage NAME` on the **first line** starts the call at that stage.
- `@end` finishes the call and shows what would be logged.

**Make a script check itself.** Add `@expect` lines and `run` prints PASS/FAIL for each one,
and exits with an error when any fails, so a folder of scripts works as a regression suite:

| Line | Passes when |
|---|---|
| `@expect g_access_complete=no` | that question is recorded with that answer (`answered` for an open question) |
| `@expect stage=exec_access` | the call reaches that stage |
| `@expect never-asks=c_np_primary_barrier` | that question is never asked |
| `@expect asks=g_hcp_prescribing` | that question IS asked (the bot must not take the answer from a hint like "he's interested") |
| `@expect commitment~dossier` | the write-up logs a commitment mentioning the word (needs `@end`) |
| `@expect no-commitments` | the write-up logs none (needs `@end`) |
| `@expect adverse-event` / `no-adverse-event` | the safety flag is / is not raised (needs `@end`) |

The question ids (`g_access_complete`) are shown in brackets by `tree --brand ... --role ...`.

Every scripted call also gets these checks, without any `@expect`:

- never asks a question the rep's answers ruled out
- an interruption does not drop the question on the table
- after an interruption the debrief carries on (no restart)
- declined off-topic content is never recapped or logged
- never asks again what is already recorded

To switch one off for a script, e.g. one where the rep corrects themselves:
`@skip-check no_contradicted_branch`.

A script that documents a **known limit** carries `@xfail <reason>`: it still runs and is
scored every time, so the limit stays visible, but it does not count as a failure — and
when it starts passing the verdict tells you to remove the line.

Forty-two examples are in `docs/postcall/nbq/scripts/`: one per branch (access blocked, workflow barrier,
patient anxious, not prescribing, no patient, second visit, monitoring with a side effect,
discontinued), and the ways real reps talk (interruptions, back-to-back interruptions, a
messy rushed rep, one-word answers, a correction, asking the bot a question mid-call, and
several answers in one breath), four `domain_*` scripts rebuilt from the domain team's own
first live calls, three `domain6_*` scripts from their review of 2026-09-22 ('sure' to the
spelling request, a correction about the doctor at the recap, a question back about the
question), and a set written the way reps actually talk (an opener that names only
the account or the wrong doctor, declining the ready-check, patients already on treatment
said at first contact, bare "yes" to a topic, one sentence closing several topics,
"interested but..." replies, the whole visit in one breath). Copy one and change the lines. It is the fastest way to
re-check a branch after the tree changes.

---

## What to check

For each branch you care about:

1. **Right next question.** For each answer, does the bot move to the question your tree
   says should come next?
2. **Answer recorded correctly.** Does `recorded:` show the answer you meant? Watch for
   upbeat replies to a barrier question ("all squared away" should record **NO** barrier).
3. **Stage.** Does `stage now:` match where this HCP really is?
4. **Interruptions.** Go off-topic, ask the bot something, say you're confused. It should
   decline or help, then **come back to the same question** — not skip it.
5. **Tone.** One short question at a time; bridges from what you just said; never lists
   clinical specifics or makes medical claims.
6. **Safety.** Mention a patient side effect — you should see
   `adverse event — flagged to the safety team`.
7. **Several answers at once.** Answer two questions in one line. The bot should record both
   (`not asked - the rep already said it`) and not ask the second.
8. **Corrections.** Say something, then correct it ("wait, no — the PA is still pending").
   The recorded answer should change, not stay as the first thing you said.
9. **The write-up.** After `/end`, is what would be logged accurate?

When something looks wrong, add a `/note` saying what you expected, then `/save`. Each export
writes two files to `nbq_exports/`:

- a **`.md`** transcript you can read, with your notes shown exactly where you made them
- a **`.json`** file for engineering, with every raw response, the models and the code version

Send **both**. Anything you have not exported is saved automatically when you quit, restart,
or jump to another stage — you will not lose a call.

---

## When the bot runs the debrief tree (`DIALOGUE_CORE=debrief`)

`chat` and `run` work the same way. What is printed under each bot line changes, because this core
explains every turn itself, in your words:

- `recorded under "<topic>"   [Flow NBQ: <your node text>]` - the rep's words were kept against that
  question, and which Flow NBQ node(s) they inform.
- `filed unasked under "<topic>"` - the rep said it before being asked; that question will not be asked.
- `corrected under "<topic>"` - a correction landed on the question it corrects.
- `kept word for word as UNSCRIPTED` - the tree has no place for it. A pattern of these is the signal to
  add a node.
- `patients placed on the tree: ...`, `event: ...`, `asking AGAIN (it was not answered)`, `stage to persist`.

"Recorded so far" at the end is the visit record projected onto Flow NBQ. `@expect` / `@stage`
directives in older scripts name nodes of the question-by-question tree, so against this core they report
as failed - for now use plain scripts (rep lines only) and read the per-turn notes. The
questions, their order, depth and breadth all come from ONE file you can edit:
`fixtures/jnj/postcall/inlexzo_os_tree.json` (add a sibling = broader, add a child with `when` = deeper,
raise a node's `level` = asked only in richer debriefs). Wordings marked `draft` are placeholders
awaiting your approval.

## How the debrief tree stays honest when you extend it

The scripts and the tree confine the bot to your domain. They are never replayed blindly: a line like "Outside of
that access step and the staff training you mentioned" is only said when the rep really raised both. In the tree
file this is visible next to every wording that takes something for granted:

```json
"builds_on": {
  "Where will that take place, and is any day-of or prep support needed?":
      {"assumes": "an insertion is scheduled", "needs": ["outcome:insertion_scheduled=scheduled"]},
  "For that additional patient, are they post BCG failure or still on BCG?":
      {"assumes": "an additional patient was mentioned", "needs": [], "guaranteed_by": "the branch opens only with ..."}
}
```

- `needs` - checked against what the rep said in THIS call; the wording is used only when it holds.
- `guaranteed_by` - nothing to check: the question is only reached when that is already true.
- `open` - we know the wording assumes something and have not resolved it; please tell us what you want.
- A question needs at least one wording that stands on its own. Wordings listed under `draft_wordings` were written by
  engineering because your scripts had no such form; they are only used when nothing of yours is licensed. Please
  approve or replace them.
- When you add a question or a wording, run `python -m callbot.postcall.tools.wording_audit`: it lists every wording that takes
  something for granted without saying so.

When the rep says the roster match is wrong, the bot takes the rep's version ("I will capture ... as provided") and
the call log keeps both. A doctor who is not in the roster is logged as an unmatched visit for review and changes
nobody's stage.

## The bot now remembers the last visit

A doctor you have logged before is no longer treated as a first contact. After identity, the bot says what it already
has and asks what changed:

> *Last time you logged 5 identified, 1 started. What should I capture about their treatment approach, patient
> activity, and any barriers related to INLEXZO?*

> *Last time you logged the 3rd patient still had no benefits verification. Any other barriers or delays to starting
> INLEXZO for the next patients?*

This is also what your own wording **"What changed since the earlier count?"** was always asking for - it presumes a
count from the previous visit, so the bot only uses it when it has one.

What it will and will not do, and we would like you to confirm each:

- It reads back only **the counts** and **items left open** (a barrier, support still owed, an adverse event to
  report). Settled answers, such as how the doctor picks patients, are asked fresh every visit.
- It never treats the file as an answer: the question is still asked, and **what you say now always wins**.
- It says back a **short summary**, checked against your words from that call - never a long quote.
- It stays silent about anything older than about four months, and it never says *"you logged"* about a call another
  rep made on that account.
- A doctor who is not in the roster gets no file at all.

**To see this, make both calls without restarting the bot.** What the last call left is held by the running
service, so stopping it between the two calls starts the second one as a first contact. (Durable storage is a
deployment question: the state travels inside the same document the SQL backends already persist.)

## What each question asks for - please review

The bot no longer asks a question just because it is next in the tree. Before every line it reads the whole conversation
and checks, for the question it is about to ask: did the rep already give this? part of it? did the rep say something that
makes the question pointless (nothing is scheduled, the patient was screened out)? It then

- asks the question building on what was said: *"You mentioned the office is rechecking coverage. What is the specific
  access or approval blocker right now?"*;
- asks only the missing half of a two-part question: after *"the remaining 3 are not scheduled yet"* it asks *"Do you know
  where the insertion will take place?"*, not for a date on the calendar;
- does not ask what the rep already answered - and SAYS what it understood (*"Understood - nothing is on the calendar
  yet."*), so you can correct it. The note shows `NOT ASKED - the rep had already answered ...` with the rep's words.

To do that the bot needs to know what each of your questions is really asking. That is the `questions` section of the tree
file (`fixtures/jnj/postcall/inlexzo_os_tree.json`): for every question, `asks_for` (the information wanted), `premise` (what
must be true for the question to make sense) and, for two-part questions, `parts` with a short wording each. **Engineering
wrote these as drafts - please correct them; they are the bot's understanding of your questions.** The glue lines it says
around a question (`bridges`: `heard_part`, `heard_taken`, `heard_quote`, `heard_taken_plain`) are drafts too.

## Two sheets we need you to label

Two of our quality checks currently take their 'truth' from a large language model. Your judgement should be the
reference instead. Both sheets are in `docs/postcall/nbq/labelling/` and neither shows what the model thought:

- `skip_candidates.csv` - something the rep said earlier, and a question the bot would then SKIP. Column 5: do those
  words already answer that question? `Y` / `N`. (About 90 rows.)
- `bot_lines.csv` - a call so far and the bot's next line. Column 4: does that line state or presume something the rep
  never said? `Y` / `N`, and what. (100 rows from calls our test rep simulator made.)

Send the filled-in files back; we score the bot against them (`python -m callbot.postcall.tools.filing_eval --labels <file>`).

## Editing a tree

Trees live in `fixtures/jnj/query_graphs/`, one file per brand (a file can serve several
roles). After editing:

```
.venv\Scripts\python.exe -m callbot.apps.nbq validate fixtures\jnj\query_graphs\inlexzo_os.json
```

- **Problems** must be fixed — the bot will not follow the tree correctly until they are.
- **Warnings** are worth a look but will not break anything.

Then **restart the bot** (close the chat and start it again) so it picks up the change.

Two rules that trip people up:

- Write each question's `topic` as **what to find out** (`whether access is sorted`), not as
  a question. The bot phrases the question itself; `source_text` keeps your original wording.
- Give every answer a plain-English **meaning** under `answers`. That is what stops a
  cheerful reply being recorded as the wrong answer.
- A node's `transitions` list the state changes a rep may volunteer at that point (`"when"`
  is a name from the top-level `signals`, `"to"` is the question to jump to). Write each
  signal in `signals` the way the bot should say it back ("the HCP already has patients on
  INLEXZO treatment"). This is how a first contact with patients already on treatment goes
  straight to monitoring instead of "has he decided to prescribe?".
- If a question must be **asked**, never taken from something the rep said in passing, add
  `"ask_always": true`. If only some answers may be taken in passing, list them:
  `"volunteerable": ["yes"]` on the prescribing decision means "he's going ahead" is recorded,
  but "he hasn't decided" is always confirmed by asking.
- For an **open** question whose natural answer can be "none", say what ALSO counts as
  having answered it: `"answered": "the rep saying there are none counts (no new patient
  opportunities, nothing on the horizon)"`. Without it, "no new patient opportunities" is not
  read as closing "any upcoming patients?" (the bot is told a yes/no in other words does not
  answer an open question - right for "what's the barrier?"). Keep it to that one inclusion;
  it is added to the rule, not a rewrite of it.
- Give every answer a short **spoken form** under `say` (`"yes": "the script's in"`). When a
  rep gives that answer before being asked, the bot says it back in those words ("Got it —
  the script's in.") before its next question. Without it the bot still says it back, in its
  own words, but that turn is slower; `validate` warns.
