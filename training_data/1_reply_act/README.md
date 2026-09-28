# Model 1: Reply act

## What it is for

Every rep reply is first read for what it DOES, before its content is used: did it answer, say more, correct something,
ask the bot a question, drift off the visit, ask to stop, ask to wait, or agree to answer ("sure, one sec")? The engine
decides the flow of the call from this (a question back is clarified, a hold pauses, a stop goes to the close).

Replaces these hosted readings in `callbot/debrief/comprehend.py`: `move`, `waits`, `asks_about`
(rows 1-3 of `docs/SLM_PLAN.md` section 3). Runs on every turn.

## Requirements

| | |
|---|---|
| Type | encoder classifier with three heads (or three tasks with a task indicator) |
| Input | the bot's last line, the rep's reply, a short summary of what is on record, the question's topic |
| Output | `move`: answers, more_info, correction, question, off_topic, stop, resume, will_do (+ also_says_more, about_patients flags); `waits`: ASKS_TO_WAIT / GOES_ON; `asks_about`: ABOUT_THE_QUESTION, REPEAT, WHAT_IS_RECORDED, OTHER |
| Latency | ~10 ms per reply on GPU (the hosted reading takes ~0.8 s) |
| Accuracy bar | non-inferior to the hosted reader on the gold set (category A), per costly class |
| Costly errors | a stop missed or invented (ends or traps the call); "sure" read as an answer (the question is lost); a wait missed (the bot talks over the rep); a question back read as an answer |
| Calibration | calibrated scores; uncertain replies go to the hosted reader (cascade) |

## The data

| task | label field | notes |
|---|---|---|
| `move` | `output.move` (+ flags) | the scripts are ~97% `answers`; the rare classes come from the generated off-script lines |
| `waits` | `output.outcome` | ASKS_TO_WAIT is rare in the scripts (one); generated holds fill it |
| `asks_about` | `output.outcome` | only asked when `move = question` |

Each item's `input.user` is the exact prompt the hosted reader got; `input.reply` and `input.question` are the parts a
classifier reads.

## How the data is used

- `train.jsonl` to train, `val.jsonl` for early stopping and calibration; split by cluster (the normalised reply), so
  no reply is on both sides.
- `report_only.jsonl` (the corpus dev split, the one the prompts were tuned on): reported, never used to decide.
- Labels are the teacher's (MiniMax-M3 via the production prompts): training material only. The decision to swap is
  made on the gold set labelled by the domain team (`../_labelling/1_reply_act.csv`, teacher answer hidden).
- Items with `teacher_disagrees_with_behaviour` (e.g. a line written as a hold that the teacher read as a stop) go to
  a person before they are trained on.

## Known gaps

The scripts are on-script: almost no questions back, corrections, stops or holds in the reps' own words. Real speech
recognition output does not exist yet; the ASR-style lines are written by a model.

---

## Data in this folder (written by `training/build_datasets.py`)

| split | items |
|---|---|
| report_only | 896 |
| train | 10136 |
| val | 1218 |

- distinct reply clusters: 4982; from the domain scripts: 4506; generated off-script: 7744
- need a person before training (`needs_human`): 126
- teachers: MiniMax-M3

| task | items |
|---|---|
| `move` | 6982 |
| `waits` | 5005 |
| `asks_about` | 263 |

Label distribution (all splits):

- `waits`: GOES_ON 4566, ASKS_TO_WAIT 396
- `move`: answers 5592, will_do 351, question 263, correction 247, more_info 199, resume 131, off_topic 108, stop 91
- `asks_about`: ABOUT_THE_QUESTION 117, WHAT_IS_RECORDED 105, REPEAT 35, OTHER 6

Files: `train.jsonl`, `val.jsonl`, `report_only.jsonl` (one JSON item per line: `input.system` / `input.user` = the exact prompt, `input.reply` / `input.question`, `output` = the teacher's reading, plus provenance) - committed as `*.jsonl.gz` (`pandas.read_json(path, lines=True)` reads them directly), `stats.json`. Blind labelling sheet for the gold set: `../_labelling/1_reply_act.csv`.
