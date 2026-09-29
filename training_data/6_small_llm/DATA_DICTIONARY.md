# Data dictionary: 6_small_llm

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

### `HeardReading` (5226 items)

The memory: what has the rep ALREADY said, anywhere in the call, to this question?

- Produced in production by `Comprehender.hear` (`callbot/debrief/comprehend.py`); output schema `HeardReading`.
- **Label field:** `output.gives (+ rep_words, still_missing, restated)`
- **Allowed values:** `NOTHING`; `PART`; `ALL`

| output field | type | meaning |
|---|---|---|
| `rep_words` | string | the rep's own words, copied from the conversation, that SPEAK TO what this question asks for; '' when the rep has not spoken to it at all |
| `restated` | string | rep_words as the assistant says them back TO THE REP after 'You mentioned': one short clause, at most 14 words, lower-case start, no names; '' when rep_words is '' |
| `still_missing` | string | the specific information this question asks for that rep_words do NOT give - for a question with PARTS, the ids of the missing parts; '' when nothing is missing |
| `gives` | string | NOTHING, PART or ALL |

Example (prompt left out):

```json
{
 "task": "HeardReading",
 "input.reply": "",
 "input.question": "",
 "output": {
  "rep_words": "any other possible patients are not confirmed candidates yet",
  "restated": "other possible patients are not confirmed candidates yet",
  "still_missing": "whether any other possible patients are still on BCG or post BCG failure",
  "gives": "PART"
 },
 "count": 4,
 "source": "generated",
 "behaviour": "hold_on"
}
```

### `reflect` (4726 items)

The short 'Noted - ...' restatement of what the rep said.

- Produced in production by `Comprehender.reflect` (`callbot/debrief/comprehend.py`); output schema `text`.
- **Label field:** `output.text`

| output field | type | meaning |
|---|---|---|
| `text` | string | The restatement the model wrote. |
| `kept` | string | What production kept after its checks (length, compliance guard, faithfulness); '' = dropped, the plain line is said instead. |

Example (prompt left out):

```json
{
 "task": "reflect",
 "input.reply": "hold on one sec i got a coal coming in lemme grab it reel quick",
 "input.question": "",
 "output": {
  "text": "Noted - you'll grab the incoming call first.",
  "kept": "Noted - you'll grab the incoming call first."
 },
 "count": 1,
 "source": "generated",
 "behaviour": "hold_on"
}
```

### `PremiseReading` (2258 items)

Has the rep ruled out what the question presumes?

- Produced in production by `Comprehender.hear (premise)` (`callbot/debrief/comprehend.py`); output schema `PremiseReading`.
- **Label field:** `output.premise`
- **Allowed values:** `STANDS`; `RULED_OUT`

| output field | type | meaning |
|---|---|---|
| `confirming_words` | string | the rep's own words, copied, that CONFIRM what the question presumes or speak of it as real; '' when none do |
| `ruling_words` | string | the rep's own words, copied, that say the presumed thing is NOT the case; '' when none do |
| `premise` | string | STANDS or RULED_OUT |
| `restated` | string | ruling_words restated in ONE short clause (at most 14 words); no names; '' when none |

Example (prompt left out):

```json
{
 "task": "PremiseReading",
 "input.reply": "",
 "input.question": "",
 "output": {
  "confirming_words": "Doctor Shen has one current patient on INLEXZO",
  "ruling_words": "",
  "premise": "STANDS",
  "restated": ""
 },
 "count": 4,
 "source": "generated",
 "behaviour": "hold_on"
}
```

### `placement` (887 items)

The patients in the reply, where each stands, and the counts, with the rep's words as proof.

- Produced in production by `Comprehender.placement` (`callbot/debrief/comprehend.py`); output schema `PlacementReading`.
- **Label:** (all fields)

| output field | type | meaning |
|---|---|---|
| `cases` | array | - |
| `flags` | array | ids from the flag list |
| `identified_quote` | string | the rep's exact words that STATE how many patients are identified; '' if they state no such count |
| `identified` | integer/null | that count (the corrected number); null when identified_quote is '' |
| `started_quote` | string | the rep's exact words that STATE how many have already started; '' if they state no such count |
| `started` | integer/null | that count; null when started_quote is '' |
| `count_retracted` | boolean | the rep says a patient COUNT given earlier was WRONG, without giving a new number |

Example (prompt left out):

```json
{
 "task": "placement",
 "input.reply": "hold on a sec lemme check my notes i think i left the paper in my car",
 "input.question": "What are the key notes on treatment paradigm, account barriers, and whether there are current or upcoming INLEXZO cases?",
 "output": {
  "cases": [],
  "flags": [
   "rep_unsure"
  ],
  "identified_quote": "",
  "identified": null,
  "started_quote": "",
  "started": null,
  "count_retracted": false
 },
 "count": 1,
 "source": "generated",
 "behaviour": "hold_on"
}
```

