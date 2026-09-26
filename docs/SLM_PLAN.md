# Replacing the hosted LLM calls with in-house models

A plan for the data science team. It describes where the call-debrief bot uses language models today, which of
those calls could be replaced by models we train and serve ourselves on GPU, what has to be in place before any
training, and how a replacement will be judged before it goes live.

Scope: the debrief core (`callbot/debrief/`, `DIALOGUE_CORE=debrief`), the INLEXZO / OS tree. Code paths are relative
to the repository root.

**Status (2026-09-26).** Revision 2. The first version was reviewed independently by a senior data scientist; all 18
findings were accepted. Section 12 lists them and what changed. The main change in direction: no model is trained
until a human-labelled, deduplicated test set, the logging replay and a critical-path latency measurement exist; and
the first build is a benchmark between two options (section 4), not eight separate datasets.

---

## 1. Why

1. **Domain accuracy.** Today every decision is made by a general-purpose hosted model (gpt-5.4-mini, gpt-5.4-nano)
   steered by a prompt. The errors the domain team finds are domain-specific: a rep's "sure" read as an answer, "not
   at the moment" read as a request to pause, "one or two patients in mind" read as an eligible patient. A model
   trained on this domain's language may make fewer of these errors. This is a hypothesis to test, not a given.
2. **Latency.** Each hosted call takes about 0.8-1.7 s. A small model on a local GPU answers in milliseconds (an
   encoder) to about 50-150 ms (a small generative model with short JSON output). How much of that reaches the rep
   depends on the turn's critical path (section 8), not on the per-call time.

---

## 2. How the bot works (what the models are for)

A rep calls in after visiting a doctor. The bot walks a fixed tree of questions written by the domain team
(`fixtures/jnj/debrief/inlexzo_os_tree.json`). The model never writes a question and never picks one from free text.

For each rep reply, the bot:

1. **Reads the reply** with several small, separate model calls (`callbot/debrief/comprehend.py`, method `read`).
   Each answers one narrow question: did the reply answer what was asked, did it mention an adverse event, which of
   the question's answers did it give.
2. **Updates a structured record** of the visit (`callbot/debrief/record.py`, `VisitRecord`).
3. **Decides the next question** from the tree and the record (`callbot/debrief/policy.py`). For each candidate
   question it checks the conversation so far: has the rep already answered it, or ruled it out? This is the "memory
   reading" (`Comprehender.hear`).
4. **Speaks** the domain team's wording, sometimes preceded by a short restatement of what the rep said. The
   restatement is the only generated text, and it is checked for faithfulness before it is spoken.

Most model calls are classification or extraction. Several are **second looks**: a separate check that exists because
the first reading made a measured kind of error (wrong skips fell from 9.6% to 1.1%, invented facts from 6.5 to 0 per
100 replies, once the second looks were added). Any replacement must keep those checks independent (section 4).

---

## 3. Where models are used today

Every reading goes through `Comprehender._call` in `callbot/debrief/comprehend.py` (a prompt, a JSON answer parsed
into a Pydantic schema from `callbot/debrief/record.py`). Latencies are medians from `python -m
callbot.apps.latency_profile` on gpt-5.4-mini / gpt-5.4-nano.

| # | Method | What it decides | Output | When it runs | p50 |
|---|---|---|---|---|---|
| 1 | `move` | what the reply does: answers, more_info, correction, question, off_topic, stop, resume, will_do; plus "also says more", "mentions a new patient" | 8-way + 2 flags | every turn | 0.8 s |
| 2 | `waits` | is the rep still asking the bot to wait when the reply ends (today it reads the reply without the question - a known defect) | yes / no | every turn | ~0.8 s |
| 3 | `asks_about` | if the rep asked a question: about the question, repeat, what has been recorded, other | 4-way | when move = question | ~0.8 s |
| 4 | `events` | adverse event, product quality issue, patient identifier, hold on, presence check, cut-off reply, AE education, vague process issue | multi-label + quote | every turn | 0.8 s |
| 5 | `_is_identifier`, `_is_presence_check`, `_is_new_occurrence` | second looks on an event | yes / no | when an event fires | ~0.8 s |
| 6 | `said`, `_says_fact` | facts stated literally (access issue raised, staff training wanted), and a second look | multi-label + quote | most turns | 0.9 s |
| 7 | `answers` | did the reply answer the question asked | ANSWERED / OTHER_SUBJECT | open questions | 0.9 s |
| 8 | `_route_raw` | which later questions the reply already speaks to, with the words | list of (question, quote) | when the reply says more | 1.0 s |
| 9 | `_makes_pointless` | second look before a later question is skipped | TOLD_US / NOT_TOLD | per routed item | ~0.9 s |
| 10 | `states_barrier` | does the text raise a barrier | yes / no | some sweeps | ~0.8 s |
| 11 | `outcome` | which of a question's closed answers the reply states, with the proving words | the question's own label, or none + quote | questions with outcomes | 0.9 s |
| 12 | `identity` | doctor, last name (incl. spelled), account, city/state, other physicians | fields | identity turns; also on heard words (`engine.py`) | ~0.9 s |
| 13 | `match_reply` | the reply to the roster match (5 verdicts) + what differs | 5-way + fields | once per call | ~0.9 s |
| 14 | `placement` | patients on the pathway (U/B/C/M/D), counts with proof, flags | cases + counts + flags | opener, new patients | 0.9 s |
| 15 | `_eligibility_established`, `_speaks_of_a_patient` | second looks on placements | yes / no | when placement finds B / U | ~0.8 s |
| 16 | `_check` (faithfulness) | does a restatement add, change or attribute anything | FAITHFUL / CHANGES_OR_ADDS | before every say-back, inside the memory path (`_speakable`), and the recap | 0.9 s |
| 17 | `reflect` | the short spoken restatement | ≤14-word clause | on a skip or re-ask | 1.7 s |
| 18 | `summarise` | one-sentence restatement of a long answer for the recap | ≤20-word sentence | between turns (off the latency path) | ~1 s |
| 19 | `hear` (memory) | what the rep already said, anywhere in the call, to one upcoming question | nothing / part / all + quote + parts + text | per candidate question | 1.1 s |
| 20 | premise reading (inside `hear`) | has the rep ruled out what the question presumes | STANDS / RULED_OUT + words | per candidate question with a premise | 0.9 s |
| 21 | `_nothing_left`, `_rules_out` | second looks before a question is taken or dropped | yes / no | when the memory proposes a skip | ~0.9 s |
| 22 | `compliance.detect_adverse_event` (`callbot/debrief/service.py`, the adverse-event backstop) | fail-open safety net: regex plus a hosted LLM second opinion on every turn | yes / no | every turn | - |

Row 22 is a safety backstop and **stays hosted and unchanged in every configuration** (section 7.4). The large model
(gpt-5.4) is used only offline (writing test scenarios, judging) and is out of scope.

---

## 4. The two options, decided by a benchmark

### Option A: one fine-tuned small LLM for all readings

One small instruction model (roughly 3-8B parameters), fine-tuned with LoRA on (prompt, JSON answer) pairs from the
logging replay (section 6.1), serving all readings behind the existing `Comprehender` interface, with prefix caching
and batching (e.g. vLLM). Short JSON answers typically take about 50-150 ms per call.

- Keeps the tree's text (questions, `asks_for`, label definitions) as prompt input, so a new outcome or event is a
  data change, not a new output layer. This is what the design relies on today.
- Covers every reading, including the memory and the restatements, with one dataset format.
- Keeps prompts editable while the tree is still changing (section 9, readiness).

### Option B: encoders for the simplest, hottest readings

BERT-family encoders (read text, output labels or mark spans; they do not generate text), used only where option A
is not fast or accurate enough. Candidates: `waits`, `move`, and span extraction for quotes (a span model returns
positions in the reply, so a quote is the rep's words by construction).

Rules if option B is used:

- **Tree-specific labels are inputs, not fixed outputs.** For events, facts, outcomes and phases, pair the reply with
  each label's definition and score every pair. Fixed output heads (8 moves, 8 events, 5 phases) would make every new
  label a new output unit and a retrain.
- **Second looks stay separate.** Each second look (rows 5, 9, 15, 21) is either kept as its own model / input, or
  replaced by a calibrated threshold on the first model, and then shown not to bring back the error it was added for.
  Merging a first reading and its second look into one head removes the independent check.
- **A shared model needs a task indicator.** The relevance-style readings (rows 7-10) apply different criteria; pooling
  their labels without saying which task an example is for trains on inconsistent targets.
- One encoder pass is shared only where the input is the same (the reply). Pair models (question or label definition +
  text) need one pass per pair; routing scores every open question - plan the batching.

### The benchmark

A two-week spike, after the prerequisites in section 9 exist: option A against the hosted gpt-5.4-mini, and option B
for `waits` / `move` / quote spans, all scored on the gold set (section 7.1). Decide from that. Do not build per-model
datasets for option B before the spike.

### What stays hosted in every option

- The adverse-event backstop (row 22).
- `summarise` (row 18): it runs between turns, so moving it gains no latency.
- The large model's offline jobs.

### The restatement (rows 17, 16)

Before training a restatement writer, test the fallback that already exists: an extractive say-back of the rep's own
words (a span, not generated text), with the domain team. If a trained writer is kept, the faithfulness checker must be
trained and evaluated on that writer's actual outputs, and its threshold set for high precision on FAITHFUL (its
fallback, the rep's own words, is safe).

---

## 5. Context each reading needs

Each model is trained and served with exactly the context the production reading gets. The logging replay (section
6.1) captures it; builders must not reconstruct it independently.

| Reading | Input at inference |
|---|---|
| reply act (`move`, `waits`, `asks_about`) | the bot's last line, the rep's reply, a short summary of what is on record, the question's topic |
| events and facts | the reply, the events already followed up in this call with their words |
| relevance (`answers`, routing, second look) | the question's wording, its `asks_for` and parts, the candidate text, and which task |
| outcome | the question's wording, its labels and their definitions, the reply |
| identity / roster match | the question and the reply; for the match, what was offered |
| placement | the reply and the patients already on record |
| faithfulness | the rep's words and the restatement |
| restatement | the rep's words; for the recap, the question's topic |
| memory | the whole conversation, the question, its `asks_for`, `premise` and parts |

Most history is carried by the structured record; the engine passes each reading the slice it needs. The memory needs
the whole conversation: a debrief script is about 400 words at the median, 590 at most; live calls with talkative reps
run longer, typically within 1,500-3,000 tokens.

### 5.1 Where the state lives, and how a trained model uses it

A model - hosted or in-house - holds no memory of the call. Each call it reads its input, answers, and forgets. The
**engine** keeps the state, in the visit record (`VisitRecord`, `callbot/debrief/record.py`):

- the whole conversation so far, word for word (`record.convo`);
- the rep's words filed under each question (`record.said`), e.g. barriers: "the ASC has no buy-and-bill process yet";
- what was volunteered, taken as answered or ruled out (`volunteered`, `taken`, `not_applicable`);
- the patients and where each stands, the adverse events already followed up, the corrections.

The engine passes the relevant part of that state into every call, as the prompts do today. A fine-tuned small LLM
(option A) works the same way.

**Example: a barrier already discussed.** The rep mentioned the buy-and-bill problem in the opener, and the tree's next
question is "Any barriers or delays to starting INLEXZO?".

1. Before asking, the engine runs the memory reading (`Comprehender.hear`): the model gets the whole conversation, the
   barriers question and what it asks for.
2. The model answers: already given - all, with the rep's words "the ASC has no buy-and-bill process yet".
3. The engine's code (`policy.decide`) takes the question as answered, files those words under it, and says them back
   ("You mentioned the ASC has no buy-and-bill process yet.") so a wrong reading is heard and corrected.
4. The catch-all ("Any other challenges or concerns?") is still asked later, with that barrier said back rather than
   asked again.

The trained model replaces only step 2. Steps 1, 3 and 4 are the engine and the tree, and do not change.

What this requires of a trained model:

- **Train on the same inputs it gets live**: whole conversations with the question, not single replies. The logging
  replay (6.1) records the full prompt of every call, conversation included, so training matches production.
- **Enough context length**: a call is typically 1,500-3,000 tokens; small LLMs read 8,000-32,000 or more.
- **Measure it separately**: this is the hardest reading and the one the design rests on (in the last domain review,
  gpt-5.4-mini and MiniMax disagreed on it). It is scored on the gold set's memory items, and while the model is
  uncertain the cascade (7.3) sends it to the hosted model. This is also why option A is preferred: option B's encoders
  leave the memory on the hosted model.

---

## 6. Data

### 6.1 Phase 0: the logging replay (built once, in `callbot/`)

The reading cache (`.debrief_cache/readings.<model>.jsonl`, about 140,000 entries) stores only a hash of the prompt
and the answer, so it cannot be used for training. Phase 0 is:

1. a logging hook in `Comprehender._call_model` that writes (method, full prompt, structured inputs, output, model,
   tree version) to a file, with redaction applied before storage (section 10);
2. a replay driver that runs the **real engine** (`DebriefEngine`) over the domain scripts, the off-script suites and
   generated calls, so every input is produced by production code.

Every dataset is generated from this log. This removes train/serve skew (eight builders reconstructing inputs eight
ways). The prototype builders written on 2026-09-26 (`training/build_m*.py`, stopped after this review) are kept only
as references for label rules and perturbations.

### 6.2 What exists, and what it is worth

| Source | Size | What it is worth |
|---|---|---|
| Domain team's scripted calls (`../feedbacks/generated_os_training_transcripts_14k.xlsx`) | 1,407 calls, 19,945 rep turns - but only **2,384 distinct rep replies** after lower-casing, removing punctuation and replacing digits; single lines repeat up to 3,148 times; 92.7% of dev-split replies appear verbatim in the held-out split | a small, clean, on-script set; LLM-generated; **all INLEXZO / OS** |
| Adverse events in the scripts | **0** rep turns | none; every adverse-event example so far would be generated |
| Patient identifiers in the scripts | 51 turns, all the literal string `[REDACTED]` | not realistic; `events()` already handles that string |
| Test banks (`.debrief_cache/*_bank.json`), written by the large model | answers 469; outcome 278 / 267; identity 108 / 108; filing; facts; off-script | used by the gates - see 6.4 before using any for training |
| Domain team review calls (`../feedbacks/`) | 11 calls, **101 rep turns**, 1 adverse event | the only human-grounded material; too small to decide a swap on its own |
| Domain labelling sheets (`docs/nbq/labelling/`) | exported, not yet returned | human labels once returned |

### 6.3 Rules for building datasets

- **Deduplicate before splitting.** Normalise replies (lower case, no punctuation, digits replaced), cluster near
  duplicates (e.g. MinHash), and keep every copy of a cluster in one split. Report test results on replies never seen
  in training.
- **Label provenance, with distinct names.** `domain_reviewer` (a person on the domain team), `engineer_seed` (written
  by an engineer or an agent), `rule_structural` (derived from script structure or a guaranteed perturbation),
  `teacher` (gpt-5.4-mini), `third_opinion` (another model). **Only `domain_reviewer` labels count as gold.**
- **Generator and teacher from different families.** Generate part of the off-script training data, and all
  generated test data, with a model from another family (another vendor or an open model) and from human-written
  seeds. Report results separately on generated and non-generated items.
- **ASR noise.** Production input will be speech recognition output: no punctuation, "in lexo" for INLEXZO, numbers as
  words, disfluencies, cut-off endings. Add a noise channel (text to speech to the chosen ASR, plus rule-based
  perturbations) and test on ASR-transcribed items. Expect retraining once real ASR output exists.
- **Spend on diversity, not volume.** Teacher calls go to off-script, rare, hard and ASR-style items, not to repeats of
  on-script answers.

### 6.4 Data that is never used for training (held by the lead)

The final swap decision uses only these plus the gold set (7.1). Builders never see them.

- the sealed halves of every bank and the sealed live scenarios;
- the `deviation_eval` hand cases;
- the `docs/nbq/scripts/domain*.txt` scripts (replays of the review calls);
- one live-gate dev file;
- the domain team's review calls.

The corpus dev split is what the current prompts were tuned on; results there favour the teacher and are reported as
such, not used to decide.

---

## 7. How a replacement is judged

### 7.1 The gold set

A test set labelled by people on the domain team, independent of both the teacher and the candidate model:
deduplicated, including off-script behaviour, ASR-noised items and multi-brand items once a second tree exists. Both
the hosted model and the candidate are scored against it, item by item.

Size it per costly class. With zero errors observed in n items, the 95% upper bound on the error rate is about 3/n; to
show a miss rate under 1% on adverse events needs about 300 real positives.

Until the gold set exists, the only honest claim is "agrees with the teacher X% of the time". A teacher-labelled test
set cannot show a candidate beating the teacher.

### 7.2 Metrics and the decision rule

- **Paired comparison** on the same items (McNemar test; bootstrap confidence intervals resampling by call).
- **Pre-registered non-inferiority margins per costly class**: a wrong skip, an invented outcome, a missed adverse
  event or identifier, a false "hold on", the visit logged against the wrong doctor, a patient placed as eligible
  without the rep saying so, an unfaithful restatement accepted.
- **A minimum number of positives per class** before a gate may pass.
- **Calibration**: temperature scaling on validation data; report the calibration error.

### 7.3 Cascade, shadow mode, monitoring

1. **Thresholds from a cost matrix** per class (one extra question costs far less than a wrong skip).
2. **Cascade**: accept confident answers; send uncertain ones to the hosted model. Report error against coverage at the
   chosen thresholds.
3. **Shadow mode**: run the candidate alongside the hosted readings on real calls, log disagreements, and have the
   domain team adjudicate a sample.
4. **Switch** only after shadow mode, and keep a sampled hosted comparison (e.g. 5% of calls) as a drift monitor.

### 7.4 Safety

- The adverse-event backstop (row 22) stays hosted and unchanged, after every turn, in every configuration.
- No trained model becomes the deciding detector for adverse events or patient identifiers until there is a set of
  real reports written by pharmacovigilance / safety staff with enough positives (7.1). Until then a trained events
  model can only run in a cascade, with its threshold set for recall.

### 7.5 System-level gates (after any swap)

- `python -m callbot.apps.replay_eval --system policy --split dev` (current: 91.1% strict, 96.6% counting approved skips)
- `python -m callbot.apps.deviation_eval --repeats 3` (current: 145/150)
- `python -m callbot.apps.live_judge_eval --set sealed --n 12`, **at least four runs** (current, two runs: 4.9-5.4% of
  lines state something the rep never said, 8.5-9.0% ask for something already given). The judge is from the same
  family as the teacher; do not read it as independent.
- `python -m callbot.apps.nbq run docs/nbq/scripts/domain6_*.txt`
- `python -m callbot.apps.latency_profile` and `python -m callbot.apps.load_check`

---

## 8. Latency: the critical path

Per-call time does not decide the turn time; the chain of dependent calls does. Measured today:

- **The memory is a chain**: the heard reading (~1.1 s), then `_nothing_left` (~0.9 s) when it proposes a skip, then
  the faithfulness check inside `_speakable` (~0.9 s) - about 2-3 s in sequence, not 1 s. The engine may also call
  `identity` on the heard words.
- **`reflect` then its faithfulness check** (1.7 s + 1.0 s) is the longest chain inside `read`.
- Today the memory is partly hidden because it is started early (`hear_ahead`) while `read` is slow. If `read` drops
  to about 50 ms, that overlap disappears and the memory is fully exposed.
- The voice loop (ASR, end-of-speech detection, TTS) is not built. End-of-speech detection alone typically costs
  300-700 ms.

**Before training anything**: measure the critical path per turn type (opener, after a pause, a skip or say-back, a
plain answer) with `latency_profile`, replacing hosted calls with fake ~20 ms calls (the `load_check` approach).
Expect a small gain from moving only the simple readings on turns that touch the memory. Latency is not, by itself, a
reason to move the simple readings before the memory.

### 8.1 Serving

- **Interface**: each replacement is served behind the method it replaces in `Comprehender`, with the same return
  type; the engine, policy and tree do not change. A setting per reading chooses hosted, in-house, or cascade.
- **Hardware**: one GPU for option A (a 3-8B model with LoRA adapters) or for the encoders; size it with `load_check`.
- **Offline tests**: `pytest` (625 tests) runs with a mock model and no GPU; each in-house model needs a fixture test.

### 8.2 Scalability

- **More calls at the same time.** The models hold no call state (each request carries its input; the call state is
  in the engine), so model servers replicate behind a load balancer and batch on one GPU. Capacity is measured with
  `load_check` (current, hosted: no call hangs up to 32 at once; turns slow from about 1.5 s at 4 calls to 3-5 s at 32).
- **More brands and roles.** The number of models does not have to grow, provided the tree's labels and definitions
  are inputs (option A, or the paired design in option B). But all training data today is INLEXZO / OS, so
  **generalisation to a new tree is unproven; per (brand, role) retraining should be expected** until it is measured:
  hold out whole questions and outcomes from training and score on them, and build a second tree (e.g. the Tremfya /
  IS product in `data/jnj.py`) with scripts before claiming it.
- **More jobs.** Option A: a new reading is a new prompt plus data. Option B: a new pair task or a new model.
- **Limits outside the models.** The service keeps call state and between-visit memory in one process, so it runs as
  one instance (`docs/FASTAPI.md`). Several instances need that state in shared storage (the state document is the
  format the SQL store backends persist): a deployment task, not a model task.

---

## 9. Phases

| Phase | Work | Exit criteria |
|---|---|---|
| 0a | Logging replay in `callbot/` (6.1), with redaction | every reading logged with its full input, produced by the real engine |
| 0b | Gold set (7.1): domain team labels, deduplicated, off-script and ASR-noised items | per-class sizes agreed and reached |
| 0c | Critical-path latency measurement (section 8) | per-turn-type critical path known, with fake fast models |
| 0d | Governance answers (section 10) | data use, redaction, retention, validation route agreed |
| 1 | Two-week spike: option A vs option B vs hosted, on the gold set | a decision, with paired results per costly class |
| 2 | Build the chosen option for the readings that pass; cascade + shadow mode | non-inferior per class; system gates unchanged or better; shadow disagreements adjudicated |
| 3 | The memory reading (if option B was chosen for the rest) | beats gpt-5.4-mini on the gold set's memory items |

**Readiness criterion.** The tree still changes (draft wordings awaiting approval; new moves and `asks_for` texts in the
last review). Moving a reading into a trained model turns each prompt fix into data, retraining and re-running the
gates. Move a reading only after its labels have been stable for an agreed period (e.g. no new moves, events or
outcomes for four weeks), or use option A, which keeps prompts editable.

---

## 10. Governance, cost and people

- **Data**: the logging replay and any production logs hold rep speech with adverse events and possibly patient
  information. Required: redaction before storage (`_names_a_patient` in `service.py` is a narrow pattern that runs only
  at write time); a check that every adverse event in any log was reported to the safety queue; retention and access
  rules; ownership of the J&J transcripts; whether training on production calls is permitted.
- **Validation**: a model that influences adverse-event routing in a pharma system may fall under computerised-system
  validation. Ask QA / regulatory before phase 2.
- **Versioning**: tie each model version to the tree version (hash) and the data build, and write the reading model's
  version into each logged Interaction for audit.
- **Cost**: a GPU (always-on or autoscaled), engineering and labelling time, against current hosted spend. Estimate
  hosted volume from logged calls per month.
- **People**: who labels, how much of their time, turnaround. The labelling sheets exported to the domain team have
  not come back yet.

---

## 11. Open questions for the DS team

1. Option A: which base model and size fits the GPU, and what per-call latency does it reach with batching?
2. Option B: which encoder family, and does a paired (label definition + text) design hold up for events and outcomes?
3. Gold set: the per-class sizes, and how to get them from the domain team with the least effort (e.g. active learning
   on disagreements between the candidate and gpt-5.4-mini).
4. Retraining trigger: how a tree change maps to retraining and re-evaluation.
5. Monitoring in production: the sampled hosted comparison, which readings to log, how drift is reviewed.
6. Other brands and roles: which trees exist or are planned, so training and testing cover more than INLEXZO / OS.
7. ASR: which recognizer will be used, so the noise channel matches it.

---

## 12. Independent review (2026-09-26): findings and what changed

All accepted. The two strongest factual claims were re-measured before accepting: 2,384 distinct rep replies in
19,945 turns, 92.7% of dev-split replies verbatim in the held-out split, 0 adverse events, 1,407 of 1,407 calls
INLEXZO / OS.

| # | Severity | Finding | Change |
|---|---|---|---|
| 1 | critical | The corpus is ~88% duplicates; split-by-call measures memorisation | dedupe and cluster before splitting; report on unseen replies (6.3) |
| 2 | critical | A teacher-labelled test set cannot show a candidate beating the teacher; 101 human-grounded turns | gold set labelled by people; paired tests (7.1, 7.2) |
| 3 | critical | The planned training data overlaps the gates used to approve a swap | frozen list of never-trained data held by the lead (6.4) |
| 4 | critical | No real adverse-event or identifier data | backstop stays hosted; no trained deciding detector until real positives exist (7.4) |
| 5 | major | Latency claims ignored the critical path (memory chain, overlap, voice loop) | measure per turn type before training (8) |
| 6 | major | A single fine-tuned small LLM may be the better first bet | option A vs B benchmark (4) |
| 7 | major | No calibration, thresholds or hosted fallback | calibration, cost-based thresholds, cascade, shadow mode, drift sampling (7.3) |
| 8 | major | Merging second looks into one head removes independent checks | second looks stay separate or are proven by threshold; task indicator (4) |
| 9 | major | "General across brands" is not true with fixed heads and one tree | labels as inputs; leave-questions-out; second tree; per-brand retraining expected (4, 8.2) |
| 10 | major | Training text is typed and LLM-written; production will be ASR | ASR noise channel and ASR test set (6.3) |
| 11 | major | Generator, teacher and judge are one model family | other-family generation for test; separate reporting (6.3, 7.5) |
| 12 | major | Agent-written labels looked like human labels | distinct provenance names; only domain reviewers are gold (6.3) |
| 13 | major | Builders skipped Phase 0; eight input reconstructions | one logging replay through the real engine (6.1) |
| 14 | major | Restatement writer and checker errors are correlated; `summarise` gains nothing | `summarise` stays hosted; test extractive say-back first; train the checker on the writer's outputs (4) |
| 15 | major | Trained heads slow the fix loop while the tree changes | readiness criterion; option A keeps prompts editable (9) |
| 16 | major | Governance, validation, versioning, cost, people missing | section 10 |
| 17 | minor | No non-inferiority margins or power | pre-registered margins, minimum positives, ≥4 live-gate runs (7.2, 7.5) |
| 18 | minor | Document errors (numbering, shared-pass claim, budget focus) | fixed |
