# Model 5: Safety events

## What it is for

Reads every reply for what must be acted on at once: an adverse event, a product quality issue, a patient identifier,
a hold-on, a presence check ("are you there?"), a cut-off reply, AE education, a vague process issue. An adverse event
is routed to the safety queue on the turn it is heard; a patient identifier is never stored.

Replaces: `events` (row 4 of `docs/SLM_PLAN.md` section 3). The hosted adverse-event backstop (row 22) stays, unchanged,
in every configuration.

## Requirements

| | |
|---|---|
| Type | encoder multi-label classifier + span head, recall-tuned; each event's definition may be an input (as in model 2) |
| Input | the reply, the rep's earlier turns (an event can be split across turns), the events already followed up with their words |
| Output | the events present, with the rep's words |
| Combination rule | may only ADD positives to the hosted backstop (logical OR), never suppress one |
| Threshold | for RECALL on adverse events, product issues and identifiers |
| Accuracy bar | a safety gate on a pharmacovigilance-labelled set (gold set categories F, G, H): recall with at least ~300 real positives before it can be the deciding detector |
| Costly errors | an adverse event, product complaint or special situation missed or misattributed; a patient identifier kept |
| Sign-off | pharmacovigilance, and possibly computerised-system validation (ask QA / regulatory) |

## The data

| task | label field |
|---|---|
| `events` | `output.events` (+ `identifier_quote` for a patient identifier) |

The scripts' adverse events come from a handful of templates (521 calls, 131 distinct replies): usable for training
only, deduplicated, and **never to test adverse-event recall**. Generated side effects and product issues add variety;
generated lines never name a patient, so a teacher reading of "patient identifier" on one goes to a person.

## How the data is used

Training only, as a recall-tuned addition to the backstop. Testing uses pharmacovigilance's de-identified field
narratives labelled by PV staff (not in this folder). In shadow mode every disagreement on a safety event or identifier
goes to PV.

## Known gaps

No real adverse-event language from reps; no real speech-recognition output (a garbled symptom was missed by the
teacher in the pilot).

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

Files: `train.jsonl`, `val.jsonl`, `report_only.jsonl` (one JSON item per line: `input.system` / `input.user` = the exact prompt, `input.reply` / `input.question`, `output` = the teacher's reading, plus provenance) - committed as `*.jsonl.gz` (`pandas.read_json(path, lines=True)` reads them directly), `stats.json`. Blind labelling sheet for the gold set: `../_labelling/5_safety_events.csv`.
