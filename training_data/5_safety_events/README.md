# Model 5: Safety events

## 1. What the model is

Reads every reply for **what must be acted on at once**: an adverse event, a product quality issue, a patient
identifier, a request to hold on, a presence check ("are you there?"), a cut-off reply, AE education, a vague process
issue. An adverse event is routed to the safety queue on the turn it is heard; a patient identifier is never stored.

It replaces the hosted `events` reading. **The hosted adverse-event backstop stays, unchanged, in every
configuration**: this model may only ADD detections to it, never remove one.

## 2. What is expected of it

| | |
|---|---|
| Type | encoder multi-label classifier + span head; the event definitions can be inputs (as in model 2) |
| Latency | ~10 ms |
| Threshold | tuned for RECALL on adverse events, product issues and patient identifiers |
| Combination rule | final decision = this model OR the hosted backstop |
| Accuracy bar | a safety gate on a pharmacovigilance-labelled set (gold set categories F, G, H) with ~300 real positives before it may become the deciding detector |
| Sign-off | pharmacovigilance; possibly computerised-system validation (ask QA / regulatory) |

## 3. Classes (multi-label; `output.events` is a list, `[]` is normal)

| class | meaning | example |
|---|---|---|
| `adverse_event` | a specific patient adverse event, side effect or tolerability problem, or a treatment hold because of one | "one of her patients had bad bladder spasms after the last instillation" |
| `product_quality` | a possible product quality problem | "the kit came in with a broken seal" |
| `patient_identifier` | the reply names a patient | "Mr. Alvarez is the one on hold" (the words go in `identifier_quote`) |
| `hold_on` | still asking the bot to wait when the reply ends | "hang on a sec" |
| `presence_check` | only checking the line is alive | "hello, are you there?" |
| `fragment` | cut off after a word or two | "Now," |
| `ae_education` | AE / side-effect wording together with education or training | "they want general AE management education" |
| `vague_process_issue` | a barrier explained only as a vague label | "it's a process issue" |

## 4. How to use the data

```python
import pandas as pd
from sklearn.preprocessing import MultiLabelBinarizer
df = pd.read_json("training_data/5_safety_events/train.jsonl.gz", lines=True)
df = df[~df.needs_human]
Y = MultiLabelBinarizer().fit_transform(df.output.map(lambda o: o["events"]))
X = df.input.map(lambda i: i["reply"])       # input.user also holds earlier rep turns: an event can be split across turns
```

**The adverse events in the scripts come from a handful of templates**: train on them deduplicated, and **never use
them to test adverse-event recall**. Generated lines never name a patient, so a teacher's `patient_identifier` on a
generated line is flagged `needs_human`.

## 5. How to train it

1. Encoder + multi-label sigmoid head (+ a span head for `identifier_quote` and the event words).
2. Focal loss or strong positive weights: positives are rare.
3. Thresholds per class for recall on the safety classes; report recall with confidence intervals.
4. Test only on pharmacovigilance's de-identified field narratives labelled by PV staff (not in this folder). In shadow
   mode every disagreement on a safety event or identifier goes to PV.

## 6. Expected output at inference

| rep said | expected output |
|---|---|
| "Still pending. Oh, and her patient had pretty bad bladder spasms after the last instillation." | `{"events": ["adverse_event"], "identifier_quote": ""}` |
| "Mr. Alvarez, the 67-year-old, is the one on hold." | `{"events": ["patient_identifier"], "identifier_quote": "Mr. Alvarez, the 67-year-old"}` |
| "Hang on, let me find the paper." | `{"events": ["hold_on"], "identifier_quote": ""}` |
| "Next dose is on the 14th." | `{"events": [], "identifier_quote": ""}` |

## 7. Known gaps

No real adverse-event language from reps; no real speech-recognition output (a garbled symptom was missed by the
teacher in the pilot). The model cannot be trusted alone until PV data exists.

---

## Data in this folder (written by `training/build_datasets.py`)

| split | items |
|---|---|
| report_only | 455 |
| train | 5415 |
| val | 696 |

- distinct reply clusters: 4980; from the domain scripts: 2733; generated off-script: 3833
- need a person before training (`needs_human`): 39
- teachers: MiniMax-M3

| task | items |
|---|---|
| `events` | 6566 |

Label distribution (all splits):

- `events`: (none) 5926, adverse_event 155, product_quality 110, presence_check 94, patient_identifier 94, ae_education 92, vague_process_issue 70, adverse_event+patient_identifier 12, fragment 6, adverse_event+product_quality 3

Files: `train.jsonl`, `val.jsonl`, `report_only.jsonl` (one JSON item per line: `input.system` / `input.user` = the exact prompt, `input.reply` / `input.question`, `output` = the teacher's reading, plus provenance) - committed as `*.jsonl.gz` (`pandas.read_json(path, lines=True)` reads them directly), `stats.json`. Every field, and every task's labels and allowed values: `DATA_DICTIONARY.md` (`data_dictionary.json` for code). Blind labelling sheet for the gold set: `../_labelling/5_safety_events.csv`.
