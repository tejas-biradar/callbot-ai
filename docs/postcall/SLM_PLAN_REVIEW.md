# SLM plan vs the code today: what still holds, what has to change

Checked on 2026-11-24 against the working copy of `feat/precall`, including uncommitted changes. Updated 2026-11-26
with the decisions taken since (section 5).

**Decided (2026-11-26):**

- The six models cover **both** the post-call debrief and the pre-call prep. Pre-call gets no models of its own.
- Every runtime model call moves to a trained model: one of the five classifiers or the small LLM. Nothing at runtime
  stays on the hosted model. That includes `summarise` and the pre-call to-do writer (`as_action`), which revision 4
  had kept hosted.
- The homes proposed in section 3 are accepted. `_ends_call` goes to model 1, Reply act.

This compares three things with the code as it is now:

- the plan, `docs/postcall/SLM_PLAN.md` (revision 4, 2026-09-27);
- the builders in `training/`;
- the built datasets in `training_data/` (built 2026-09-27 to 09-29, teacher MiniMax-M3).

## In short

- **The plan's design still holds.** The bot reads each reply with several small, separate readings, and the six-model
  split (five classifiers and one small LLM) still fits them. The labels for the main readings have not changed: the
  8 moves, 8 events, 4 facts and the patient phases are the same.
- **Since the plan, three things grew around it:** pre-call prep, the account barriers the client asked for, and
  client-driven changes to the opening of the debrief. They added **7 new readings**. None of them is in the plan, and
  the data builder drops all of them as "stays hosted".
- **Part of the data is stale.** It was built on an older tree. The opening question, the final "any other challenge"
  question and the barrier questions have changed since, and three questions are new. Readings that depend on what a
  question asks for (the memory reading, did it answer, routing) were labelled against the old definitions.
- **Pre-call is not covered at all yet.** It reuses the same readings, but with its own prompt context and its own label
  definitions. Not one training item has a pre-call input, and the same six models must now cover it.
- **Not a different SLM:** the compliance check on new questions (`callbot/core/slm_guard.py`) calls the client's own
  compliance classifier. It is not one of the six models and is not in this plan.

**Recommendation:** keep training paused. Update the plan document now, which costs nothing. Rebuild the data only once
the client's changes settle: the plan's own rule is four weeks with no new moves, events or outcomes.

---

## 1. What changed since the data was built

| When | Change | Why it matters for the SLMs |
| --- | --- | --- |
| 09-29 to 10-01 | **Domain flow.** Account barriers are asked right after identity or at the end, set by `DEBRIEF_BARRIER_POSITION` (`.env` today: `end`). New `patients_check` question. A follow-up budget of 5 questions after the open question. | New questions and a different call order. The replayed calls the data came from no longer match what the bot asks. |
| 10-01 | The open question (`opener_broad`) asks for "what the visit was about, whatever that was" and is always asked. The catch-all sweep only says back real challenges. | The memory, answers and routing readings get **different question definitions** as input, so old labels may be wrong. |
| 10-03 | **Pre-call prep** (`callbot/precall/`): its own tree, its own engine, and 3 new readings (`acts_on`, `as_action`, `_same_task`). | A whole new flow with its own prompt context ("preparing for a visit") and its own move and event definitions. |
| 10-06 to 10-12 | Client demo feedback. The rep's mention of a barrier is matched to the account's file (`raises_item`), with a second look at the quote. The recap reads each answer back once. Changes to the UI flow view. | `raises_item` now runs **on every reply** after identity, for every documented barrier: one of the most frequent readings, with no data. |
| 11-01 | Compliance check on questions added during a call (`slm_guard.py`, the client's endpoint). | Not ours to train. Mentioned only so nobody mixes it up with this plan. |

Tree fingerprint: the data was built on trees `821ca32a0c78` and `a46deaf8de9b`. Today's tree is `f7e7cc40587f`.

---

## 2. The six models: still relevant?

| Model | Still relevant? | What changed | What it needs |
| --- | --- | --- | --- |
| **1 Reply act** (move, waits, asks_about, **+ `_ends_call`**) | **Yes, mostly** | Debrief labels unchanged. Pre-call uses the same 8 move ids, but 6 of the 8 definitions are worded differently ("the upcoming visit", "what else is on file?"). | Pre-call items. A new task: `_ends_call` (does the rep really ask to end the call). |
| **2 Question matcher** (answers, routing, outcome, said) | **Design yes, data partly stale** | The design takes the definition as input, so new questions need no new model. But `opener_broad` and the sweeps changed their definitions. `patients_check`, `barrier_route_1/2` and the new "support wanted / no support" outcome are missing. Pre-call routing reads "this / that" against the bot's last line, which is a new input. | Relabel items for the changed questions. Add the new questions. Add pre-call routing. Decide on `raises_item` and `acts_on` (section 3). |
| **3 Identity** (identity, match_reply) | **Yes** | Unchanged in the debrief. Pre-call uses it with its own context and a new `id_not_found` step. | Pre-call items. |
| **4 Checker** (second looks, faithfulness) | **Yes, but incomplete** | 4 new second looks were added since the plan, with no data (section 3). | Data for the new checks. |
| **5 Safety events** | **Yes** | Debrief events unchanged. Pre-call reads only 5 of the 8 events, and its definitions for patient identifier and adverse event are worded differently. | Pre-call items. Real PV narratives are still the main gap, as before. |
| **6 Small LLM** (memory, premise, placement, restatement, **+ recap summary, pre-call to-do**) | **Yes, data partly stale** | The memory reading takes each question's `asks_for`, so the changed opener and sweep make old labels suspect. Placement now also runs at `patients_check`. Two writing jobs join it: the recap summary (`summarise`) and the pre-call to-do (`as_action`). | Relabel memory items for the changed questions. Items for `summarise` and `as_action`, all checked by a person, since they are written text. |

---

## 3. New readings with no home in the plan

`training/build_datasets.py` keeps only the tasks listed in `MODEL_OF`. Every reading below is dropped as "stays
hosted", and `as_action` is not even logged. The homes below were accepted on 2026-11-26.

| Reading | What it decides | Runs | Home |
| --- | --- | --- | --- |
| `raises_item` (+ its ON_TOPIC look at the quote) | Did the rep bring up this item on the account's file unprompted, and with which words | **Every reply** after identity, once per documented barrier | 2 Question matcher (item text + reply, with span). The ON_TOPIC look goes to 4 Checker. |
| `_raises_challenge` | Second look: do these earlier words raise a real challenge, before the sweep says them back | Catch-all sweeps | 4 Checker |
| `_rep_says_unsure` | Second look: does the rep say they don't know about patients | When placement flags "rep unsure" | 4 Checker |
| `_ends_call` | Second look: does the rep really ask to end the call ("I gotta run"), or only sound final ("that's it") | When move = stop | 1 Reply act |
| `acts_on` (pre-call) | Will the rep act on this file item at the visit, or only report its status | Pre-call, per item mentioned | 2 Question matcher (new task) |
| `as_action` (pre-call) | Writes the rep's words as a short to-do | Pre-call goal answer | 6 Small LLM |
| `summarise` (in the plan, but kept hosted there) | One-sentence restatement of a long answer for the recap | Between turns | 6 Small LLM |
| `_same_task` (pre-call) | Faithfulness check for that to-do | After each to-do | 4 Checker |

Also in the plan but with **no items in the data**: `states_barrier` (row 10). It runs only when the call log is
written, which the replay never reaches.

---

## 4. What does not need to change

- The approach: classifiers for picking a label, one small LLM for judgement and writing. The hosted model stays only
  as the fallback the cascade sends uncertain answers to (SLM_PLAN 7.3), and for offline work: writing test scenarios
  and judging.
- The adverse-event backstop. The plan keeps it "hosted", but today it makes **no model call at all**: it is built
  without a model (`callbot/container.py`), so it runs on keyword rules only. Nothing has to move.
- Labels as **inputs**, not fixed outputs. This is what lets the new questions and the barrier items in without new
  models. The changes since September prove the point.
- How a replacement is judged (gold set, per-class decision rule, shadow mode, safety rules) and governance.
- The rebuild machinery. `training/resume_labelling.sh` reuses cached readings, so a rebuild only pays for readings
  whose prompt changed.

---

## 5. What needs to change

### Now (documents only, no cost)

1. **`SLM_PLAN.md` scope and section 2.** Add pre-call as a second user of the same readings, with its own context and
   tree. Add account barriers (up front or at the end) and the follow-up budget to "how the bot works".
2. **`SLM_PLAN.md` section 3 (the readings table).** Add the 7 readings in section 3 above, and `_ends_call`, which
   already existed but was never listed.
3. **`SLM_PLAN.md` section 4.1 (the models table).** Map the new readings as proposed above. Note that `raises_item`
   now runs on every reply, which changes model 2's volume and latency budget.
4. **`SLM_PLAN.md` status line and `training/README.md`.** Say the data predates the domain flow and pre-call, so it is
   frozen as a pilot set and is not the set to train on.

### When the tree settles (data)

5. **Rebuild** with `bash training/resume_labelling.sh` on the current tree. Old items whose question changed are
   relabelled automatically, because their prompt is different.
6. **Builder:** add the new tasks to `MODEL_OF` in `training/build_datasets.py`, and log `as_action` in
   `callbot/core/comprehend.py`, the way `reflect` is logged.
7. **Off-script behaviours** (`training/generate_offscript.py`) for what is new:
   - the rep raises a file item before it is asked;
   - "that's it" (not ending the call) vs "I gotta run" (ending it);
   - support wanted vs no support;
   - the barrier route (specialty pharmacy vs not decided);
   - the answer to `patients_check`.
8. **A pre-call source.** There are no pre-call scripts and no pre-call replay tool. Either generate pre-call
   conversations from the 12 mock histories (`fixtures/jnj/precall/visit_history.json`) and replay them through the
   pre-call engine with logging on, or keep pre-call hosted until real calls exist.
9. **Labelling sheets.** Regenerate the 400-row sheets after the rebuild. The current sheets carry the old questions.

### Decided, and what each decision needs

- **Pre-call shares the six models.** Every model's data needs pre-call items. The input must tell the model which
  flow it is in. Today the pre-call prompts already open with their own context line ("PREPARING for an upcoming
  visit"), and that line can serve as the flow flag.
- **No runtime call stays hosted.** `summarise` and `as_action` go to the small LLM. Both write text, so both need
  person-checked training items and a faithfulness check that is trained on their outputs (SLM_PLAN section 4,
  "The restatement").
- **`_ends_call` goes to Reply act**, as a fourth task beside move, waits and asks_about.

### Still open

- **When does the tree count as stable?** The plan's rule is four weeks without new moves, events or outcomes. Moves
  and events have been stable since September. Questions and their definitions have not.

---

## 6. Status to give the client

- **Done:** the plan, reviewed by an independent data scientist and the domain team. The data pipeline that logs the
  bot's own readings and builds per-model datasets (~57k teacher-labelled items for six models). Blind labelling sheets
  for the domain team.
- **Paused, on purpose:** training. The client's feedback keeps changing the questions, and a model trained now would
  learn the old questions.
- **Unchanged by the feedback:** the model split and the labels for moves, events and patient phases.
- **Next:** once the flow is agreed, rebuild the data on the new tree, including pre-call, then build the gold set with
  the domain team. No model is swapped in before it matches the hosted model on that gold set.
