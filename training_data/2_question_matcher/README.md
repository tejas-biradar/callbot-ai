# Model 2: Question matcher

## What it is for

Reads a reply AGAINST A DEFINITION taken from the tree: did it answer the question asked; which later questions does it
already speak to; which of the question's outcomes does it state (e.g. proceeding / delaying / undecided; resolved /
still open / no update for an account barrier); which facts does it state literally; does it raise a barrier. These
readings decide what is recorded and which questions are skipped.

Replaces: `answers`, routing (`_route_raw`), `states_barrier`, `outcome`, `said` (rows 6-8, 10, 11 of
`docs/SLM_PLAN.md` section 3).

## Requirements

| | |
|---|---|
| Type | encoder cross-encoder: (definition text, reply) pairs with a task indicator, plus a span head for the rep's words |
| Input | the definition from the tree (the question's `asks_for`, an outcome's or a fact's definition), the reply, the task |
| Output | per pair: answered / partly / other subject, or states this outcome / fact or not, with the proving span |
| Why pairs | new questions and outcomes are new DEFINITION TEXT, not new output heads: the tree can grow without retraining the head |
| Latency | ~10 ms per pair; routing scores every open question, so batch the pairs |
| Accuracy bar | non-inferior to the hosted reader on the gold set (categories D, E, and J for routing), per costly class |
| Costly errors | an invented outcome or fact (a false claim in the record or the next line); a wrong skip (a question lost); a barrier status written wrongly to the account |
| Proof | an outcome or fact without the rep's own words as proof is not used - keep the span head |

## The data

| task | label field |
|---|---|
| `answers` | `output.outcome` (ANSWERED / OTHER_SUBJECT) |
| `_route_raw` | `output.filed` (topic ids with quotes) |
| `outcome` | `output.outcome` + `output.quote`; the labels are the node's outcomes, given in the prompt |
| `said` | `output.said` (fact ids with quotes) |
| `states_barrier` | `output.outcome` |

Account-barrier items (generated, `behaviour: barrier_*`) carry the five statuses: resolved, partly_resolved,
still_open, no_update, disputed. An answer with no readable status is `no_update` by the tree's rule, not by the model.

## How the data is used

Train / val / report-only as for every model (split by cluster; report-only is never used to decide). Teacher labels
train; the gold set labelled by the domain team decides (`../_labelling/2_question_matcher.csv`). Items where the
teacher's status contradicts the barrier behaviour a line was written for go to a person first.

## Known gaps

"Answered" is ~99% positive in the scripts; the off-script tangents fill OTHER_SUBJECT. Outcomes for rare branches
(maintenance, discontinued) are thin.

---

## Data in this folder (written by `training/build_datasets.py`)

| split | items |
|---|---|
| report_only | 941 |
| train | 10840 |
| val | 1310 |

- distinct reply clusters: 4547; from the domain scripts: 4319; generated off-script: 8772
- need a person before training (`needs_human`): 55
- teachers: MiniMax-M3

| task | items |
|---|---|
| `said` | 3992 |
| `_route_raw` | 3797 |
| `answers` | 2918 |
| `outcome` | 2384 |

Label distribution (all splits):

- `outcome`: no_update 353, still_open 322, not_scheduled 269, yes 207, moving 165, delaying 134, resolved 127, partly_resolved 109, disputed 99, undecided 70
- `answers`: ANSWERED 2330, OTHER_SUBJECT 587

Files: `train.jsonl`, `val.jsonl`, `report_only.jsonl` (one JSON item per line: `input.system` / `input.user` = the exact prompt, `input.reply` / `input.question`, `output` = the teacher's reading, plus provenance) - committed as `*.jsonl.gz` (`pandas.read_json(path, lines=True)` reads them directly), `stats.json`. Blind labelling sheet for the gold set: `../_labelling/2_question_matcher.csv`.
