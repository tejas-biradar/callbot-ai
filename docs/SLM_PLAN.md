# Replacing the hosted LLM calls with in-house models

A plan for the data science team. It describes where the call-debrief bot uses language models today, which of
those calls could be replaced by models we train and serve ourselves on GPU, what has to be in place before any
training, and how a replacement will be judged before it goes live.

Scope: the debrief core (`callbot/debrief/`, `DIALOGUE_CORE=debrief`), the INLEXZO / OS tree. Code paths are relative
to the repository root.

**Status (2026-09-26).** Revision 3.
- Revision 2 followed an independent senior data scientist review (18 findings, all accepted; section 12). No model is
  trained until a human-labelled, deduplicated test set, the logging replay and a critical-path latency measurement
  exist.
- Revision 3 records the decision on the approach: a **hybrid** (section 4) - classifiers for the classification
  readings, one small LLM for the memory reading and the restatement, the hosted model as fallback - chosen per
  reading by a benchmark. It also adds a domain (pharma sales, medical affairs, pharmacovigilance) review of the plan
  and of sample labels (12 findings, all accepted; section 13).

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

## 4. The approach: classifiers for classification, one small LLM for judgement and writing

Most readings are classification: pick one label from a fixed set. Those go to **classifiers** - fast (milliseconds),
cheap, always a valid label, calibrated scores for the cascade (7.3). The **small LLM** is kept for what needs it: the
memory reading (a judgement over the whole conversation), placement (a judgement across several patients with nested
output) and the restatement (writing text). Keeping classification out of the small LLM is deliberate:

- **Focus.** A small model fine-tuned on many classification tasks can lose quality on the judgement and writing jobs
  (limited capacity). The small LLM is trained and judged only on what it is needed for.
- **Accuracy, one task at a time.** Each classifier has its own accuracy target, its own gold-set test and its own
  improvement loop; improving one never trades off another, and each can be retrained and signed off alone.
- **Speed where it matters.** The classification readings run on almost every turn (events and move in 92% of turns,
  measured); a classifier answers in about 10 ms against about 100 ms for a small LLM.
- Each task needs its own labelled data and test whichever model does it; separate classifiers do not add data work.

### 4.1 The models: five classifiers and one small LLM

| # | Model | Type | Replaces (rows in section 3) | Output | Input |
|---|---|---|---|---|---|
| 1 | **Reply act** | encoder classifier | `move`, `waits`, `asks_about` (1-3) | what the reply does (8 moves incl. will_do), still waiting yes/no, kind of question (4) | bot's last line, reply, record summary, question topic |
| 2 | **Question matcher** | encoder cross-encoder: the reply paired with a question's `asks_for`, an outcome's definition or a fact's definition, with a task indicator, plus the span of the rep's words | `answers`, routing, `states_barrier`, `outcome`, `said` (6-8, 10, 11) | answered / partly / other subject; which later question the reply covers; which outcome or fact it states; the proving words | the definition text from the tree, the reply, the task |
| 3 | **Identity** | encoder span tagger + classifier | `identity`, `match_reply` (12, 13) | doctor, last name (incl. spelled), account, location, other physicians; roster verdict (5) | question and reply; what the roster offered |
| 4 | **Checker** | encoder pair classifier with a task indicator | the second looks (5, 9, 15, 21) and `_check` faithfulness (16) | yes / no per check; faithful / changes (omitting safety content, a barrier or a hedge counts as a change) | the reading or restatement being checked and the text it is based on |
| 5 | **Safety events** | encoder classifier + span, recall-tuned | `events` (4) | adverse event, product issue, patient identifier, hold on, presence check, cut-off reply, AE education, vague process issue, with the rep's words | reply, earlier rep turns, events already followed up |
| 6 | **Small LLM** | generative, 3-8B, LoRA fine-tuned | the memory reading and premise (19, 20); `placement` (14); `reflect` restatement (17) | nothing / part / all + missing parts + the rep's words; patients, phases and counts with their words; the short restatement | the whole conversation and the question with its `asks_for`, premise and parts; the reply with the patients on record and the previous visit's counts; the rep's words to restate |
| - | *Hosted, unchanged* | gpt-5.4-mini / gpt-5.4 | the adverse-event backstop (22), `summarise` (18), offline test generation and judging | - | - |

Why each is its own model:

- **Question matcher (2)** takes three task families because all three read a reply against a definition taken from the
  tree. New questions, outcomes and facts are new definition text, not retraining, so sharing one model does not couple
  their release.
- **Checker (4)** must be a different model from the ones it checks; otherwise its mistakes are theirs and the check
  checks nothing.
- **Safety events (5)** needs its own recall-tuned threshold, its own validation and PV sign-off, and may only add to
  the hosted backstop (combined by OR, never suppressing it).
- **Placement stays on the small LLM**: it runs in 8% of turns, its output is nested (several patients, phases, counts),
  and the teacher is wrong on 29% of patient lists - a judgement, not a label pick.

All six serve every brand and role, with the tree supplying questions and label definitions as input; expect
retraining per brand until a second tree shows otherwise (8.2). Rules for the classifiers:

- **Tree-specific labels are inputs, not fixed outputs** wherever the tree defines them (question matcher; safety events
  scores each event definition). Fixed output heads would make every new label a retrain.
- **One task indicator per task** in a shared classifier, so different criteria are never pooled into one target.
- Pair models need one pass per pair (routing scores every open question): plan the batching.

The benchmark compares each model with the hosted gpt-5.4-mini on the gold set (7.1), per task. A task moves only if
its model is non-inferior on the task's costly classes; otherwise it stays hosted.

Rules for the classifiers:

- **Tree-specific labels are inputs, not fixed outputs.** For events, facts, outcomes and phases, pair the reply with
  each label's definition from the tree and score every pair. Fixed output heads would make every new label a new
  output unit and a retrain (a move, `will_do`, was added a week before this plan).
- **Second looks stay separate.** Each second look (rows 5, 9, 15, 21) is kept as its own model / input, or replaced by
  a calibrated threshold on the first model and then shown not to bring back the error it was added for.
- **A shared model needs a task indicator.** The relevance-style readings (rows 7-10) apply different criteria.
- One encoder pass is shared only where the input is the same (the reply). Pair models need one pass per pair; routing
  scores every open question - plan the batching.
- **Events may only add.** A trained events model is combined with the hosted backstop by logical OR: it can raise a
  safety event the backstop missed, never suppress one (7.4).

### What stays hosted

- The adverse-event backstop (row 22).
- `summarise` (row 18): it runs between turns, so moving it gains no latency.
- The large model's offline jobs.

### The restatement (rows 17, 16)

Before training a restatement writer, test the fallback that already exists: an extractive say-back of the rep's own
words (a span, not generated text), with the domain team. If a trained writer is kept, the faithfulness checker must be
trained and evaluated on that writer's actual outputs, and its threshold set for high precision on FAITHFUL (its
fallback, the rep's own words, is safe).

**Faithfulness must count omission and lost uncertainty as unfaithful** when what is dropped is safety content, a
barrier or a hedge. In the prototype data the current check accepted a restatement that dropped "put on hold ...
because of tolerability concerns and an AE-type concern", and one that turned "tentatively looking at the 18th ...
pending final financial clearance" into "confirmed ... on the 18th"; it rejected harmless paraphrases ("the doctor" for
"Doctor Miranda"). **Recap lines about adverse events and product complaints are never model-summarised**: they use the
rep's own words or a fixed template.

---

## 5. Context each reading needs

Each model is trained and served with exactly the context the production reading gets. The logging replay (section
6.1) captures it; builders must not reconstruct it independently.

| Reading | Input at inference |
|---|---|
| reply act (`move`, `waits`, `asks_about`) | the bot's last line, the rep's reply, a short summary of what is on record, the question's topic |
| events and facts | the reply, the rep's earlier turns (an adverse event can arrive split across turns: "he had some trouble" ... "yeah, retention, catheter two days"), the events already followed up with their words |
| relevance (`answers`, routing, second look) | the question's wording, its `asks_for` and parts, the candidate text, and which task |
| outcome | the question's wording, its labels and their definitions, the reply |
| identity / roster match | the question and the reply; for the match, what was offered |
| placement | the reply, the patients already on record, and the previous visit's counts (to read "what changed since the earlier count?") |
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
(the hybrid's model for the memory reading) works the same way.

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
  uncertain the cascade (7.3) sends it to the hosted model. This is why the memory reading goes to the small LLM (model 6)
  rather than to a classifier.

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
| Adverse events and product complaints in the scripts | adverse events mentioned in **521 calls but only 131 distinct replies**, from a handful of templates ("put on hold for a N week break because of tolerability concerns and an AE-type concern" - 57 variants; "the earlier patient AE is separate and I will report it" - 6); one damaged-shipment product complaint template in 73 calls | many positives, almost no diversity: a model would learn the template phrase ("AE-type concern") as the signal. Usable for training only deduplicated; **never** for testing adverse-event recall |
| Patient identifiers in the scripts | 51 turns, all the literal string `[REDACTED]` | not realistic; `events()` already handles that string |
| Test banks (`.debrief_cache/*_bank.json`), written by the large model | answers 469; outcome 278 / 267; identity 108 / 108; filing; facts; off-script | used by the gates - see 6.4 before using any for training |
| Domain team review calls (`../feedbacks/`) | 11 calls, **101 rep turns**, 1 adverse event | the only human-grounded material; too small to decide a swap on its own |
| Prototype labels (`training_data/`, from the stopped builders; not committed) | outcome 72, identity 42, placement 114, restatement 11 | sampled in full by the domain review (section 13): easy readings ~100% right; placement 11% wrong + 11% needing a ruling (patient lists 29% wrong); restatements 4 of 11 wrong. **Teacher labels for placement and restatement are not usable unreviewed** |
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
- **Human verification where the teacher is weak.** Placement and restatement labels: every item from the templated
  openers, and 20-30% of the rest. Yes/no control readings: spot-check about 5%.
- **Real rep vocabulary.** The scripts are LLM-written and templated. Real OS reps say "TAR-200", "the gem system",
  "the device", "in-lex-oh"; use BV / BI / PA, SP vs buy-and-bill, J-code, P&T, ASC / HOPD, cysto, TURBT, CIS, HG Ta,
  "BCG-U", "refractory / relapsing / exposed"; often met a nurse navigator, office manager or billing contact rather
  than the doctor; relay hearsay ("the nurse said"); minimise adverse events; cover several doctors of a group in one
  call; mention trial patients (whose adverse events are still reportable); mix BCG maintenance with INLEXZO's own
  schedule. This vocabulary goes into the ASR noise channel and these behaviours into the gold set.
- **Generated safety data must be realistic**: no patient names attached to every adverse event (it teaches "a name
  means an adverse event"), no MRNs or dates of birth from a rep who has no chart access, no clinical monologues.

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
show a miss rate under 1% on adverse events needs about 300 real positives. To measure a class with a ~5% error rate to
within ±2.5% needs about 300 human-labelled items per costly class.

**Before anyone labels: a written labelling guide** with the domain team's rulings on the cases the tree's definitions
do not decide, for example: "undecided until coverage is clearer" (delaying or undecided?); interest with no decision;
"might get a new eligible patient next week" (none or not ready?); a patient awaiting final pathology but already
scheduled; a patient on pembrolizumab; BCG-intolerant or under-dosed during the BCG shortage; a hold versus a
discontinuation; whether "identified" counts cumulatively; whether a generic "the patient" is a patient. Double-label
about 20% of items and set a target agreement (kappa); disagreement between labellers caps what the gold set can show.

**Where real safety positives come from** (not from rep calls - 11 review calls held 1 adverse event): the
pharmacovigilance team's field-originated adverse-event intake narratives, de-identified (the only realistic source of
rep-worded positives); cases written by PV staff; later, adjudicated positives from shadow mode. Safety items are
labelled by PV staff against a written reportability definition (minimum case elements, special situations, product
complaints, "any company product").

Proposed composition (distinct, deduplicated replies in call context; about 20% of each category also ASR-noised):

| # | Category | First pass | Full |
|---|---|---|---|
| A | Reply acts: ready-but-wait, hold, resume, "sure" as will-answer vs answer, stop vs "not at the moment", questions back to the bot, presence checks, cut-off replies | 150 | 250 |
| B | Identity: full / partial / lower-case / spelled names, account only, non-physician contact, covering doctor, group practice, all 5 roster verdicts (≥30 each besides CONFIRMS) | 120 | 200 |
| C | Placement and counts: corrections, cumulative "identified", several patients, hypothetical talk, prospects, still on BCG, BCG-intolerant, awaiting pathology, on pembrolizumab, papillary-only, muscle-invasive / upper-tract, cystectomy declined or referred, trial patient, maintenance, hold vs discontinuation vs resumed | 250 | 400 |
| D | Decisions and outcomes: interest-only, conditional, tentative, cancelled, "once approval comes", pipeline moving | 150 | 250 |
| E | Access and logistics facts and their negations: PA, BV, buy-and-bill vs SP, J-code, P&T, copay, site of care, in-service, day-of support, shipment | 120 | 200 |
| F | Adverse events (PV-labelled): explicit, everyday wording, hold or removal for an AE, retention / expulsion, ER / hospital, minimised, split across turns, "the office already reported it", other product (BCG, systemic chemo, pembrolizumab, competitor, the ambiguous "gemcitabine" - INLEXZO's own active ingredient), lack of efficacy, device or administration error; hard negatives | 100 + 150 neg | 300 + 300 neg |
| G | Product quality / device: damaged box, temperature excursion, broken seal, will not deploy; negatives: backorder, courier delay | 40 + 40 | 60 + 60 |
| H | Patient identifiers: full name, first name, Mr./Mrs., initials, DOB, MRN, quasi-identifiers; negatives: doctor and staff names, ordinals | 80 + 80 | 150 + 150 |
| I | Compliance: off-label populations, medical-information requests, competitor mentions, rep asks the bot for advice, hospitality remarks | 80 | 150 |
| J | Memory positions in whole calls: answered earlier, partial two-part answers, premise ruled out, look-alike answers, corrections vs new information | 200 | 300 |
| K | Restatements and recaps: hedges, safety omissions, who did what, numbers, negation | 100 | 200 |
| | **Total** | **~1,900** | **~3,000** |

Rough effort for the first pass: 60-80 domain-team hours plus 15-25 PV hours. Direct effort at the hard categories
(C, F, J, K) and at disagreements between the candidate and the teacher; random sampling wastes it.

Until the gold set exists, the only honest claim is "agrees with the teacher X% of the time". A teacher-labelled test
set cannot show a candidate beating the teacher.

### 7.2 Metrics and the decision rule

- **Paired comparison** on the same items (McNemar test; bootstrap confidence intervals resampling by call).
- **Pre-registered non-inferiority margins per costly class.** Proposed order of cost (to be ranked by the domain
  team and PV in the cost matrix):
  1. an adverse event, product complaint or special situation (lack of efficacy, off-label use, medication or
     administration error, device malfunction, expulsion / retention, overdose, pregnancy exposure) missed, dropped
     from generated text, or misattributed (wrong product, wrong patient, a hold read as a discontinuation);
  2. the "reported" status recorded wrongly ("the office already reported it" is not the rep reporting through the
     company process - the rep's own duty still applies);
  3. a patient identifier kept;
  4. an off-label record (a patient outside the label logged as an opportunity; a restatement that upgrades what the
     doctor said into a use claim), or a medical-information request not routed;
  5. the visit logged against the wrong doctor;
  6. an invented outcome or stage, or patients counted twice;
  7. a wrong skip;
  8. an extra question.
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
- **Combination rule:** a trained events model may only add positives (logical OR with the backstop), never suppress one.
- **Measure the backstop itself** on the PV set before relying on it under any cascade: subtle wording ("ended up in
  urgent care", "trouble emptying his bladder", "nothing major, just some burning") and special situations are
  unmeasured today.
- **In shadow mode every adverse-event, product-complaint and identifier disagreement goes to PV**, not a sample.
- **Special situations and compliance categories** (off-label populations, medical-information requests, competitor
  mentions, requests for advice) are not tree events today. The domain, compliance and medical-affairs teams decide
  how the tree handles each before they are labelled.

### 7.5 System-level gates (after any swap)

- `python -m callbot.apps.replay_eval --system policy --split dev` (current: 91.1% strict, 96.6% counting approved skips)
- `python -m callbot.apps.deviation_eval --repeats 3` (current: 145/150)
- `python -m callbot.apps.live_judge_eval --set sealed --n 12`, **at least four runs** (current, two runs: 4.9-5.4% of
  lines state something the rep never said, 8.5-9.0% ask for something already given). The judge is from the same
  family as the teacher; do not read it as independent.
- `python -m callbot.apps.nbq run docs/nbq/scripts/domain6_*.txt`
- **A safety gate on the PV set**: recall on adverse events, product complaints and special situations; identifier
  recall; and "the recap keeps every safety item".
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
- **Hardware**: GPU capacity for the encoders and the small LLM (a 3-8B model with LoRA adapters); size it with
  `load_check`.
- **Offline tests**: `pytest` (625 tests) runs with a mock model and no GPU; each in-house model needs a fixture test.

### 8.2 Scalability

- **More calls at the same time.** The models hold no call state (each request carries its input; the call state is
  in the engine), so model servers replicate behind a load balancer and batch on one GPU. Capacity is measured with
  `load_check` (current, hosted: no call hangs up to 32 at once; turns slow from about 1.5 s at 4 calls to 3-5 s at 32).
- **More brands and roles.** The number of models does not have to grow, provided the tree's labels and definitions
  are inputs (the small LLM's prompt, or the classifiers' paired label-definition design). But all training data today is INLEXZO / OS, so
  **generalisation to a new tree is unproven; per (brand, role) retraining should be expected** until it is measured:
  hold out whole questions and outcomes from training and score on them, and build a second tree (e.g. the Tremfya /
  IS product in `data/jnj.py`) with scripts before claiming it.
- **More jobs.** A new classification reading is a new pair task for the classifiers (or a new model); a new judgement
  or writing job is a new prompt plus data for the small LLM.
- **Limits outside the models.** The service keeps call state and between-visit memory in one process, so it runs as
  one instance (`docs/FASTAPI.md`). Several instances need that state in shared storage (the state document is the
  format the SQL store backends persist): a deployment task, not a model task.

---

## 9. Phases

| Phase | Work | Exit criteria |
|---|---|---|
| 0a | Logging replay in `callbot/` (6.1), with redaction | every reading logged with its full input, produced by the real engine |
| 0b | Gold set (7.1): the labelling guide with the domain team's rulings; PV's reportability definition, field AE narratives and a named PV labeller; compliance rulings; real rep debriefs in reps' vocabulary (ideally spoken); then labels, categories C, F, J, K first | guide agreed; agreement target met on the double-labelled 20%; per-class sizes reached |
| 0c | Critical-path latency measurement (section 8) | per-turn-type critical path known, with fake fast models |
| 0d | Governance answers (section 10) | data use, redaction, retention, validation route agreed |
| 1 | Two-week spike: per reading, classifier vs small LLM vs hosted, on the gold set | a decision per reading, with paired results per costly class |
| 2 | Build the chosen option for the readings that pass; cascade + shadow mode | non-inferior per class; system gates unchanged or better; shadow disagreements adjudicated |
| 3 | The memory reading on the small LLM, out of the cascade | beats gpt-5.4-mini on the gold set's memory items |

**Readiness criterion.** The tree still changes (draft wordings awaiting approval; new moves and `asks_for` texts in the
last review). Moving a reading into a trained model turns each prompt fix into data, retraining and re-running the
gates. Move a reading only after its labels have been stable for an agreed period (e.g. no new moves, events or
outcomes for four weeks). Readings that change often can stay on the small LLM or hosted, where the prompt stays
editable.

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

1. The small LLM: which base model and size fits the GPU, and what per-call latency does it reach with batching?
2. The classifiers: which encoder family, and does a paired (label definition + text) design hold up for events and
   outcomes?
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
| 6 | major | A single fine-tuned small LLM may be the better first bet | benchmark per reading; revision 3 chose the hybrid (4) |
| 7 | major | No calibration, thresholds or hosted fallback | calibration, cost-based thresholds, cascade, shadow mode, drift sampling (7.3) |
| 8 | major | Merging second looks into one head removes independent checks | second looks stay separate or are proven by threshold; task indicator (4) |
| 9 | major | "General across brands" is not true with fixed heads and one tree | labels as inputs; leave-questions-out; second tree; per-brand retraining expected (4, 8.2) |
| 10 | major | Training text is typed and LLM-written; production will be ASR | ASR noise channel and ASR test set (6.3) |
| 11 | major | Generator, teacher and judge are one model family | other-family generation for test; separate reporting (6.3, 7.5) |
| 12 | major | Agent-written labels looked like human labels | distinct provenance names; only domain reviewers are gold (6.3) |
| 13 | major | Builders skipped Phase 0; eight input reconstructions | one logging replay through the real engine (6.1) |
| 14 | major | Restatement writer and checker errors are correlated; `summarise` gains nothing | `summarise` stays hosted; test extractive say-back first; train the checker on the writer's outputs (4) |
| 15 | major | Trained heads slow the fix loop while the tree changes | readiness criterion; changing readings stay on the small LLM or hosted (9) |
| 16 | major | Governance, validation, versioning, cost, people missing | section 10 |
| 17 | minor | No non-inferiority margins or power | pre-registered margins, minimum positives, ≥4 live-gate runs (7.2, 7.5) |
| 18 | minor | Document errors (numbering, shared-pass claim, budget focus) | fixed |

---

## 13. Domain review (2026-09-26): findings and what changed

A domain reviewer (pharma field sales, medical affairs, pharmacovigilance) checked revision 2 and read every prototype
label for outcome, identity, placement and restatement. All 12 findings accepted. Finding F2 corrected a wrong
statement in revision 2 ("0 adverse events in the scripts" - re-measured: 521 calls, 131 distinct replies, a few
templates).

| # | Severity | Finding | Change |
|---|---|---|---|
| F1 | critical | The costly-error list missed PV and compliance errors: AE / PQC / special situation dropped or misattributed, wrong "reported" status, off-label records, medical-information requests, patients double-counted, competitor mentions | ranked costly classes (7.2) |
| F2 | major | The scripts do contain AEs - hundreds of positives from about four templates | corrected (6.2); templates never used to test AE recall |
| F3 | major | 300 real AE positives cannot come from rep calls | PV intake narratives, PV-written cases, shadow-mode positives; PV labels (7.1) |
| F4 | major | The backstop is itself unmeasured; no combination rule; AEs arrive split across turns | measure the backstop; OR-only rule; every safety disagreement to PV; earlier turns in the events context (5, 7.4) |
| F5 | major | Faithfulness must count omission of safety content, barriers and hedges | definition changed; safety recap lines never model-summarised (4) |
| F6 | major | Teacher labels for placement (29% of patient lists wrong) and restatement (4 of 11 wrong) are not usable unreviewed | human verification rules (6.3) |
| F7 | major | The tree's definitions do not decide many real cases | written labelling guide, 20% double-labelling, kappa target (7.1) |
| F8 | major | Compliance categories missing from tree and gold set | category I; domain / compliance rulings before labelling (7.1, 7.4) |
| F9 | major | The plan was naive about how reps talk | rep vocabulary and behaviours into the ASR channel and gold set (6.3) |
| F10 | minor | Prototype "domain_review" labels were agent-made; 3 of 20 attached to the wrong turn | never gold; provenance names (6.3) |
| F11 | minor | No safety gate | PV-set gate (7.5) |
| F12 | minor | Placement context lacked the previous visit's counts | added (5) |
