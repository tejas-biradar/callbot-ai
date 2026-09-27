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
