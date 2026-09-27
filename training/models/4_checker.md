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
