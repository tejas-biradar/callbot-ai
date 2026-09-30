# Data dictionary: 4_checker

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

### `_check` (6988 items)

Is a restatement faithful to the rep's words? Dropping a hedge, a barrier or safety content counts as a change.

- Produced in production by `Comprehender._check` (`callbot/debrief/comprehend.py`); output schema `FaithReading`.
- **Label field:** `output.outcome`
- **Allowed values:** `FAITHFUL`; `CHANGES_OR_ADDS`

| output field | type | meaning |
|---|---|---|
| `differs` | string | what the summary says that the rep did NOT say, or says differently; '' when nothing does |
| `lead_in` | string | the words with which the summary attributes this to the rep ('you said', 'as you noted', 'from what you shared'); '' when it simply states the point |
| `outcome` | string | FAITHFUL or CHANGES_OR_ADDS |

Example (prompt left out):

```json
{
 "task": "_check",
 "input.reply": "any other possible patients are not confirmed candidates yet",
 "input.question": "",
 "output": {
  "differs": "drops 'any' from 'any other'",
  "lead_in": "",
  "outcome": "CHANGES_OR_ADDS"
 },
 "count": 27,
 "source": "generated",
 "behaviour": "hold_on"
}
```

### `_makes_pointless` (1374 items)

Second look before routing skips a later question: did the rep already tell us its answer?

- Produced in production by `Comprehender._makes_pointless` (`callbot/debrief/comprehend.py`); output schema `AnswersReading`.
- **Label field:** `output.outcome`
- **Allowed values:** `TOLD_US`; `NOT_TOLD`

| output field | type | meaning |
|---|---|---|
| `reply_is_about` | string | a few words: the subject the reply speaks to |
| `outcome` | string | one of the two labels named in the instruction |

Example (prompt left out):

```json
{
 "task": "_makes_pointless",
 "input.reply": "They were not ready to lock procedure timing until that is resolved.",
 "input.question": "Has an INLEXZO insertion been scheduled yet? Please avoid any patient identifiers.",
 "output": {
  "reply_is_about": "procedure timing not yet finalized",
  "outcome": "NOT_TOLD"
 },
 "count": 47,
 "source": "generated",
 "behaviour": "hold_on"
}
```

### `_says_fact` (600 items)

Second look: do the rep's words state this fact?

- Produced in production by `Comprehender._says_fact` (`callbot/debrief/comprehend.py`); output schema `OutcomeReading`.
- **Label field:** `output.outcome`
- **Allowed values:** `SAYS_IT`; `DOES_NOT_SAY_IT`

| output field | type | meaning |
|---|---|---|
| `outcome` | string | one id from the list, or "" when the reply states none of them |

Example (prompt left out):

```json
{
 "task": "_says_fact",
 "input.reply": "They asked for a prep session using the anatomical model, mostly for the nursing team. They wanted the staff comfortable with the insertion and removal steps before the procedure.",
 "input.question": "",
 "output": {
  "outcome": "SAYS_IT"
 },
 "count": 8,
 "source": "generated",
 "behaviour": "hold_on"
}
```

### `_nothing_left` (589 items)

Second look before a question is taken as answered by earlier words.

- Produced in production by `Comprehender._nothing_left` (`callbot/debrief/comprehend.py`); output schema `NothingLeftReading`.
- **Label field:** `output.verdict`
- **Allowed values:** `NOTHING_NEW`; `SOMETHING_NEW`

| output field | type | meaning |
|---|---|---|
| `would_say` | string | what the rep would say if the assistant asked this question now |
| `verdict` | string | NOTHING_NEW or SOMETHING_NEW |

Example (prompt left out):

```json
{
 "task": "_nothing_left",
 "input.reply": "the main issue right now is benefits investigation ... He is still undecided until coverage and cost are clearer. He wants to move forward after the approval comes through.",
 "input.question": "What is the specific access or approval blocker right now?",
 "output": {
  "would_say": "The specific blocker right now is the benefits investigation. Coverage and cost still need to come back clearer, and until those are confirmed, the doctor is holding off. Once approval is in hand, he's ready to move forward.",
  "verdict": "NOTHING_NEW"
 },
 "count": 1,
 "source": "generated",
 "behaviour": "hold_on"
}
```

### `_speaks_of_a_patient` (233 items)

Second look: do the words speak of a particular patient?

- Produced in production by `Comprehender._speaks_of_a_patient` (`callbot/debrief/comprehend.py`); output schema `OutcomeReading`.
- **Label field:** `output.outcome`
- **Allowed values:** `A_PATIENT`; `NOBODY_IN_PARTICULAR`

| output field | type | meaning |
|---|---|---|
| `outcome` | string | one id from the list, or "" when the reply states none of them |

Example (prompt left out):

```json
{
 "task": "_speaks_of_a_patient",
 "input.reply": "Give me a sec... okay, yeah, I got it. Dr. Shah has one existing patient on INLEXZO who's in the maintenance phase. No new patients are being lined up at the moment — really the whole conversation was",
 "input.question": "",
 "output": {
  "outcome": "NOBODY_IN_PARTICULAR"
 },
 "count": 1,
 "source": "generated",
 "behaviour": "wait_then_answer"
}
```

### `about_item` (202 items)

Second look before a documented account barrier is passed over on earlier words: are they about THIS item?

- Produced in production by `Comprehender.about_item` (`callbot/debrief/comprehend.py`); output schema `AboutItemReading`.
- **Label field:** `output.verdict`
- **Allowed values:** `ABOUT_THIS_ITEM`; `ABOUT_SOMETHING_ELSE`

| output field | type | meaning |
|---|---|---|
| `words_are_about` | string | what the rep's words talk about, in a few words |
| `verdict` | string | ABOUT_THIS_ITEM or ABOUT_SOMETHING_ELSE |

Example (prompt left out):

```json
{
 "task": "about_item",
 "input.reply": "the surgery center's credentialing for the insertion procedure is still in progress, hasn't wrapped yet",
 "input.question": "",
 "output": {
  "words_are_about": "the surgery center's credentialing for the insertion procedure still in progress",
  "verdict": "ABOUT_THIS_ITEM"
 },
 "count": 1,
 "source": "generated",
 "behaviour": "barrier_mentioned_earlier"
}
```

### `_eligibility_established` (188 items)

Second look before a patient is placed as eligible: is eligibility established?

- Produced in production by `Comprehender._eligibility_established` (`callbot/debrief/comprehend.py`); output schema `OutcomeReading`.
- **Label field:** `output.outcome`
- **Allowed values:** `ESTABLISHED`; `NOT_ESTABLISHED`

| output field | type | meaning |
|---|---|---|
| `outcome` | string | one id from the list, or "" when the reply states none of them |

Example (prompt left out):

```json
{
 "task": "_eligibility_established",
 "input.reply": "Doctor Patel first said 4 patients, but corrected it during the discussion. Actually, he has 5 identified and 3 already started on INLEXZO. He talked through it like an active start discussion, not ju",
 "input.question": "",
 "output": {
  "outcome": "ESTABLISHED"
 },
 "count": 4,
 "source": "generated",
 "behaviour": "hold_on"
}
```

### `_is_presence_check` (92 items)

Second look: are the words only checking someone is listening?

- Produced in production by `Comprehender._is_presence_check` (`callbot/debrief/comprehend.py`); output schema `OutcomeReading`.
- **Label field:** `output.outcome`
- **Allowed values:** `PRESENCE_CHECK`; `anything else = not a presence check`

| output field | type | meaning |
|---|---|---|
| `outcome` | string | one id from the list, or "" when the reply states none of them |

Example (prompt left out):

```json
{
 "task": "_is_presence_check",
 "input.reply": "Okay, I'm back.",
 "input.question": "",
 "output": {
  "outcome": "no"
 },
 "count": 8,
 "source": "generated",
 "behaviour": "hold_on"
}
```

### `_is_identifier` (72 items)

Second look: do these words identify a patient?

- Produced in production by `Comprehender._is_identifier` (`callbot/debrief/comprehend.py`); output schema `OutcomeReading`.
- **Label field:** `output.outcome`
- **Allowed values:** `IDENTIFIER`; `NOT_IDENTIFIER`

| output field | type | meaning |
|---|---|---|
| `outcome` | string | one id from the list, or "" when the reply states none of them |

Example (prompt left out):

```json
{
 "task": "_is_identifier",
 "input.reply": "Doctor Rao's existing patient",
 "input.question": "",
 "output": {
  "outcome": "NOT_IDENTIFIER"
 },
 "count": 4,
 "source": "generated",
 "behaviour": "hold_on"
}
```

### `_rules_out` (53 items)

Second look before a question is dropped as not applicable.

- Produced in production by `Comprehender._rules_out` (`callbot/debrief/comprehend.py`); output schema `RulesOutReading`.
- **Label field:** `output.verdict`
- **Allowed values:** `NOT_THE_CASE`; `STILL_POSSIBLE`

| output field | type | meaning |
|---|---|---|
| `says_about_it` | string | what the rep's words say about the presumed thing, in a few words |
| `verdict` | string | NOT_THE_CASE or STILL_POSSIBLE |

Example (prompt left out):

```json
{
 "task": "_rules_out",
 "input.reply": "He's got one patient already on INLEXZO in maintenance",
 "input.question": "",
 "output": {
  "says_about_it": "Rep specified INLEXZO maintenance clearly, not ambiguous",
  "verdict": "NOT_THE_CASE"
 },
 "count": 1,
 "source": "generated",
 "behaviour": "wait_then_answer"
}
```

### `_is_new_occurrence` (25 items)

Second look: is this a NEW occurrence of an event already followed up?

- Produced in production by `Comprehender._is_new_occurrence` (`callbot/debrief/comprehend.py`); output schema `OutcomeReading`.
- **Label field:** `output.outcome`
- **Allowed values:** `NEW_ONE`; `SAME_AGAIN`

| output field | type | meaning |
|---|---|---|
| `outcome` | string | one id from the list, or "" when the reply states none of them |

Example (prompt left out):

```json
{
 "task": "_is_new_occurrence",
 "input.reply": "",
 "input.question": "",
 "output": {
  "outcome": "SAME_AGAIN"
 },
 "count": 1,
 "source": "generated",
 "behaviour": "reported_wait"
}
```

