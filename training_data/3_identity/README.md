# Model 3: Identity

## 1. What the model is

Reads **who the rep visited**: the doctor's name (including a spelled last name), the account, the city and state,
and other physicians named. It also reads what the rep's reply to the roster match **means**: yes; same doctor but a
different office; a different doctor; no, without saying what is different. The visit is attached to a doctor's
record from this, so an error writes the call into the wrong doctor's history.

It replaces two hosted readings: `identity` and `match_reply`.

## 2. What is expected of it

| | |
|---|---|
| Type | encoder token classifier for the names and places + a sequence classifier for the roster verdict |
| Latency | ~10 ms |
| Accuracy bar | at least as good as the hosted reader on the gold set (category B), with at least 30 items per verdict other than CONFIRMS |
| Must not | read a rejection as a confirmation; put a city into the account field; merge another physician into the visited doctor |

## 3. Classes

**Spans** (task `identity`): `hcp_name` (the doctor as said), `last_name`, `account`, `location`, `other_names` (every
other physician named); plus `has_first_and_last_name` (true / false).

**Roster verdict** (task `match_reply`, label `output.verdict`):

| class | meaning | example reply to "I found Dr. Elena Marsh at Lakeshore Urology in Chicago. Is that right?" |
|---|---|---|
| `CONFIRMS` | yes, that is who and where | "Yes, that's her." |
| `SAME_DOCTOR_OTHER_PLACE` | right doctor, different account or office | "Right doctor, but she's at the Evanston office now." |
| `OTHER_DOCTOR` | a different doctor | "No, I saw Dr. Chen." |
| `REJECTS_NO_DETAIL` | no, without saying what differs | "No, that's not right." |
| `UNCLEAR` | cannot tell | "Hmm." |

With a rejection, `doctor` / `account` / `location` hold what the rep gave instead.

## 4. How to use the data

```python
import pandas as pd
df = pd.read_json("training_data/3_identity/train.jsonl.gz", lines=True)
df = df[~df.needs_human]
match = df[df.task == "match_reply"]
y = match.output.map(lambda o: o["verdict"])
# the roster offer is in input.question (the bot's line); the reply in input.reply
```

For span training, locate each output value (`hcp_name`, `account`, ...) in `input.reply` to get token labels; values
not found verbatim are normalised names and can be trained as sequence targets instead.

## 5. How to train it

1. Token classification (BIO tags for DOCTOR, ACCOUNT, LOCATION, OTHER_DOCTOR) over the reply, with the question as
   context.
2. Sequence classification for the verdict over (the roster offer, the reply).
3. Class weights: most roster replies in the scripts are confirmations; the generated lines add rejections.
4. Decide on the gold set (`../_labelling/3_identity.csv`).

## 6. Expected output at inference

| bot asked | rep said | expected output |
|---|---|---|
| "Who did you meet with, and what was the account?" | "Dr. Elena Marsh at Lakeshore Urology, Chicago." | `{"hcp_name": "Dr. Elena Marsh", "last_name": "Marsh", "has_first_and_last_name": true, "account": "Lakeshore Urology", "location": "Chicago", "other_names": []}` |
| "Can you spell the last name?" | "W-H-I-T-A-K-E-R" | `{"last_name": "Whitaker", ...}` |
| roster offer (above) | "No, I sat down with Dr. Singh, same group." | `{"doctor": "Dr. Singh", "account": "", "location": "", "verdict": "OTHER_DOCTOR"}` |

## 7. Known gaps

Few spelled names and lower-case typed names; non-physician contacts (office manager, nurse navigator) need more items.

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

Files: `train.jsonl`, `val.jsonl`, `report_only.jsonl` (one JSON item per line: `input.system` / `input.user` = the exact prompt, `input.reply` / `input.question`, `output` = the teacher's reading, plus provenance) - committed as `*.jsonl.gz` (`pandas.read_json(path, lines=True)` reads them directly), `stats.json`. Every field, and every task's labels and allowed values: `DATA_DICTIONARY.md` (`data_dictionary.json` for code). Blind labelling sheet for the gold set: `../_labelling/3_identity.csv`.
