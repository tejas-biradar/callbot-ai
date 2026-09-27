# Model 3: Identity

## What it is for

Who the rep visited: the doctor's name (including a spelled last name), the account, the city / state, other physicians
named; and what the rep's reply to the roster match MEANS (confirms, same doctor at another place, another doctor,
rejects without detail). The visit is attached to a doctor's record from this, so a wrong reading writes the log into
the wrong doctor's history.

Replaces: `identity`, `match_reply` (rows 12-13 of `docs/SLM_PLAN.md` section 3).

## Requirements

| | |
|---|---|
| Type | encoder span tagger (names, account, location) + classifier (roster verdict) |
| Input | the question and the reply; for the verdict, what the roster offered (doctor, account, location) |
| Output | spans: doctor, last name, account, location, other physicians; verdict: CONFIRMS, SAME_DOCTOR_OTHER_PLACE, OTHER_DOCTOR, REJECTS_NO_DETAIL, UNCLEAR |
| Latency | ~10 ms |
| Accuracy bar | non-inferior on the gold set (category B), with at least 30 items for each verdict besides CONFIRMS |
| Costly errors | the visit logged against the wrong doctor; a rejection read as a confirmation; the account overwritten by a city |

## The data

| task | label field |
|---|---|
| `identity` | `output` fields (hcp_name, last_name, account, location, other_names, has_first_and_last_name) |
| `match_reply` | `output.verdict` (+ doctor / account / location when the rep gives a different one) |

Every roster reply in the scripts is a confirmation; the generated lines add rejections, other doctors, other places and
loose confirmations.

## How the data is used

Train / val / report-only split by cluster; teacher labels train; the domain team's gold set decides
(`../_labelling/3_identity.csv`). A generated rejection the teacher reads as a confirmation goes to a person.

## Known gaps

Spelled names ("F as in Frank ...") and lower-case typed names are few; non-physician contacts (office manager, nurse
navigator) need more items.

---

## Data in this folder (written by `training/build_datasets.py`)

| split | items |
|---|---|
| report_only | 143 |
| train | 1162 |
| val | 102 |

- distinct reply clusters: 1047; from the domain scripts: 782; generated off-script: 625
- need a person before training (`needs_human`): 9
- teachers: MiniMax-M3

| task | items |
|---|---|
| `identity` | 731 |
| `match_reply` | 676 |

Label distribution (all splits):

- `match_reply`: CONFIRMS 378, SAME_DOCTOR_OTHER_PLACE 101, OTHER_DOCTOR 99, REJECTS_NO_DETAIL 96, UNCLEAR 2

Files: `train.jsonl`, `val.jsonl`, `report_only.jsonl` (one JSON item per line: `input.system` / `input.user` = the exact prompt, `input.reply` / `input.question`, `output` = the teacher's reading, plus provenance) - committed as `*.jsonl.gz` (`pandas.read_json(path, lines=True)` reads them directly), `stats.json`. Blind labelling sheet for the gold set: `../_labelling/3_identity.csv`.
