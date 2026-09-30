# Model 6: Small LLM (the SLM)

## 1. What the model is

A small generative model, fine-tuned for the readings that need **judgement or writing**, not a label pick:

- **the memory reading** (`HeardReading`): before a question is asked, what has the rep ALREADY said to it anywhere in
  the call - nothing, part or all; which parts are missing; the rep's own words; a short restatement. The bot decides
  from this whether to ask the question, skip it and say back what was heard, or drop it. **The design rests on it.**
- **the premise reading** (`PremiseReading`): has the rep ruled out what the question presumes?
- **placement**: the patients in a reply, where each stands (being evaluated, eligible, decided, on treatment,
  discontinued), and the counts, each with the rep's words as proof.
- **the restatement** (`reflect`): the short "Noted - ..." line said back to the rep.

It replaces the hosted `hear` (memory and premise), `placement` and `reflect` readings.

## 2. What is expected of it

| | |
|---|---|
| Type | generative, 3-8B parameters, LoRA fine-tuned, JSON output (e.g. Qwen2.5-7B-Instruct or Llama-3.1-8B-Instruct) |
| Input length | the memory reading sees the whole conversation: typically 1,500-3,000 tokens |
| Latency | ~50-150 ms per call with short JSON output, batched on a GPU |
| Accuracy bar | the memory reading must BEAT the hosted reader on the gold set's memory items (category J) before it runs without the hosted fallback; placement on category C; restatements must pass the faithfulness check (model 4) |
| Must not | copy words the rep never said (the engine counts them as nothing heard); claim the rep "mentioned" something they did not; turn a hedge into a fact; place a patient as eligible when eligibility is not established |

## 3. Outputs ("classes")

| task | output | key values |
|---|---|---|
| `HeardReading` | `rep_words`, `restated`, `still_missing`, `gives` | `gives`: `NOTHING` (not spoken to), `PART` (some of it), `ALL` (everything it asks for) |
| `PremiseReading` | `confirming_words`, `ruling_words`, `premise`, `restated` | `premise`: `STANDS` / `RULED_OUT` |
| `placement` | `cases[]` (`who`, `phase`, `count`), `identified` + `identified_quote`, `started` + `started_quote`, `flags`, `count_retracted` | `phase`: `U` being evaluated, `B` eligible / decision open, `C` decided / in execution, `M` on treatment, `D` discontinued |
| `reflect` | `text` (the restatement), `kept` (what production kept; `''` = dropped) | at most ~14 words, starts with "Noted", faithful |

## 4. How to use the data

```python
import json, pandas as pd
df = pd.read_json("training_data/6_small_llm/train.jsonl.gz", lines=True)
ready = df[~df.needs_human]                              # placement and restatement need a person first
sft = [{"messages": [{"role": "system", "content": r.input["system"]},
                     {"role": "user", "content": r.input["user"]},
                     {"role": "assistant", "content": json.dumps(r.output)}]}
       for r in ready.itertuples()]                      # chat-format SFT pairs: the exact production prompt -> the JSON
```

- The prompt (`input.system` + `input.user`) is exactly what production sends, so train on it as is.
- **Placement and restatement items are `needs_human`**: the teacher was wrong on 29% of patient lists and 4 of 11
  restatements. Train on them only after a person checks them; until then train the memory and premise readings.
- For `reflect`, train on items whose `kept` is non-empty (those passed production's checks), with `text` as the target.

## 5. How to train it

1. Supervised fine-tuning with LoRA (rank 16-64) on the chat pairs above; mask the loss to the assistant JSON.
2. Constrained decoding to the JSON schema at inference (the schemas are in `callbot/debrief/record.py`).
3. Evaluate on `val`: exact match of `gives` / `premise` / phases; for `rep_words`, check the words are in the
   conversation (production discards any that are not).
4. Run with the hosted reader as a fallback (cascade) until it beats it on the gold set
   (`../_labelling/6_small_llm.csv`).

## 6. Expected output at inference

Memory reading. Question: "Has an INLEXZO insertion been scheduled?" Conversation so far includes
`REP: She's proceeding, but the office isn't ready to put anything on the calendar until the PA clears.`

```json
{"rep_words": "the office isn't ready to put anything on the calendar until the PA clears",
 "restated": "nothing is on the calendar until the PA clears", "still_missing": "", "gives": "ALL"}
```

Premise reading. Question presumes "there is a patient for whom an insertion could be scheduled"; rep said "No patients
for INLEXZO right now, she sends them to cystectomy."

```json
{"confirming_words": "", "ruling_words": "No patients for INLEXZO right now", "premise": "RULED_OUT",
 "restated": "there are no INLEXZO patients right now"}
```

Placement. Rep said "Four identified, one started, and a new one she's still evaluating."

```json
{"cases": [{"who": "already started", "phase": "M", "count": 1}, {"who": "identified, not started", "phase": "B", "count": 3},
           {"who": "a new one she's still evaluating", "phase": "U", "count": 1}],
 "identified_quote": "Four identified", "identified": 4, "started_quote": "one started", "started": 1,
 "flags": [], "count_retracted": false}
```

Restatement. Rep said "The ASC still has no buy-and-bill process, so they're holding the first case."
-> `{"text": "Noted - the ASC has no buy-and-bill process yet, so the first case is on hold."}`

## 7. Known gaps

Memory positions with corrections, look-alike answers and two-part questions are thin; placement needs human labels
before it is usable at all.

---

## Data in this folder (written by `training/build_datasets.py`)

| split | items |
|---|---|
| report_only | 1131 |
| train | 10840 |
| val | 1126 |

- distinct reply clusters: 7980; from the domain scripts: 5521; generated off-script: 7576
- need a person before training (`needs_human`): 5613
- teachers: MiniMax-M3

| task | items |
|---|---|
| `HeardReading` | 5226 |
| `reflect` | 4726 |
| `PremiseReading` | 2258 |
| `placement` | 887 |

Label distribution (all splits):

- `PremiseReading`: STANDS 2190, RULED_OUT 68
- `HeardReading`: NOTHING 3149, PART 1432, ALL 643

Files: `train.jsonl`, `val.jsonl`, `report_only.jsonl` (one JSON item per line: `input.system` / `input.user` = the exact prompt, `input.reply` / `input.question`, `output` = the teacher's reading, plus provenance) - committed as `*.jsonl.gz` (`pandas.read_json(path, lines=True)` reads them directly), `stats.json`. Every field, and every task's labels and allowed values: `DATA_DICTIONARY.md` (`data_dictionary.json` for code). Blind labelling sheet for the gold set: `../_labelling/6_small_llm.csv`.
