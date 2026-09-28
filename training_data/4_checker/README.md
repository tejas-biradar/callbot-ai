# Model 4: Checker

## What it is for

The second looks. A first reading proposes something costly - skip a question, drop one as not applicable, raise an
event, place a patient as eligible, pass over an account barrier on earlier words, speak a restatement - and a separate,
narrow check confirms it. Each exists because the first reading made a measured kind of mistake (wrong skips fell from
9.6% to 1.1% once they were added). The checker must stay INDEPENDENT of the readings it checks: if it shares their
model, it shares their mistakes and checks nothing.

Replaces: the second looks (rows 5, 9, 15, 21, 23 of `docs/SLM_PLAN.md` section 3) and the faithfulness check `_check`
(row 16).

## Requirements

| | |
|---|---|
| Type | encoder pair classifier with a task indicator |
| Input | the reading or restatement being checked, and the text it is based on (the rep's words; the item on the account's file) |
| Output | per task, a two-way label (e.g. NOTHING_NEW / SOMETHING_NEW, TOLD_US / NOT_TOLD, ABOUT_THIS_ITEM / ABOUT_SOMETHING_ELSE, FAITHFUL / CHANGES_OR_ADDS) |
| Thresholds | set for PRECISION on the costly side: a check that lets a wrong skip or an unfaithful restatement through is worse than one that asks once more |
| Latency | ~10 ms |
| Accuracy bar | non-inferior on the gold set per task; faithfulness on category K |
| Faithfulness rule | dropping safety content, a barrier or a hedge counts as a change ("tentatively the 18th" -> "the 18th" is unfaithful) |

## The data

| task | what it checks |
|---|---|
| `_nothing_left` | before a question is taken as answered by earlier words |
| `_rules_out`, `RulesOutReading` | before a question is dropped as not applicable |
| `_makes_pointless` | before routing skips a later question |
| `_is_identifier`, `_is_presence_check`, `_is_new_occurrence` | before an event is acted on |
| `_eligibility_established`, `_speaks_of_a_patient` | before a patient is placed as eligible |
| `_says_fact` | before a stated fact licenses a wording |
| `about_item` | before a documented account barrier is passed over on earlier words (are they about THIS item?) |
| `_check` | whether a restatement is faithful to the rep's words |

## How the data is used

Train / val / report-only split by cluster; teacher labels train; the gold set decides (`../_labelling/4_checker.csv`).
For faithfulness, the checker must also be evaluated on the actual outputs of whatever restatement writer is kept
(model 6), since its errors and the writer's are correlated.

## Known gaps

Positives for several checks are rare (presence checks, new occurrences). `about_item` data comes only from the
generated barrier lines.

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

Files: `train.jsonl`, `val.jsonl`, `report_only.jsonl` (one JSON item per line: `input.system` / `input.user` = the exact prompt, `input.reply` / `input.question`, `output` = the teacher's reading, plus provenance) - committed as `*.jsonl.gz` (`pandas.read_json(path, lines=True)` reads them directly), `stats.json`. Blind labelling sheet for the gold set: `../_labelling/4_checker.csv`.
