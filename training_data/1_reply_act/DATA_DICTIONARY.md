# Data dictionary: 1_reply_act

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

### `move` (6982 items)

What the reply DOES (answers, says more, corrects, asks back, drifts, stops, resumes, agrees to answer).

- Produced in production by `Comprehender.move` (`callbot/debrief/comprehend.py`); output schema `MoveReading`.
- **Label field:** `output.move`
- **Allowed values:** `answers`; `more_info`; `correction`; `question`; `off_topic`; `stop`; `resume`; `will_do`

| output field | type | meaning |
|---|---|---|
| `move` | string | one id from the list |
| `also_says_more` | boolean | the reply answers the question AND adds other visit information |
| `about_patients` | boolean | the reply mentions a patient, or group of patients, NOT mentioned before in this call |

Example (prompt left out):

```json
{
 "task": "move",
 "input.reply": "wait hong on i need to pull over and check my nose just a second",
 "input.question": "Besides the current INLEXZO patient, did Doctor Shen mention any other possible patients, and are they still on BCG or post BCG failure?",
 "output": {
  "move": "stop",
  "also_says_more": false,
  "about_patients": false
 },
 "count": 1,
 "source": "generated",
 "behaviour": "hold_on"
}
```

### `waits` (5005 items)

Is the rep still asking the assistant to wait when the reply ends?

- Produced in production by `Comprehender.waits` (`callbot/debrief/comprehend.py`); output schema `OutcomeReading`.
- **Label field:** `output.outcome`
- **Allowed values:** `ASKS_TO_WAIT`; `GOES_ON`

| output field | type | meaning |
|---|---|---|
| `outcome` | string | one id from the list, or "" when the reply states none of them |

Example (prompt left out):

```json
{
 "task": "waits",
 "input.reply": "hold on one sec i got a coal coming in lemme grab it reel quick",
 "input.question": "",
 "output": {
  "outcome": "ASKS_TO_WAIT"
 },
 "count": 1,
 "source": "generated",
 "behaviour": "hold_on"
}
```

### `asks_about` (263 items)

The rep asked a question back: about the question, to repeat it, what is recorded, or other.

- Produced in production by `Comprehender.asks_about` (`callbot/debrief/comprehend.py`); output schema `OutcomeReading`.
- **Label field:** `output.outcome`
- **Allowed values:** `ABOUT_THE_QUESTION`; `REPEAT`; `WHAT_IS_RECORDED`; `OTHER`

| output field | type | meaning |
|---|---|---|
| `outcome` | string | one id from the list, or "" when the reply states none of them |

Example (prompt left out):

```json
{
 "task": "asks_about",
 "input.reply": "Sorry, what do you mean by 'specific access blocker'? Like what's actually keeping them from scheduling?",
 "input.question": "Thanks. What is the specific access or approval blocker right now?",
 "output": {
  "outcome": "ABOUT_THE_QUESTION"
 },
 "count": 1,
 "source": "generated",
 "behaviour": "question_back"
}
```

