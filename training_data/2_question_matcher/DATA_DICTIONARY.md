# Data dictionary: 2_question_matcher

One JSON object per line in `train.jsonl.gz`, `val.jsonl.gz`, `report_only.jsonl.gz`. The model's requirements and this build's counts: `README.md`. Written by `training/build_datasets.py` (`training/data_dictionary.py`), so it always matches the data.

## Item fields

| field | type | meaning |
|---|---|---|
| `id` | string | Stable id of the item (a hash of model, task and the exact prompt). |
| `model` | string | Which of the six models the item is for (the folder name). |
| `task` | string | Which reading the item is: one model can serve several tasks (see 'Tasks'). Use it as the task indicator. |
| `schema` | string | Name of the output schema in callbot/debrief/record.py ('' for generated text). |
| `input.system` | string | The exact system prompt production sends for this reading. |
| `input.user` | string | The exact user prompt production sends: the question, the reply, and any context the reading gets. |
| `input.reply` | string | The rep's words the reading is about, pulled out of input.user ('' when the prompt has no single reply, e.g. the memory reading). |
| `input.question` | string | The question the bot asked, pulled out of input.user ('' when absent). |
| `output` | object | The teacher's reading: the training label. Its fields depend on the task (see 'Tasks'). |
| `label_source` | string | 'teacher' for every item here (a model's reading, not a person's). Gold labels come from the domain team's sheets. |
| `teacher_model` | string | The model that produced the output (e.g. MiniMax-M3). |
| `needs_human` | bool | true = do not train on this item until a person has checked it (placement and restatement items; items where the teacher contradicts the behaviour a generated line was written for). |
| `teacher_disagrees_with_behaviour` | bool | true = the line was generated to act out a behaviour (e.g. 'asks to wait') and the teacher read something else. Either the line or the teacher is wrong. |
| `label_repaired` | bool | true = the teacher gave a value outside the label set and it was replaced by what production uses (a move outside the tree's moves -> 'answers'). |
| `source` | string | 'script' = from the domain team's scripted calls; 'generated' = an off-script rep line written by a model and replayed through the engine. |
| `behaviour` | string | For generated items: the behaviour the line was written to act out (e.g. hold_on, roster_other_doctor, barrier_resolved). '' for script items. |
| `asr` | bool | For generated items: the line was written as speech-recognition output (lower case, no punctuation, misheard words). |
| `generator` | string | For generated items: the model that wrote the rep line. |
| `source_id` | string | Which script (and, for generated items, position and behaviour) the item came from. |
| `turn` | int | Turn number in the replayed call. |
| `asked` | string | The tree question (node id) asked at that turn. |
| `tree_version` | string | First 12 characters of the SHA-1 of the tree file the item was produced with. |
| `cluster` | string | Hash of the normalised rep reply (for memory readings: the last rep line plus the question). Items of one cluster are always in the same split - never split on id. |
| `split` | string | train / val / report_only. report_only = the corpus dev split the prompts were tuned on: report on it, never decide on it. |
| `count` | int | How many times this EXACT item (same task, same exact prompt) occurred while the data was built; duplicates are collapsed into one row. The scripts repeat replies across calls ('Yes.' to the roster confirmation hundreds of times). Use it as a sample weight, or ignore it to weigh every distinct item equally. It is not a label. |

## Tasks

`task` says which reading an item is. The label is in `output`; its fields per task:

### `said` (3992 items)

Which facts (listed in the prompt) the reply states literally, each with the rep's words.

- Produced in production by `Comprehender.said` (`callbot/debrief/comprehend.py`); output schema `SaidReading`.
- **Label field:** `output.said`
- **Allowed values:** `access_issue_raised`; `staff_training_wanted`

| output field | type | meaning |
|---|---|---|
| `said` | array | [] is normal |

Example (prompt left out):

```json
{
 "task": "said",
 "input.reply": "hold on one sec i got a coal coming in lemme grab it reel quick",
 "input.question": "",
 "output": {
  "said": []
 },
 "count": 1,
 "source": "generated",
 "behaviour": "hold_on"
}
```

### `_route_raw` (3797 items)

Which LATER questions (topic ids listed in the prompt) the reply already speaks to, with the rep's words.

- Produced in production by `Comprehender._route_raw` (`callbot/debrief/comprehend.py`); output schema `RouteReading`.
- **Label field:** `output.filed`
- **Allowed values:** the topic ids listed in input.user

| output field | type | meaning |
|---|---|---|
| `filed` | array | [] when the reply speaks to none of the listed topics |

Example (prompt left out):

```json
{
 "task": "_route_raw",
 "input.reply": "Hold on one sec, let me grab my notepad from the back seat, I think I wrote them down somewhere.",
 "input.question": "",
 "output": {
  "filed": []
 },
 "count": 1,
 "source": "generated",
 "behaviour": "hold_on"
}
```

### `answers` (2918 items)

Did the reply answer the open question asked?

- Produced in production by `Comprehender.answers` (`callbot/debrief/comprehend.py`); output schema `AnswersReading`.
- **Label field:** `output.outcome`
- **Allowed values:** `ANSWERED`; `OTHER_SUBJECT`

| output field | type | meaning |
|---|---|---|
| `reply_is_about` | string | a few words: the subject the reply speaks to |
| `outcome` | string | one of the two labels named in the instruction |

Example (prompt left out):

```json
{
 "task": "answers",
 "input.reply": "Hold on one sec, let me grab my notepad from the back seat, I think I wrote them down somewhere.",
 "input.question": "Thanks. For those other two physicians, what are their full names?",
 "output": {
  "reply_is_about": "the other physicians' full names",
  "outcome": "OTHER_SUBJECT"
 },
 "count": 1,
 "source": "generated",
 "behaviour": "hold_on"
}
```

### `outcome` (2384 items)

Which of the question's closed answers the reply states, with the rep's words as proof.

- Produced in production by `Comprehender.outcome` (`callbot/debrief/comprehend.py`); output schema `StatedReading`.
- **Label field:** `output.outcome`
- **Allowed values:** account_barrier_1: disputed, no_update, partly_resolved, resolved, still_open; close: no, yes; closing_insights: nothing, other, other_physicians; decision_status: delaying, not_starting, proceeding, undecided; greet_ready: no, yes; id_confirm_as_provided: no, yes; other_hcps_confirm: no, yes; other_patients: candidate, none, not_ready

| output field | type | meaning |
|---|---|---|
| `quote` | string | the rep's exact words that STATE it; '' when the reply states none of them |
| `outcome` | string | one id from the list, or "" when the reply states none of them |

Example (prompt left out):

```json
{
 "task": "outcome",
 "input.reply": "any other possible patients are not confirmed candidates yet",
 "input.question": "Besides the current INLEXZO patient, did the doctor mention any other possible patients, and are they still on BCG or post BCG failure?",
 "output": {
  "quote": "any other possible patients are not confirmed candidates yet",
  "outcome": "not_ready"
 },
 "count": 45,
 "source": "generated",
 "behaviour": "hold_on"
}
```

