# Model 6: Small LLM

## What it is for

The readings that need judgement or writing, not a label pick:

- **the memory reading**: before a question is asked, what has the rep ALREADY said to it anywhere in the call (nothing,
  part, all; which parts are missing; the rep's words; a short restatement), and whether they ruled out what it
  presumes. The engine decides from this whether to ask, skip and say back, or drop a question - the design rests on it.
- **placement**: the patients in a reply, where each stands (being evaluated, eligible, decided, on treatment,
  discontinued), and the counts, with the rep's words as proof.
- **the restatement**: the short "Noted - ..." line said back to the rep.

Replaces: `hear` and the premise reading (rows 19-20), `placement` (row 14), `reflect` (row 17) in `docs/SLM_PLAN.md`
section 3.

## Requirements

| | |
|---|---|
| Type | generative, 3-8B, LoRA fine-tuned, JSON output |
| Input | memory: the whole conversation (typically 1,500-3,000 tokens), the question, its `asks_for`, premise and parts; placement: the reply, the patients on record, the previous visit's counts; restatement: the rep's words |
| Output | the same JSON schemas as the hosted readings (`HeardReading`, `PremiseReading`, `PlacementReading`, the restatement text) |
| Latency | ~50-150 ms per call with short JSON output |
| Accuracy bar | the memory reading must BEAT the hosted reader on the gold set's memory items (category J) before it leaves the cascade; placement on category C; restatements pass the faithfulness check (model 4) |
| Costly errors | a wrong skip (a question lost); a claim the rep never made ("You mentioned ..."); a patient placed as eligible when eligibility is not established; a restatement that drops a hedge or safety content |
| Proof | words not found in the rep's own lines count as nothing heard - the engine enforces it; train for it |

## The data

| task | label field | notes |
|---|---|---|
| `HeardReading` | `rep_words`, `restated`, `still_missing`, `gives` | whole conversation per item |
| `PremiseReading` | `confirming_words`, `ruling_words`, `premise`, `restated` | |
| `placement` | `cases`, counts with quotes, flags | **needs a person**: the teacher was wrong on 29% of patient lists |
| `reflect` | the restatement text, and whether it was kept | **needs a person**: 4 of 11 were wrong in review |

Generated barrier lines "mentioned earlier" add memory items for account barriers.

## How the data is used

Fine-tune on train, early-stop on val; report-only is reported, never used to decide. Placement and restatement items
are trained on only after a person checks them. The decision uses the domain team's gold set
(`../_labelling/6_small_llm.csv`). Before training a restatement writer, test the extractive fallback (the rep's own
words) with the domain team.

## Known gaps

Memory positions with corrections, look-alike answers and two-part questions are thin in the scripts; the generated
off-script calls add some. Placement needs human labels before it is usable at all.
