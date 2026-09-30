# Model 1: Reply act

## 1. What the model is

A small, fast classifier that reads a rep's reply and says **what the reply does**, before anything else about it is
used. Did the rep answer? Say something the question did not ask? Correct something earlier? Ask the bot a question?
Drift off the visit? Ask to stop, or to wait? Agree to answer ("sure, one sec") without answering yet? The bot decides
the flow of the call from this: a question back is clarified, a hold pauses the call, a stop goes to the close.

It replaces three hosted readings in `callbot/debrief/comprehend.py`: `move`, `waits`, `asks_about`. It runs on every
turn, so it is on the critical path.

## 2. What is expected of it

| | |
|---|---|
| Type | encoder classifier (e.g. DeBERTa-v3-base or ModernBERT-base) with one head per task, or one head with a task prefix |
| Latency | ~10 ms per reply on a GPU (the hosted reading takes ~0.8 s) |
| Accuracy bar | at least as good as the hosted reader on the domain team's gold set (category A), class by class for the costly classes |
| Must not | read a stop into a reply that only sounds final ("that's it"); read "sure" as the answer (the question would be lost); miss a request to wait (the bot talks over the rep) |
| Calibration | calibrated probabilities; replies below the confidence threshold go to the hosted reader (cascade) |

## 3. Classes

**`move`** (task `move`, label `output.move`; flags `also_says_more`, `about_patients`)

| class | meaning | example reply (to the question asked) |
|---|---|---|
| `answers` | answers the question, fully or partly, even with "no" or "I don't know" | "Not yet scheduled." to "Has an insertion been scheduled?" |
| `more_info` | does not answer it, but gives visit information | "Her office manager is new, by the way." |
| `correction` | changes something said earlier in the call | "Actually it's five identified, not four." |
| `question` | asks the bot something | "Sorry, which patient do you mean?" |
| `off_topic` | nothing to do with the visit | "Traffic on 270 was terrible." |
| `stop` | asks to end the call now | "I gotta run, pulling into my next account." |
| `resume` | only says they are back / ready | "Okay, I'm back." |
| `will_do` | agrees to give information but has not yet | "Sure, one sec, let me spell it." |

Flags: `also_says_more` = it answers AND adds other visit information; `about_patients` = it mentions a patient not
mentioned before in the call.

**`waits`** (label `output.outcome`): `ASKS_TO_WAIT` = when the reply ends the rep is still asking the bot to wait
("hang on, let me find my notes"); `GOES_ON` = anything else, including "one sec... okay, she's proceeding".

**`asks_about`** (label `output.outcome`, only when `move = question`): `ABOUT_THE_QUESTION` ("the new patient or the old
one?"), `REPEAT` ("say that again?"), `WHAT_IS_RECORDED` ("what have you got so far?"), `OTHER`.

## 4. How to use the data

Files in `training_data/1_reply_act/`: `train.jsonl.gz`, `val.jsonl.gz`, `report_only.jsonl.gz` (field meanings:
`DATA_DICTIONARY.md`).

```python
import pandas as pd
df = pd.read_json("training_data/1_reply_act/train.jsonl.gz", lines=True)
df = df[~df.needs_human]                                   # a person checks these first
move = df[df.task == "move"]
X = move.input.map(lambda i: f"Q: {i['question']}\nA: {i['reply']}")   # the bot's line and the rep's reply
y = move.output.map(lambda o: o["move"])
w = move["count"]                                          # optional sample weight: how often the item occurred
```

- **Input**: the bot's question and the rep's reply (`input.question`, `input.reply`). `input.user` holds the exact
  hosted prompt, which also carries a short summary of what is on record and the question's topic; add those if they
  help.
- **Splits**: train on `train`, early-stop and calibrate on `val`. `report_only` is reported, never used to decide.
  Split by `cluster` if you re-split; never by `id`.
- **Imbalance**: `answers` dominates. Use class weights or focal loss, and look at per-class recall, not accuracy.
- **Generated vs script**: `source` says which; report results separately for each.

## 5. How to train it

1. Encoder + classification heads (three heads, or one head with the task name as a prefix token).
2. Cross-entropy with class weights; 3-5 epochs; early stopping on `val` macro-F1.
3. Temperature scaling on `val` for calibrated probabilities.
4. Pick per-class thresholds from a cost matrix (a missed `will_do` or a false `stop` costs more than a false `more_info`).
5. Report per class on `val` and `report_only`, script and generated separately. The decision to replace the hosted
   reader is made on the domain team's gold set (`../_labelling/1_reply_act.csv`), not on these teacher labels.

## 6. Expected output at inference

Served behind `Comprehender.move` / `waits` / `asks_about`, returning the same JSON as the hosted reading:

| bot asked | rep said | expected output |
|---|---|---|
| "Can you spell the last name for me?" | "Sure, one sec." | `{"move": "will_do", "also_says_more": false, "about_patients": false}` |
| "Has an insertion been scheduled?" | "Not yet, and she's got a second patient she's watching." | `{"move": "answers", "also_says_more": true, "about_patients": true}` |
| "Any update on that from this visit?" | "Hang on, let me pull up my notes." | waits: `{"outcome": "ASKS_TO_WAIT"}` |
| "What came up at the visit?" | "One on INLEXZO, fine." | `{"move": "answers", ...}` (not `stop`) |
| "Is she proceeding?" | "Which patient do you mean?" | move `question`; asks_about `{"outcome": "ABOUT_THE_QUESTION"}` |

## 7. Known gaps

The scripts are on-script (almost no questions back, holds or stops); the generated lines fill those classes but are
written by a model. No real speech-recognition output yet.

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

Files: `train.jsonl`, `val.jsonl`, `report_only.jsonl` (one JSON item per line: `input.system` / `input.user` = the exact prompt, `input.reply` / `input.question`, `output` = the teacher's reading, plus provenance) - committed as `*.jsonl.gz` (`pandas.read_json(path, lines=True)` reads them directly), `stats.json`. Every field, and every task's labels and allowed values: `DATA_DICTIONARY.md` (`data_dictionary.json` for code). Blind labelling sheet for the gold set: `../_labelling/1_reply_act.csv`.
