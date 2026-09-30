# Model 2: Question matcher

## 1. What the model is

A cross-encoder that reads a rep's reply **against a definition taken from the tree** and says whether the reply
matches it, with the rep's words as proof. The same model answers five related questions:

- did the reply answer the open question asked? (`answers`)
- which later questions does it already speak to? (routing, `_route_raw`)
- which of the question's closed answers does it state? (`outcome`: e.g. proceeding / delaying / undecided; for an
  account barrier resolved / still open / no update)
- which facts does it state literally? (`said`: "access is currently an issue", "the account wants staff training")
- does it raise a barrier? (`states_barrier`)

These readings decide what goes into the call log and which questions are skipped. Because the definition is part of
the input, **a new question or outcome in the tree is new text, not a retrain**.

## 2. What is expected of it

| | |
|---|---|
| Type | encoder cross-encoder over (definition, reply) pairs with a task prefix, plus a span head for the proving words |
| Latency | ~10 ms per pair; routing scores every open question, so batch the pairs (a few ms each) |
| Accuracy bar | at least as good as the hosted reader on the gold set (categories D, E, J), per costly class |
| Must not | invent an outcome or fact (it becomes a false claim in the log or in the next line); skip a question on words about something else; write a wrong barrier status to the account |
| Proof | a positive without the rep's words as its span is not used - keep the span head |

## 3. Classes

| task | classes (label field) | meaning |
|---|---|---|
| `answers` | `ANSWERED` / `OTHER_SUBJECT` (`output.outcome`) | the reply answers the open question / talks about something else |
| `outcome` | the asked question's own outcomes (`output.outcome`), or `""` | one of the definitions listed in the prompt, proved by `output.quote` |
| `said` | fact ids from the tree (`output.said[].fact`) | each fact the reply states literally, with `quote` |
| `_route_raw` | topic ids listed in the prompt (`output.filed[].node`) | later questions the reply already speaks to, with `quote` |
| `states_barrier` | `BARRIER` / `NOTHING_RAISED` | whether a text names a barrier |

Outcome sets (from the tree), for example: `decision_status`: proceeding, delaying, not_starting, undecided;
`insertion_scheduled`: scheduled, not_scheduled; `account_barrier_1`: resolved, partly_resolved, still_open,
no_update, disputed. The full list per question is in `DATA_DICTIONARY.md`.

## 4. How to use the data

```python
import pandas as pd, re
df = pd.read_json("training_data/2_question_matcher/train.jsonl.gz", lines=True)
df = df[~df.needs_human]
oc = df[df.task == "outcome"]
# the definitions are listed in the prompt; one training pair per (definition, reply): positive if it is the label
```

- **Input pairs**: build (definition text, reply) pairs from `input.user`, which lists the question's outcomes or facts
  with their definitions; the positive is the one in `output`, the others are negatives. For `answers`, the pair is
  (the question's `asks_for`, the reply).
- **Span labels**: `output.quote` / `output.said[].quote` / `output.filed[].quote` are the rep's words; find them in
  `input.reply` for span supervision.
- Splits, `count`, `cluster`, `source`: as in `DATA_DICTIONARY.md`.

## 5. How to train it

1. Cross-encoder (e.g. DeBERTa-v3-base) over `[task] definition [SEP] reply`, binary "states it / does not", plus a
   start/end span head on the reply.
2. Hard negatives: the other outcomes of the same question, and replies that mention the topic without stating the
   outcome ("it came up again with the office manager" does not state a barrier's status).
3. Calibrate on `val`; set thresholds for precision on the costly side (an invented outcome is worse than a missed one:
   a missed one is asked again).
4. Decide on the domain team's gold set (`../_labelling/2_question_matcher.csv`).

## 6. Expected output at inference

| question / definition | rep said | expected output |
|---|---|---|
| "Is she proceeding with INLEXZO, delaying, not starting, or undecided?" | "She's going ahead, but waiting on the PA." | `{"quote": "She's going ahead", "outcome": "proceeding"}` |
| "Any update on the Blue Cross prior authorization?" | "One got approved, the other's still with Blue Cross." | `{"quote": "One got approved, the other's still with Blue Cross.", "outcome": "partly_resolved"}` |
| "Any update on that from this visit?" | "the PA thing came up again" | `{"quote": "", "outcome": ""}` (a mention states no status) |
| "Do you know the planned site and support?" (answers) | "Traffic was bad today." | `{"reply_is_about": "traffic", "outcome": "OTHER_SUBJECT"}` |
| facts: access_issue_raised | "Coverage is still the hold-up." | `{"said": [{"fact": "access_issue_raised", "quote": "Coverage is still the hold-up."}]}` |

## 7. Known gaps

`ANSWERED` is common in the scripts; off-script tangents fill `OTHER_SUBJECT`. Outcomes on rare branches (maintenance,
discontinued) are thin. Barrier statuses come only from generated lines.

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

Files: `train.jsonl`, `val.jsonl`, `report_only.jsonl` (one JSON item per line: `input.system` / `input.user` = the exact prompt, `input.reply` / `input.question`, `output` = the teacher's reading, plus provenance) - committed as `*.jsonl.gz` (`pandas.read_json(path, lines=True)` reads them directly), `stats.json`. Every field, and every task's labels and allowed values: `DATA_DICTIONARY.md` (`data_dictionary.json` for code). Blind labelling sheet for the gold set: `../_labelling/2_question_matcher.csv`.
