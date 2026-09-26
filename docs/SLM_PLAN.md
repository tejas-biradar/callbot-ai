# Replacing the hosted LLM calls with in-house models

A plan for the data science team. It describes where the call-debrief bot uses language models today, which of
those calls can be replaced by models we train and serve ourselves on GPU, what data exists to train them, and how
each replacement will be judged before it goes live.

Scope: the debrief core (`callbot/debrief/`, `DIALOGUE_CORE=debrief`), the INLEXZO / OS tree. Code paths below are
relative to the repository root.

---

## 1. Why

Two reasons.

1. **Domain accuracy.** Today every decision is made by a general-purpose hosted model (gpt-5.4-mini, gpt-5.4-nano)
   steered by a prompt. The errors the domain team finds are domain-specific: a rep's "sure" read as an answer, "not
   at the moment" read as a request to pause, "one or two patients in mind" read as an eligible patient. A model
   trained on this domain's language should make fewer of these errors.
2. **Latency.** Each hosted call takes about 0.8-1.7 s. A turn makes 6-10 of them in two parallel waves, and reading
   a reply takes about 1.2 s at the median and 2-3.8 s at the 90th percentile. A small model on a local GPU answers in
   roughly 5-30 ms per call. The time budget for a voice turn is about one second end to end.

---

## 2. How the bot works (what the models are for)

A rep calls in after visiting a doctor. The bot walks a fixed tree of questions written by the domain team
(`fixtures/jnj/debrief/inlexzo_os_tree.json`). The model never writes a question and never picks one from free text.

For each rep reply, the bot:

1. **Reads the reply** with several small, separate model calls (`callbot/debrief/comprehend.py`, method `read`).
   Each call answers one narrow question: did the reply answer what was asked, did it mention an adverse event, which
   of the question's answers did it give, and so on.
2. **Updates a structured record** of the visit (`callbot/debrief/record.py`, `VisitRecord`): who was visited, the
   patients and where each stands, the rep's words per question, events, corrections.
3. **Decides the next question** from the tree and the record (`callbot/debrief/policy.py`). For each candidate
   question it also checks the conversation so far: has the rep already answered it, or said something that makes it
   pointless? This check is the "memory reading" (`Comprehender.hear`).
4. **Speaks** the domain team's wording, sometimes preceded by a short restatement of what the rep said. The
   restatement is the only generated text, and it is checked for faithfulness before it is spoken.

Almost all model calls are classification ("pick one of these labels") or extraction ("copy the rep's words that say
X"). That is why most of them can be replaced by small trained models.

---

## 3. Where models are used today

Every call below goes through `Comprehender._call` in `callbot/debrief/comprehend.py`, which sends a prompt and
parses a JSON answer into a Pydantic schema (schemas in `callbot/debrief/record.py`). Latencies are medians from
`python -m callbot.apps.latency_profile` on gpt-5.4-mini / gpt-5.4-nano.

| # | Method | What it decides | Output | When it runs | p50 |
|---|---|---|---|---|---|
| 1 | `move` | what the reply does: answers, more_info, correction, question, off_topic, stop, resume, will_do; plus "also says more" and "mentions a new patient" | 8-way label + 2 flags | every turn | 0.8 s |
| 2 | `waits` | is the rep still asking the bot to wait when the reply ends | yes / no | every turn | ~0.8 s |
| 3 | `asks_about` | if the rep asked a question: about the question, repeat it, what has been recorded, other | 4-way | when move = question | ~0.8 s |
| 4 | `events` | adverse event, product quality issue, patient identifier, hold on, presence check, cut-off reply, AE education, vague process issue | multi-label + quoted words | every turn | 0.8 s |
| 5 | `_is_identifier`, `_is_presence_check`, `_is_new_occurrence` | second looks before acting on an event | yes / no | when an event fires | ~0.8 s |
| 6 | `said`, `_says_fact` | facts the reply states literally (access issue raised, staff training wanted), with the rep's words | multi-label + quoted words | most turns | 0.9 s |
| 7 | `answers` | did the reply answer the question asked | ANSWERED / OTHER_SUBJECT | open questions | 0.9 s |
| 8 | `_route_raw` | which later questions the reply already speaks to, with the words | list of (question id, quote) | when the reply says more | 1.0 s |
| 9 | `_makes_pointless` | second look before a later question is skipped: would asking it add anything | TOLD_US / NOT_TOLD | per routed item | ~0.9 s |
| 10 | `states_barrier` | does the text raise a barrier | yes / no | some sweeps | ~0.8 s |
| 11 | `outcome` | which of a question's closed answers the reply states, with the proving words (e.g. proceeding / delaying / not starting / undecided; scheduled / not scheduled) | label from the question's own set, or none + quote | questions with outcomes | 0.9 s |
| 12 | `identity` | doctor's name, last name (incl. spelled out), account, city/state, other physicians named | extracted fields | identity turns | ~0.9 s |
| 13 | `match_reply` | the rep's reply to the roster match: confirms / same doctor, other place / other doctor / rejects / unclear, plus what differs | 5-way + fields | once per call | ~0.9 s |
| 14 | `placement` | patients on the treatment pathway (U evaluating, B eligible, C in execution, M on treatment, D stopped), counts with the words that state them, flags | list of cases + counts + flags | opener, new patients | 0.9 s |
| 15 | `_eligibility_established`, `_speaks_of_a_patient` | second looks on placements | yes / no | when placement finds B / U | ~0.8 s |
| 16 | `_check` (faithfulness) | does a restatement add, change or attribute anything the rep did not say | FAITHFUL / CHANGES_OR_ADDS + attribution words | before every say-back and recap | 0.9 s |
| 17 | `reflect` | the short spoken restatement ("Got it - the office is waiting on the approval.") | ≤14-word clause | when a question is skipped or re-asked | 1.7 s |
| 18 | `summarise` | one-sentence restatement of a long answer for the recap | ≤20-word sentence | between turns | ~1 s |
| 19 | `hear` (memory) | what the rep has already said, anywhere in the call, to one upcoming question: nothing / part / all, missing parts, the words, a restatement | label + quote + parts + text | per candidate question | 1.1 s |
| 20 | premise reading (inside `hear`) | has the rep ruled out what the question presumes | STANDS / RULED_OUT + words | per candidate question with a premise | 0.9 s |
| 21 | `_nothing_left`, `_rules_out` | second looks before a question is taken as answered or dropped | yes / no | when the memory proposes a skip | ~0.9 s |

The large model (gpt-5.4) is used only offline: writing test scenarios and judging test calls. It is not on the call
path and is out of scope here.

---

## 4. Proposed models

**The models are per kind of job, not per brand or role.** What varies by brand and role (the questions, what each
asks for, the answer labels and their definitions, the events) lives in the tree file, one per (brand, role). The
models take those as input rather than having them built in, the same way today's prompts do. Adding a brand or role
means a new tree file and examples from it in the training data, not new models. Section 4.1 shows how the jobs below
collapse into three served models.

The jobs, one entry per kind of task: Six are encoders (BERT-family models that read text and output labels or mark spans; they do
not generate text), one is a pair classifier for faithfulness, and one is a small generative model for the only text
the bot writes.

| Model | Type | Replaces (rows in section 3) | Output heads | Phase |
|---|---|---|---|---|
| **M1 reply act** | encoder, pair input (bot line, rep reply) | 1, 2, 3 | move (8), also_says_more, about_patients, waits, asks_about (4) | 1 |
| **M2 events and facts** | encoder, multi-label + span tagging | 4, 5, 6 | 8 event labels, 2 facts (and their negations), word spans for each | 1 |
| **M3 relevance** | cross-encoder (question text + what it asks for, candidate text) | 7, 8, 9, 10 | answered / partly / other subject; used as a scorer over every open question for routing, with a span | 1 |
| **M4 outcome** | cross-encoder + span | 11 | the question's own outcome labels (about 30 labels across 13 questions) or none, plus the proving span | 1 |
| **M5 identity and roster match** | encoder, span tagging + classification | 12, 13 | spans: doctor, last name, account, location, other physicians; first-and-last-name flag; match verdict (5) | 1 |
| **M6 patient placement** | encoder, span tagging + per-span classification | 14, 15 | patient mention spans, phase per mention (U/B/C/M/D), count spans, flags (4) | 2 |
| **M7 faithfulness** | cross-encoder (NLI style) | 16 | faithful / changes or adds; attributes-to-the-rep flag | 2 |
| **M8 restatement** | small generative model, fine-tuned | 17, 18 (and the `restated` fields of 19, 20) | one short clause / one sentence | 2 |
| **Memory** | stays on the hosted LLM | 19, 20, 21 | - | 3 |

Notes on the choices:

- **One model per kind of task, not one per method.** Several methods ask the same kind of question of different
  inputs. M3 is the clearest case: "does this text speak to this question?" covers the answered check, routing, the
  skip second look and the barrier check. Multi-head models (M1, M2, M5) share one encoder pass.
- **Extraction instead of generation where the output must be the rep's words.** Today several readings return a
  quote that the code then verifies against the reply (`_in_reply`, `_all_in`). A span-tagging model returns
  positions in the reply, so the quote is the rep's words by construction.
- **Label sets come from the tree.** Moves, events, flags, phases and outcomes are defined in the tree file. A model's
  label set must be generated from it, so that adding an outcome to the tree is a retraining event, not a code
  change. Outcome labels are per question: M4 takes the question as input and must choose among that question's
  labels only.
- **Placement is the one brand-specific job.** Its phases (U/B/C/M/D) follow INLEXZO's pathway (BCG failure,
  insertion). Other brands have other pathways. Giving the model the tree's phase definitions as input keeps it
  general; if that does not hold up, placement is the one head that may need per-pathway training.
- **Suggested base models.** A ModernBERT or DeBERTa-v3 base or large encoder for M1-M7 (ModernBERT reads up to
  ~8,000 tokens, which matters for the memory later). A 1-4B parameter instruction model for M8. These are starting
  points to benchmark, not decisions.

### 4.1 What is actually served: three models for all brands and roles

M1-M6 are all encoders reading similar inputs. They share one backbone with a separate small output head per job and
are served as one model.

| Served model | Covers | Used for |
|---|---|---|
| **Reader** (one encoder, multi-head) | M1 reply act, M2 events and facts, M3 relevance, M4 outcome, M5 identity and roster match, M6 placement | every brand and role |
| **Faithfulness checker** (pair classifier) | M7 | every brand and role |
| **Restatement writer** (small generative model) | M8 | every brand and role |
| hosted LLM, until phase 3 | the memory reading | every brand and role |

Trade-off to decide (section 10): one shared backbone is cheaper to serve and learns from all jobs' data; separate
models are easier to retrain one at a time. The heads can be split out later if one job needs its own schedule.

---

## 5. Context each model needs

Some decisions need only the latest reply. Others need the question, what is already on record, or the whole
conversation. Each model is trained and served with the same context the current prompt gives it.

| Model | Input at inference |
|---|---|
| M1 | the bot's last line (the question), the rep's reply, a short summary of what is on record (a correction only makes sense against something said earlier) |
| M2 | the rep's reply, the events already followed up in this call and their words (to tell a new adverse event from the same one mentioned again) |
| M3 | the question's wording and its `asks_for` text from the tree, and the candidate text (the reply, or earlier words being checked) |
| M4 | the question's wording, its outcome labels and their definitions, the reply |
| M5 | the question and the reply; for the roster match, the doctor, account and place that were offered |
| M6 | the reply and the patients already on record (so "the second one is now scheduled" updates the right patient) |
| M7 | the rep's words and the restatement |
| M8 | the rep's words to restate; for the recap, the question's topic |
| Memory | the whole conversation so far, the question, its `asks_for`, its `premise` and its parts |

Most history is carried by the structured record, not by the model: the engine passes each model the slice it needs.
The memory is the one job that needs the whole conversation. Two options for phase 3:

- a long-context encoder over the whole conversation (a debrief script is about 400 words at the median and 590 at
  most; live calls with talkative reps run longer, but typically within 1,500-3,000 tokens), or
- evidence first, then decision: M3 scores each of the rep's past sentences against the question, and a small
  classifier decides nothing / part / all from the top-scoring sentences.

---

## 6. Training data

### What exists

| Source | Location | Size | Use |
|---|---|---|---|
| Domain team's scripted calls | `../feedbacks/generated_os_training_transcripts_14k.xlsx` (loaded by `callbot.debrief.corpus.load_corpus`) | 1,407 calls, 19,945 bot turns, 19,945 rep turns; split dev 281 / held-out 1,126 | question-reply pairs; every bot turn maps to a tree question (`callbot/debrief/inventory.py`) |
| Test banks (written by the large model) | `.debrief_cache/*_bank.json` | answers 469; outcome 278 dev / 267 sealed; identity 108 / 108; filing (routing second look); facts 4 x 247; off-script 2 x 8 kinds x 14 | evaluation, and training for the dev halves only |
| Domain team review calls | `../feedbacks/` and `../feedbacks/feedback*/` (`.md` + `.json` exports; the later ones carry per-turn readings) | 11 calls so far | the hardest real cases; evaluation first, training with care |
| Domain labelling sheets | `docs/nbq/labelling/` (`bot_lines.csv`, `skip_candidates.csv`) | exported for the domain team | human labels for skips and bot lines once returned |
| Live gate transcripts | produced by `apps/live_judge_eval` | 12-24 calls per run | off-script rep behaviour written by the large model |

### What does not exist yet

- **Input-output pairs for each reading.** The on-disk reading cache (`.debrief_cache/readings.<model>.jsonl`, about
  140,000 entries for gpt-5.4-mini) stores only a hash of the prompt and the answer. It cannot be used for training as
  it is.
- **Step 1 is a logging replay:** add a hook in `Comprehender._call_model` that writes (method, inputs, output) to a
  file, then replay the domain scripts, the dev test banks and the off-script suites through gpt-5.4-mini. This
  produces a labelled set for every reading in section 3 with the exact inputs the model will see live.

### Cautions

1. **Distilled labels cap accuracy at the teacher.** A model trained only on gpt-5.4-mini's readings learns its
   mistakes. To beat it, part of the labels must be checked by people: the domain team's labelling sheets, and the
   cases from their reviews where the correct reading is known.
2. **The scripts are clean; real reps are not.** Every failure in the latest domain review came from behaviour the
   scripts never contain: "sure" to a spelling request (94 of 95 scripted replies spell the name at once), a question
   back to the bot (the scripts contain none except "are you there?"). Training data must include off-script replies:
   the domain review calls, the live-gate transcripts, and generated variants.
3. **Never train on sealed sets.** The `sealed` halves of the test banks and live scenarios are for reporting only.
   Keep them out of training so the comparison with gpt-5.4-mini stays honest.
4. **Class imbalance.** Events such as adverse events and patient identifiers are rare and safety-relevant. Report
   recall on them separately; do not let overall accuracy hide a missed adverse event.

---

## 7. How a model is judged

A model replaces its hosted call only if it matches or beats gpt-5.4-mini on held-out data, with the costly errors
counted separately.

### Per-model evaluation

| Model | Existing eval | Errors that matter most |
|---|---|---|
| M1 | off-script suites (`apps/deviation_eval`, `apps/deviation_random`) | a false "hold on" (the call pauses), "sure" read as an answer, a correction missed |
| M2 | off-script suites; adverse-event cases | a missed adverse event or patient identifier (safety); a false one (noise to the safety team) |
| M3 | `apps/answers_eval`, `apps/filing_eval` | a wrong skip (a question lost from the log) |
| M4 | `apps/outcome_eval` (dev / sealed) | an invented outcome (a claim the rep never made) |
| M5 | `apps/identity_eval` (dev / sealed) | the visit logged against the wrong doctor or account |
| M6 | placement cases from the scripts and reviews | a patient placed as eligible or on treatment without the rep saying so |
| M7 | `apps/recap_eval` | an unfaithful restatement accepted |
| M8 | `apps/recap_eval`, faithfulness pass rate | restatements that fail M7 (the bot then falls back to the rep's words) |

### System-level gates (run after any model is swapped in)

- `python -m callbot.apps.replay_eval --system policy --split dev` - next-question agreement with the domain
  scripts. Current: 91.1% strict, 96.6% counting skips the domain team approved.
- `python -m callbot.apps.deviation_eval --repeats 3` - hand-written off-script cases. Current: 145/150.
- `python -m callbot.apps.live_judge_eval --set sealed --n 12` (two runs) - unseen calls played by the large model,
  every bot line judged. Current: 4.9-5.4% of lines state something the rep never said, 8.5-9.0% ask for something
  already given.
- The domain team's review calls as scripts: `python -m callbot.apps.nbq run docs/nbq/scripts/domain6_*.txt`.
- `python -m callbot.apps.latency_profile` for per-turn time, and `python -m callbot.apps.load_check` for
  concurrency (no model needed).

Numbers from a single live-gate run vary by several points; compare over at least two runs, and read the flagged
lines, not just the rate.

---

## 8. Serving and integration

- **Hardware:** one GPU serves all encoders; they are small (roughly 100-400M parameters each). The generative model
  (M8) needs its own memory budget.
- **Interface:** each model is served behind the same method it replaces in `Comprehender`
  (`move`, `events`, `answers`, `outcome`, ...), with the same return type. The engine, the policy and the tree do not
  change. A setting per reading chooses between the hosted LLM and the in-house model, so each can be switched and
  rolled back independently.
- **Latency target:** a turn's reading in 0.1-0.3 s for phases 1 and 2, plus about 1 s for the memory reading until
  phase 3. The current `read` runs readings in two parallel waves; with millisecond models the waves can be simplified.
- **Offline tests:** `pytest` (625 tests) runs with a mock model and needs no GPU. Each in-house model needs a small
  fixture test with fixed inputs and expected labels.

### 8.1 Scalability

The models are designed to scale in four directions. For each, what makes it scale and what has to hold.

**More brands and roles.** The number of models does not grow. Each (brand, role) has its own tree file, and the
models read the tree's questions, labels and definitions as input (section 4). Adding one is a new tree file plus
examples from it in the training data and a retraining run - no new model, no code change. What has to hold: the
training data covers more than one tree, and each new tree is added to the evaluation sets before it goes live.
Placement is the one job tied to a treatment pathway (section 4, notes).

**More calls at the same time.** The models are stateless: each request carries its own input (the reply, the
question, the slice of the record it needs), and the call state stays in the engine. So model servers can be
replicated behind a load balancer, and requests from many calls can be batched on one GPU - encoders are well suited
to batching. What has to hold: the batching window stays small enough to keep the per-turn target (section 8), and
capacity is measured, not assumed. `python -m callbot.apps.load_check` already measures the service under concurrent
calls without a model (current result with the hosted LLM: no call hangs up to 32 at once; turns slow from about
1.5 s at 4 calls to 3-5 s at 32). Point it at the in-house models once they exist to size the GPUs.

**More jobs.** A new kind of reading is a new output head on the shared reader (section 4.1), trained on its own
labels, without retraining the others from scratch. A job that needs its own release schedule can be split into its
own model.

**Tree changes over time.** Because labels come from the tree, a new question, outcome or event is a data change
followed by retraining and re-running the evaluations in section 7. This needs a defined trigger and pipeline (open
question 4, section 10).

**Limits outside the models.** Scaling the models does not scale the whole service. Today the service keeps each
call's state, and what it remembers between visits, in the running process, so it runs as one instance
(`docs/FASTAPI.md`, "Before real users reach it"). Running several instances needs that state in shared storage; the
state document is already the format the SQL store backends persist, so this is a configuration and deployment task,
not a model task.

---

## 9. Phases

| Phase | Models | Why this order | Exit criteria |
|---|---|---|---|
| 0 | logging replay | no training data without it | a labelled set per reading, with inputs as seen live |
| 1 | M1, M2, M3, M4, M5 | run on every turn (largest latency gain); most data; label sets fixed by the tree | each at or above gpt-5.4-mini on its eval, costly errors not worse; system gates unchanged or better |
| 2 | M6, M7, M8 | errors go into the clinical log; need more human-checked labels | as above, plus faithfulness pass rate at or above today's |
| 3 | memory | the judgement the design rests on; the hardest task | beats gpt-5.4-mini on a labelled set checked by the domain team |

---

## 10. Open questions for the DS team

1. Base models: which encoder family and size, and which small generative model for M8, given the GPU available.
2. One multi-task encoder for M1-M6 (section 4.1), or separate models? One is cheaper to serve and shares data;
   separate ones are easier to retrain when the tree changes.
6. Other brands and roles: which trees exist or are planned, so the training data covers more than INLEXZO / OS from
   the start. With only one tree in training, "general across brands" is an assumption, not a measurement.
3. How many human-checked labels are needed per model to beat the teacher, and how to get them from the domain team
   without a large labelling effort (active learning on the disagreements between the model and gpt-5.4-mini is one
   option).
4. Retraining trigger: the tree will change (new questions, outcomes, events). Define how a tree change maps to
   retraining and re-evaluation.
5. Monitoring in production: which readings to log and sample for review, so drift on real reps is caught.
