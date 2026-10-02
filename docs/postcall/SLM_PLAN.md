# Replacing the hosted LLM calls with in-house models

A plan for the data science team. It describes where the call-debrief bot uses language models today, which of
those calls could be replaced by models we train and serve ourselves on GPU, what has to be in place before any
training, and how a replacement will be judged before it goes live.

Scope: the debrief core (`callbot/postcall/`, `DIALOGUE_CORE=debrief`), the INLEXZO / OS tree. Code paths are relative
to the repository root.

**Status (2026-09-27).** Revision 4. The approach (section 4): a hybrid - five classifiers for the classification
readings, one small LLM for the judgement and writing readings, the hosted model as fallback - chosen per reading by a
benchmark on a gold set labelled by the domain team. The logging replay and the first training data are built (6.1);
no model is trained until the gold set exists. The plan was reviewed by an independent senior data scientist and by
the domain team (pharma sales, medical affairs, pharmacovigilance); their findings are folded into sections 4-10.

---

## 1. Why

1. **Domain accuracy.** Today every decision is made by a general-purpose hosted model steered by a prompt (gpt-5.4-mini
   and -nano in validation; MiniMax-M3 in development, and as the teacher for the training data). The errors the domain team finds are domain-specific: a rep's "sure" read as an answer, "not
   at the moment" read as a request to pause, "one or two patients in mind" read as an eligible patient. A model
   trained on this domain's language may make fewer of these errors. This is a hypothesis to test, not a given.
2. **Latency.** Each hosted call takes about 0.8-1.7 s. A small model on a local GPU answers in milliseconds (an
   encoder) to about 50-150 ms (a small generative model with short JSON output). How much of that reaches the rep
   depends on the turn's critical path (section 8), not on the per-call time.

---

## 2. How the bot works (what the models are for)

A rep calls in after visiting a doctor. The bot walks a fixed tree of questions written by the domain team
(`fixtures/jnj/postcall/inlexzo_os_tree.json`). The model never writes a question and never picks one from free text.

For each rep reply, the bot:

1. **Reads the reply** with several small, separate model calls (`callbot/core/comprehend.py`, method `read`).
   Each answers one narrow question: did the reply answer what was asked, did it mention an adverse event, which of
   the question's answers did it give.
2. **Updates a structured record** of the visit (`callbot/core/record.py`, `VisitRecord`).
3. **Decides the next question** from the tree and the record (`callbot/postcall/policy.py`). For each candidate
   question it checks the conversation so far: has the rep already answered it, or ruled it out? This is the "memory
   reading" (`Comprehender.hear`).
4. **Speaks** the domain team's wording, sometimes preceded by a short restatement of what the rep said. The
   restatement is the only generated text, and it is checked for faithfulness before it is spoken.

Most model calls are classification or extraction. Several are **second looks**: a separate check that exists because
the first reading made a measured kind of error (wrong skips fell from 9.6% to 1.1%, invented facts from 6.5 to 0 per
100 replies, once the second looks were added). Any replacement must keep those checks independent (section 4).

---

## 3. Where models are used today

Every reading goes through `Comprehender._call` in `callbot/core/comprehend.py` (a prompt, a JSON answer parsed
into a Pydantic schema from `callbot/core/record.py`). Latencies are medians from `python -m
callbot.postcall.tools.latency_profile` on gpt-5.4-mini / gpt-5.4-nano.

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
| 23 | `about_item` | second look before a documented account barrier is passed over on earlier words: are they about THIS item | ABOUT_THIS_ITEM / ABOUT_SOMETHING_ELSE | when the memory proposes a barrier skip | ~0.9 s |
| 22 | `compliance.detect_adverse_event` (`callbot/postcall/service.py`, the adverse-event backstop) | fail-open safety net: regex plus a hosted LLM second opinion on every turn | yes / no | every turn | - |

Row 22 is a safety backstop and **stays hosted and unchanged in every configuration** (section 7.4). The documented
account-barrier questions (`docs/ACCOUNT_BARRIERS.md`) use the same readings (rows 1, 4, 11, 19, 23). The large model is
used only offline (writing test scenarios, judging) and is out of scope.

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
| 4 | **Checker** | encoder pair classifier with a task indicator | the second looks (5, 9, 15, 21, 23) and `_check` faithfulness (16) | yes / no per check; faithful / changes (omitting safety content, a barrier or a hedge counts as a change) | the reading or restatement being checked and the text it is based on |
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
retraining per brand until a second tree shows otherwise (section 8). Rules for the classifiers:

- **Tree-specific labels are inputs, not fixed outputs** wherever the tree defines them (question matcher; safety events
  scores each event definition). Fixed output heads would make every new label a retrain.
- **One task indicator per task** in a shared classifier, so different criteria are never pooled into one target.
- Pair models need one pass per pair (routing scores every open question): plan the batching.

The benchmark compares each model with the hosted gpt-5.4-mini on the gold set (7.1), per task. A task moves only if
its model is non-inferior on the task's costly classes; otherwise it stays hosted.

**Stays hosted:** the adverse-event backstop (row 22); `summarise` (row 18), which runs between turns so moving it gains
no latency; the large model's offline jobs.

### The restatement (rows 16-17)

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

## 5. Context and state

Each model gets exactly the input the production reading gets; the logging replay (6.1) records it, so nobody
reconstructs it.

| Reading | Input |
|---|---|
| reply act | the bot's last line, the reply, a short summary of the record, the question's topic |
| events | the reply, the rep's earlier turns (an adverse event can be split across turns), events already followed up |
| question matcher | the question's wording and `asks_for` (or an outcome's or fact's definition), the text, the task |
| identity | the question and the reply; for the roster match, what was offered |
| checker | the reading or restatement being checked, and the text it is based on |
| small LLM | memory: the whole conversation, the question, `asks_for`, premise, parts; placement: the reply, the patients on record, the previous visit's counts; restatement: the rep's words |

**No model holds the call.** The engine keeps the state in `VisitRecord` (the conversation, the rep's words per
question, what was taken, ruled out or volunteered, the patients, events followed up) and passes each reading the slice
it needs. A trained model replaces only the reading: for "has the rep already given the barrier?", the model answers
from the conversation it is given; the engine decides, files the words and says them back. A call is typically 1,500-3,000
tokens, well within a small LLM's context.

---

## 6. Data

### 6.1 Built: the logging replay and the training data (branch `ml/training-data`)

- `Comprehender` logs every reading with its full input and output when switched on (off in the service).
- `callbot/postcall/tools/reading_replay.py` runs the real engine over the domain scripts with logging on;
  `training/generate_offscript.py` adds off-script rep lines (22 behaviours, ~30% as speech-recognition output) and
  replays them the same way; `training/build_datasets.py` writes, per model, train / val / report-only splits
  (deduplicated, split by cluster, provenance on every item) and blind labelling sheets for the domain team.
  How to rebuild and resume: `training/README.md`.
- Status 2026-09-27: built and versioned in `training_data/` (per model `*.jsonl.gz`, `README.md` with the model's
  requirements and the build's counts, `stats.json`; blind labelling sheets, 400 rows per model). Items: reply act
  12.3k, question matcher 13.1k, identity 1.4k, checker 10.4k, safety events 6.6k, small LLM 13.1k, from the 581
  scripts, 2,200 off-script lines and 991 account-barrier lines, MiniMax-M3 as teacher. The generated data fills the
  classes the scripts lack (waits 1 -> 294, questions back 2 -> 201, roster rejections 0 -> 296).
- Items where the teacher contradicts the behaviour a line was written for, or reads a patient name the generator
  never wrote, go to human review, as do all placement and restatement items.

### 6.2 What the sources are worth

| Source | Worth |
|---|---|
| Domain scripts: 1,407 calls, all INLEXZO / OS | 2,384 distinct rep replies in 19,945 turns; on-script only; adverse events in 521 calls but 131 distinct replies from a few templates: training only, never to test safety recall |
| Generated off-script lines | fills rare classes; training only, never a test item |
| Domain review calls: 11 calls, 101 rep turns | the only human-grounded material; test only |
| Teacher labels | training material; cannot show a model beating the teacher; placement and restatement need a person |

### 6.3 Rules

- Deduplicate and cluster before splitting; report on replies never seen in training.
- Provenance on every label: `domain_reviewer` (the only gold), `teacher`, `engineer_seed`, `rule_structural`,
  `third_opinion`.
- Generate part of the training data and all generated test data with a model family other than the teacher's.
- Add speech-recognition noise and the reps' real vocabulary (TAR-200, BV / PA, buy-and-bill, J-code, ASC / HOPD, the
  nurse navigator or office manager instead of the doctor); retrain once real recognizer output exists.
- Generated safety data is realistic: no patient names attached to every adverse event, no chart details a rep does
  not have.

### 6.4 Never used for training

The sealed halves of every test bank, the `deviation_eval` cases, `docs/postcall/nbq/scripts/domain*.txt`, the live-gate dev
file, the domain review calls. The corpus dev split was used to tune the prompts: reported, never used to decide.

---

## 7. How a replacement is judged

### 7.1 The gold set

Labelled by the domain team (and pharmacovigilance for safety), independent of the teacher and the candidate. Before
labelling: a written guide with the domain's rulings on cases the tree's definitions do not decide; 20% double-labelled
with an agreement target. Safety positives come from PV's de-identified field adverse-event narratives, not from rep
calls (11 review calls held 1 adverse event).

| Category | First pass |
|---|---|
| A reply acts (hold, resume, will-answer, stop, questions back, cut-off) | 150 |
| B identity and roster verdicts | 120 |
| C placement and counts | 250 |
| D decisions and outcomes | 150 |
| E access and logistics facts | 120 |
| F adverse events, PV-labelled, with hard negatives | 250 |
| G product quality | 80 |
| H patient identifiers, with negatives | 160 |
| I compliance (off-label, medical-information requests, competitor mentions) | 80 |
| J memory positions in whole calls | 200 |
| K restatements and recaps | 100 |
| **Total** | **~1,900** (60-80 domain hours, 15-25 PV hours) |

About 300 items per costly class measure a ~5% error rate to ±2.5%; showing a miss rate under 1% on adverse events
needs about 300 real positives. Until the gold set exists, the only claim is "agrees with the teacher X% of the time".

### 7.2 Decision rule

Paired comparison on the same items (McNemar, bootstrap by call), pre-registered non-inferiority margins per costly
class, a minimum number of positives per class, calibrated scores. Costly classes, most costly first: a safety item
missed or misattributed; a wrong "reported" status; a patient identifier kept; an off-label record; the wrong doctor; an
invented outcome or double-counted patients; a wrong skip; an extra question.

### 7.3 Rollout

Thresholds from a cost matrix; a cascade that sends uncertain answers to the hosted model; shadow mode on real calls
with disagreements adjudicated; switch only after shadow mode, keeping a 5% hosted sample as a drift monitor.

### 7.4 Safety

The hosted adverse-event backstop stays, unchanged, on every turn. A trained events model may only add positives (OR
with the backstop) and does not become the deciding detector until real PV positives exist. The backstop itself is
measured on the PV set. In shadow mode every safety or identifier disagreement goes to PV.

### 7.5 System gates after any swap

`replay_eval --system policy --split dev`, `deviation_eval --repeats 3`, `live_judge_eval --set sealed` (at least four
runs), `nbq run docs/postcall/nbq/scripts/domain6_*.txt`, `barrier_check`, a safety gate on the PV set, `latency_profile` and
`load_check`.

---

## 8. Latency, serving and scale

- **The critical path decides the turn, not the per-call time.** The memory is a chain (heard ~1.1 s, then the second
  look ~0.9 s, then a faithfulness check ~0.9 s); the restatement and its check (1.7 s + 1.0 s) are the longest chain in
  a reply's reading. Measure the critical path per turn type with fast fake models (`latency_profile`, `load_check`)
  before training anything. End-of-speech detection in the voice loop will add 300-700 ms.
- **Serving.** Each model sits behind the `Comprehender` method it replaces, same return type; a setting per reading
  chooses hosted, in-house or cascade. GPU for the encoders and a 3-8B small LLM with LoRA adapters.
- **Scale.** Models hold no call state, so they replicate behind a load balancer and batch. The number of models does
  not grow with brands and roles when the tree's labels and definitions are inputs, but all data is INLEXZO / OS:
  expect retraining per (brand, role) until a second tree shows otherwise. The service itself keeps call state in one
  process; several instances need shared storage (a deployment task).

---

## 9. Phases

| Phase | Work | Exit |
|---|---|---|
| 0a | Logging replay and training data | done (6.1); relabelling on MiniMax-M3 in progress |
| 0b | Gold set with the domain team and PV | guide agreed; agreement target met; per-class sizes reached |
| 0c | Critical-path latency with fast fake models | per-turn-type critical path known |
| 0d | Governance (section 10) | data use, redaction, retention, validation route agreed |
| 1 | Per reading: classifier vs small LLM vs hosted, on the gold set | a decision per reading, paired results per costly class |
| 2 | Build what passes; cascade and shadow mode | non-inferior per class; system gates unchanged |
| 3 | The memory reading on the small LLM, out of the cascade | beats the hosted reader on the gold set's memory items |

Move a reading only after its labels have been stable for an agreed period (e.g. four weeks without new moves, events
or outcomes); readings that still change stay on the small LLM or hosted, where the prompt stays editable.

---

## 10. Governance

- **Data:** logs hold rep speech, adverse events and possibly patient information: redaction before storage,
  retention and access rules, and permission to train on production calls.
- **Validation:** a model that influences adverse-event routing may fall under computerised-system validation; ask
  QA / regulatory before phase 2.
- **Versioning:** each model version tied to the tree version and the data build, and written into each logged call.
- **People and cost:** labelling time and turnaround; GPU against current hosted spend.

---

## 11. Open questions for the DS team

1. Base model and size for the small LLM on the available GPU, and its latency with batching.
2. Encoder family for the classifiers; whether the paired (definition + text) design holds for events and outcomes.
3. Getting the gold set with the least domain effort (e.g. active learning on candidate-teacher disagreements).
4. How a tree change maps to retraining and re-evaluation.
5. Production monitoring: what to log, how drift is reviewed.
6. Which recognizer will be used, so the noise channel matches it.
