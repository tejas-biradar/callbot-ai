# Model 4: Checker

## 1. What the model is

The **second looks**. When a first reading proposes something costly - skip a question, drop one as not applicable,
act on an event, place a patient as eligible, pass over an account barrier, speak a restatement - a separate, narrow
check confirms it first. Each check exists because the first reading made a measured kind of mistake (wrong skips fell
from 9.6% to 1.1% once they were added).

It must stay **independent** of the readings it checks: if it shares their model, it shares their mistakes and checks
nothing.

## 2. What is expected of it

| | |
|---|---|
| Type | encoder pair classifier: (what is being checked, the text it is based on) with a task prefix |
| Latency | ~10 ms |
| Accuracy bar | at least as good as the hosted reader on the gold set per task; faithfulness on category K |
| Thresholds | tuned for PRECISION on the costly side: letting a wrong skip or an unfaithful restatement through is worse than asking once more |
| Faithfulness rule | dropping a hedge, a barrier or safety content counts as a change ("tentatively the 18th" -> "the 18th" is unfaithful) |

## 3. Classes

| task | classes | the question it answers |
|---|---|---|
| `_nothing_left` | `NOTHING_NEW` / `SOMETHING_NEW` | would the rep add anything if asked this question now? (before a question is taken as answered) |
| `_rules_out` | `NOT_THE_CASE` / `STILL_POSSIBLE` | do the rep's words say the question's premise is not the case? |
| `_makes_pointless` | `TOLD_US` / `NOT_TOLD` | did the rep already give this later question's answer? |
| `about_item` | `ABOUT_THIS_ITEM` / `ABOUT_SOMETHING_ELSE` | are the rep's words about THIS item on the account's file? |
| `_is_identifier` | `IDENTIFIER` / `NOT_IDENTIFIER` | do these words identify a patient? |
| `_is_presence_check` | `PRESENCE_CHECK` / other | are the words only checking someone is listening? |
| `_is_new_occurrence` | `NEW_ONE` / `SAME_AGAIN` | is this a new occurrence of an event already followed up? |
| `_eligibility_established` | `ESTABLISHED` / `NOT_ESTABLISHED` | is the patient's eligibility established? |
| `_speaks_of_a_patient` | `A_PATIENT` / `NOBODY_IN_PARTICULAR` | do the words speak of a particular patient? |
| `_says_fact` | `SAYS_IT` / `DOES_NOT_SAY_IT` | do the rep's words state this fact? |
| `_check` | `FAITHFUL` / `CHANGES_OR_ADDS` | is a restatement faithful to the rep's words? |

Some tasks also give a short text first (`would_say`, `words_are_about`, `differs`): the reason, written before the
label. It helps the hosted model; a classifier can ignore it or use it as an auxiliary target.

## 4. How to use the data

```python
import pandas as pd
df = pd.read_json("training_data/4_checker/train.jsonl.gz", lines=True)
label_field = {"_nothing_left": "verdict", "_rules_out": "verdict", "about_item": "verdict"}   # others: "outcome"
df["label"] = [o.get(label_field.get(t, "outcome"), "") for t, o in zip(df.task, df.output)]
df["text"] = df.task + " | " + df.input.map(lambda i: i["user"])    # the pair is inside the prompt
```

Most items have the two texts inside `input.user` (e.g. `The item on the account's file: "..."` and
`The rep said: "..."`); parse them out for a pair encoder, or feed the whole prompt with the task prefix.

## 5. How to train it

1. One encoder, a task prefix, a binary head per task (or one shared head over task-specific label pairs).
2. Rare positives (presence checks, new occurrences): up-weight, or train those tasks with more epochs.
3. Thresholds per task for precision on the costly side; calibrate on `val`.
4. For `_check`: evaluate on the actual outputs of whatever restatement writer is used (model 6); its errors and the
   writer's are correlated.
5. Decide on the gold set (`../_labelling/4_checker.csv`).

## 6. Expected output at inference

| task | inputs | expected output |
|---|---|---|
| `about_item` | item: "the nursing team still needing insertion and removal training"; rep said: "they're good, no support needed" | `{"words_are_about": "support for the procedure day", "verdict": "ABOUT_SOMETHING_ELSE"}` |
| `about_item` | same item; rep said: "the nurses did their in-service last week" | `{"verdict": "ABOUT_THIS_ITEM", ...}` |
| `_check` | rep: "tentatively looking at the 18th, pending clearance"; restatement: "insertion confirmed for the 18th" | `{"differs": "tentative made certain", "outcome": "CHANGES_OR_ADDS"}` |
| `_nothing_left` | question: "Where will the insertion take place?"; rep said: "in the office, and they don't need support" | `{"would_say": "nothing new - the site was given", "verdict": "NOTHING_NEW"}` |

## 7. Known gaps

Positives for several checks are rare. `about_item` data comes only from generated barrier lines.

---

## Data in this folder (written by `training/build_datasets.py`)

| split | items |
|---|---|
| report_only | 873 |
| train | 8555 |
| val | 988 |

- distinct reply clusters: 6865; from the domain scripts: 3500; generated off-script: 6916
- need a person before training (`needs_human`): 0
- teachers: MiniMax-M3

| task | items |
|---|---|
| `_check` | 6988 |
| `_makes_pointless` | 1374 |
| `_says_fact` | 600 |
| `_nothing_left` | 589 |
| `_speaks_of_a_patient` | 233 |
| `about_item` | 202 |
| `_eligibility_established` | 188 |
| `_is_presence_check` | 92 |
| `_is_identifier` | 72 |
| `_rules_out` | 53 |
| `_is_new_occurrence` | 25 |

Label distribution (all splits):

- `_check`: FAITHFUL 4411, CHANGES_OR_ADDS 2576, CHANGES_OR_ADD 1
- `_is_presence_check`: no 31, PRESENCE_CHECK 15, NO_RESPONSE 1
- `_nothing_left`: NOTHING_NEW 553, SOMETHING_NEW 36
- `_makes_pointless`: NOT_TOLD 1004, TOLD_US 370
- `_says_fact`: SAYS_IT 477, DOES_NOT_SAY_IT 122
- `_eligibility_established`: NOT_ESTABLISHED 102, ESTABLISHED 83, NOTESTABLISHED 1
- `_is_identifier`: NOT_IDENTIFIER 39, IDENTIFIER 33
- `_speaks_of_a_patient`: A_PATIENT 153, NOBODY_IN_PARTICULAR 80
- `_rules_out`: NOT_THE_CASE 44, STILL_POSSIBLE 9
- `_is_new_occurrence`: SAME_AGAIN 15, NEW_ONE 10
- `about_item`: ABOUT_THIS_ITEM 140, ABOUT_SOMETHING_ELSE 62

Files: `train.jsonl`, `val.jsonl`, `report_only.jsonl` (one JSON item per line: `input.system` / `input.user` = the exact prompt, `input.reply` / `input.question`, `output` = the teacher's reading, plus provenance) - committed as `*.jsonl.gz` (`pandas.read_json(path, lines=True)` reads them directly), `stats.json`. Every field, and every task's labels and allowed values: `DATA_DICTIONARY.md` (`data_dictionary.json` for code). Blind labelling sheet for the gold set: `../_labelling/4_checker.csv`.
