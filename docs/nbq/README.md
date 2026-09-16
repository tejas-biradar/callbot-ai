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
.venv\Scripts\python.exe -m callbot.apps.nbq
```

The bot starts by itself the first time you chat. **Allow about a minute** for that first
start.

---

## The four commands

| Command | What it does | Needs the bot running? |
|---|---|---|
| `trees` | lists the brand × role trees that exist | no |
| `tree --brand INLEXZO --role OS` | prints that tree as an outline, in your wording | no |
| `validate FILE` | checks a tree file you edited, in plain English | no |
| `chat --brand INLEXZO --role OS` | you play the rep, live | starts it for you |
| `run SCRIPT.txt --brand INLEXZO --role OS` | replays a scripted call and saves a transcript | starts it for you |

When only one tree exists you can leave out `--brand` and `--role`.

---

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

Ten examples are in `docs/nbq/scripts/`, one per branch (access blocked, workflow barrier,
patient anxious, not prescribing, no patient, second visit, monitoring with a side effect,
discontinued, interruptions, and a messy rushed rep). Copy one and change the lines — it is the fastest
way to re-check a branch after the tree changes.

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
7. **The write-up.** After `/end`, is what would be logged accurate?

When something looks wrong, add a `/note` saying what you expected, then `/save`. Each export
writes two files to `nbq_exports/`:

- a **`.md`** transcript you can read, with your notes shown exactly where you made them
- a **`.json`** file for engineering, with every raw response, the models and the code version

Send **both**. Anything you have not exported is saved automatically when you quit, restart,
or jump to another stage — you will not lose a call.

---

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
