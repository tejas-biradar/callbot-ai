# CLAUDE.md — callbot

Pharmaceutical sales **call-logging voice assistant**. The bot **initiates** a post-visit
debrief (greets the rep by name), confirms the HCP/account, derives the product from the
graph, and walks a **product-specific debrief** — logging products, samples, access/barriers,
objections, commitments, adverse events while staying natural and surfacing account context.
Built across the J&J portfolio (`data/jnj.py`): Darzalex/Tecvayli/Talvey/Carvykti (heme),
**INLEXZO** (GU/bladder), Erleada, Rybrevant, Tremfya/Stelara (immunology), Spravato/Invega
(neuro) — each carries its own **query graph** of debrief topics. Two design goals: **fast**
(sub-second turns) and **interesting/useful** (remembers across visits, surfaces barriers in flow).

> Setup + full **HTTP API reference** & examples: **`README.md`**.
> Solution design of the debrief core (as built; how the tree scales it): **`docs/postcall/DEBRIEF_SOLUTION_DESIGN.md`**.
> The first (legacy) core's design: `docs/legacy/SOLUTION_DESIGN.md`.
> Code walkthrough (one call through the code, file by file): **`docs/postcall/CODE_WALKTHROUGH.md`**.

## Layout (2026-10-02)
- `callbot/postcall/` = the debrief core + `tools/` (its gates/evals); `callbot/precall/` = the pre-call prep (+ its
  `/precalls` router, `docs/precall/PRECALL.md`); `callbot/legacy/` = the first core + `tools/`; `callbot/apps/` =
  SHARED entry points (api.py serves BOTH flows, nbq, review, web/). Fixtures, docs and tests follow the same split
  (`fixtures/jnj/postcall|precall`, `docs/postcall|precall|legacy`, `tests/postcall|precall|legacy`).

## Working rules (IMPORTANT)
- **Use the Bash tool, not PowerShell**, for shell commands here.
- **All config lives in `.env`** (pydantic-settings). Change models/keys by editing
  `.env` — never via shell env-var overrides.
- `.env` holds a live `OPENAI_API_KEY` (`sk-proj-…`). **Never echo, print, or commit it.**
  `.gitignore` excludes `.env` and snapshots.
- When running live tests, **read the actual output critically** (role-play both humans):
  catch parroting, repetition, tangents, robotic phrasing, ID leaks — don't just confirm
  it ran. You are the QA.

## Run
```bash
# one QA scenario (0..19): real models, prints transcript + per-turn first-token/full latency
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.legacy.tools.qa_suite <idx>
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.legacy.tools.qa_suite          # list scenarios
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.legacy.tools.qa_cli --jnj      # interactive streaming CLI
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.api               # FastAPI service on :8000 (Swagger at /docs)
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m pytest                         # 488 tests, offline (mock; tests/conftest.py forces it)

# STRESS the INLEXZO/OS query graph: paraphrased reps + injected noise, real models.
# Judges tree correctness (stage reached, answers recorded) AND latency/speculation.
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.legacy.tools.stress --list
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.legacy.tools.stress --journeys all --seeds 2 --noise 0.3 --ahead 0.3
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.legacy.tools.stress --until-converged --max-rounds 3

# DOMAIN TEAM flow checker (guide: docs/postcall/nbq/README.md) — chat/run over real HTTP, tree
# annotated in the flow document's wording; tree/validate/trees work offline.
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.nbq trees
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.nbq chat --brand INLEXZO --role OS
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.nbq run docs/postcall/nbq/scripts/access_blocked.txt   # a LEGACY-tree script (DIALOGUE_CORE=legacy); for the debrief: domain6_*.txt
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.nbq validate fixtures/jnj/query_graphs/inlexzo_os.json

# PRE-CALL prep (callbot/precall/, docs/precall/PRECALL.md): same server, endpoints /precalls; on by default
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.nbq precall --rep os_001
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m pytest tests/precall

# The validation page (post-call AND pre-call, a switch at the top right): http://127.0.0.1:8000/ui - same capability as `nbq chat`, served by the API.
# Re-check it in a REAL headless Chrome (DevTools protocol, no npm packages; exit 1 on a page JS error):
node callbot/apps/ui_check.js out/

# ENGINEER contract check over real HTTP: every endpoint, error paths, SSE framing, lifecycle.
# `journeys` needs TEST_ENDPOINTS_ENABLED=true (POST /test/reset; loopback-only, never deployed).
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.api_check smoke --spawn
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.api_check journeys --spawn --coverage

# Compare provider PROFILES on the real HTTP turn path (wall-clock + speculation hit rate)
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.legacy.tools.latency_matrix --profiles openai

# Size a model role on EVIDENCE: replay ONE decision per case, exact production prompt.
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.legacy.tools.gate_eval --provider openai --models gpt-5.4-nano,gpt-5.4-mini --context noisy
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.legacy.tools.phrase_eval --models gpt-5.4-nano,gpt-5.4-mini --show
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.legacy.tools.phrase_eval --suite free --models gpt-5.4-nano --repeats 2
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.legacy.tools.writeback_eval --repeats 3
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.legacy.tools.ahead_eval --repeats 3   # answers given ahead: misses vs INVENTIONS, held-out batches
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.legacy.tools.correction_eval --repeats 3   # corrections vs look-alike answers, scored on what lands in the RECORD
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.legacy.tools.opener_eval --repeats 4       # ready-check declines, terse / account-only openers, asides
```
A full stress run's pass rate swings widely run-to-run (single-seed 9-call runs ranged
11–33% on identical code) — **use `--seeds 2+` and don't read a delta from one run**. To
choose a model for a role, use the per-decision evals above instead; they are cheap and
their numbers mean something.

**HTTP API (`callbot/apps/api.py`; needs the `api` extra: fastapi+uvicorn).** Exposes the
SAME validated pipeline over HTTP: `GET /health` · `GET /reps/{rep}/hcps` · `POST /calls` ·
`POST /calls/{id}/turn` (full reply JSON) · `POST /calls/{id}/turn/stream` (**SSE**) ·
`GET /calls/{id}` · `POST /calls/{id}/end` (writeback → Interaction). SSE streams real model
token deltas (`stream=True`) but re-chunks them into **compliance-guarded whole sentences**
before emitting — a claim sentence never reaches the client/TTS (token-streamed from the
model, sentence-streamed to the client). Loader is `jnj` per `.env` → use rep ids like
`os_001`/`is_001` (not `rep1`). **Full endpoint reference + examples: `README.md`.** Tests
inject the mock provider via `app.state.settings_override` (`tests/legacy/test_api.py`).
qa_suite/qa_cli use the real OpenAI models from `.env`; pytest forces `mock` (fully offline) via `tests/conftest.py` (overrides .env, since .env sets real CLASSIFIER/INCALL providers).

## The debrief core (`callbot/postcall/`, `DIALOGUE_CORE=debrief`) - tree as the spine
A clean-slate core for INLEXZO/OS, built from the domain team's own 1,407 scripted calls
(`../feedbacks/generated_os_training_transcripts_14k.xlsx`). It answers the SAME HTTP surface
(`apps/api.py` delegates every endpoint to `postcall/service.py:DebriefCall` when the setting is
`debrief`; default in code is `legacy`, pytest pins `legacy`). Design, in one breath:
- **ONE tree file is the authoring surface** - `fixtures/jnj/postcall/inlexzo_os_tree.json`. Breadth =
  add a sibling node, depth = add a child with `when`, rich/thin = node `level` vs `richness`. The
  questions are the domain team's wordings, stored as data; the model never writes a question. The
  only generated speech is the `Noted - ...` restatement. Wordings marked `draft` are engineering
  placeholders awaiting domain approval and are only ever a fallback.
- **State is what is KNOWN, not a position** - `record.py:VisitRecord` (identity, patients placed on
  phases U/B/C/M/D, the rep's own words per node, volunteered, unscripted, corrections, unanswered).
  The next question is a pure walk of the tree over that record (`policy.py:next_node`).
- **Reading a reply = several SMALL scoped readings, generated from the tree, run in two parallel
  waves** (`comprehend.py`): events | move | the node's own reading | does-it-answer | routing, then
  second looks / mid-call placement / restatement only when the reply did more than answer. One big
  prompt with several closed sets degraded with every edit. **Never give a check the labels yes/no**:
  the model echoes the rep's own "No." - use labels like ANSWERED / OTHER_SUBJECT.
- **The record IS the call log** - `DebriefCall.end` writes the Interaction (recap, barriers, notes,
  AE flag) and the Flow NBQ stage derived from the record (`tree.persist`). The rep hears a recap and
  confirms it before the note closes; a correction lands on the question it corrects.
- **THE DECISION READS THE CONVERSATION (root cause, user ruling 2026-09-19).** Until then the next line was `node id -> one of
  its wordings`: `policy.next_node` never read the rep's words (only 24 outcome labels, 2 said-facts, case phases), and a day
  of guards AROUND that core (wording conditions, proof checks, second looks) took false claims 12% -> 3% while 'asks as if it
  had not heard' stayed at 11-17% of bot lines ('That did not come up.' -> 'Coming back to my question - ...'). Removing the
  'staff training you mentioned' line was a SYMPTOM fix; never report one as the fix. Now:
  (1) every question states ONCE what it `asks_for` and its `premise` (tree `questions`, plain domain words; two-part
  questions list `parts`, each with its own wording); (2) the record REMEMBERS the conversation (`record.convo`) and
  `Comprehender.hear(convo, question)` reads, per proposed question, what the rep ALREADY said to it anywhere in the call
  (`rep_words` copied, `restated`, `gives` NOTHING | PART | ALL, which parts are `missing`) and whether the rep RULED OUT its
  premise - PROOF not trust: words not found in the rep's own lines count as nothing heard; (3) `policy.decide` = the tree
  PROPOSES (its open questions, the domain's order), the memory DECIDES: premise ruled out -> not applicable (logged with the
  rep's words), ALL -> taken as answered (the rep's words are filed under it, its outcome is read from them), otherwise
  asked - and the LINE builds on what was heard: 'You mentioned <restated>. <the domain's question>', only the missing part of
  a two-part question is asked, and whatever was taken or dropped is ALWAYS said aloud first (`record.say_back`: checked
  restatement -> the rep's own short words -> a plain line), so a wrong reading is heard and corrected - nothing is skipped
  in silence. The model still never writes a question; the say-back is a restatement held to the recap's faithfulness check.
  Catch-all sweeps (`ask_always`) are never answered by earlier words - they say back the challenges already raised.
  Passing over a question has TWO authorities, each with its own second look against a wrong skip: routing's
  `volunteered` (sized by `postcall/tools/filing_eval`: 1.1% wrong skips dev, 4.5% held-out) and the memory's `taken` /
  `not_applicable`. Making the memory the ONLY authority retired a measured path and brought re-asks back; the
  union halved them on the sealed scenarios (16.3% -> 7.4%, four runs). The script gate decides the same way (`ReplaySystem(memory=True)`, `replay_eval --no-memory` for the plain walk). Measured BEFORE building
  (scratch prototype, 84 live dev positions): deaf re-asks 16.7% -> 4.8%, false claims 7.1% -> 2.4%, but a SILENT ask/skip
  verdict lost ~1 in 4 skipped questions and a free-form per-wording check by the small model rejected even the opening
  question - hence say-back instead of silent skips, and the authored wording conditions stay. Telling the reader what the
  question asks for raised agreement 66% -> 78% (225 pairs); a reasoning-model 'reference' was wrong on obvious premise cases,
  so disagreements are READ, not counted. 'Upcoming / next insertion' wordings are licensed by what the rep said or by
  patients on treatment, never by position C. Done = the domain team's own calls, replayed, read right to a person.
- **THE BACKEND IS THE OTHER HALF OF THE MEMORY (2026-09-20, user: 'why do you want to make it backend-less? you will have
  access to database of account, rep, role').** Awareness within a call was only half the crux: every call still started
  blank. Evidence: the domain's own wording *'What changed since the earlier count?'* appears 124 times in their scripts,
  68 of them right after the rep states a count with no correction anywhere in the call - it can only mean the count from
  the LAST visit; 375 held-out (rep, doctor) pairs are repeat visits. And the one cross-visit fact we did write, the Flow
  NBQ stage, was dropped by `store.to_state()`, so it never survived a reload.
  Now: **one state-of-play document per (HCP, product)** - `store.get_visit_state` / `set_visit_state`, carried in the SAME
  backend-neutral state document that the file snapshot and the SQL backends already share, so durable storage stays
  pluggable. The store keeps it opaque; its shape is the core's (`core/record.py:OnFile`): counts, where each patient
  stands, the outcome and the rep's words per question, `open_items` (barrier / support / AE follow-up), other physicians,
  the stage. **Every fact carries its provenance** (`FileEntry`: words, the short spoken form, date, rep, call id).
  Rules that make it safe to speak from: it is an EXPECTATION, never an answer (a question with an answer on file is still
  asked, as a confirmation - `on_file:` conditions license the domain's own wording); the rep's word always wins; only a
  SHORT restatement made AFTER the call (faithfulness-checked, off every latency path) may be spoken, never a raw quote of
  a previous answer; a settled answer is never read back, only the counts at the opener and items left OPEN; nothing older
  than `DEBRIEF_FILE_DAYS` is spoken; another rep's words are never 'you logged'; the write MERGES onto the document as it
  stands at write time (two calls on one doctor cannot drop each other, `version` counts writes); a doctor the roster does
  not have gets no file; an unreadable or future document is ignored, not guessed at; and a patient identifier has a
  second, independent defence before anything durable is written (`_names_a_patient`, a fail-safe backstop next to the AE
  detector - the reading is still the primary defence).
  Measured on two visits to the same doctor from HELD-OUT domain scripts: visit 2 opens *'Last time you logged 5
  identified, 1 started.'*, uses *'What changed since the earlier count?'*, and follows up last call's pending benefits
  verification. Two readings of the same line are worth keeping: the file spoke on EVERY question at first (noise -
  narrowed to counts + open items), and it quoted whole previous answers (now only a short checked form, or silence).
- **The validation page `/ui` and THIN clients (2026-09-21, user: 'keeping cli thin will help us').** The record of a
  call - turns with how each was read, reviewer notes, the end-of-call log, the `nbq-export/1` export - is kept by the
  SERVER (`apps/review.py`; `POST /calls/{id}/note`, `GET /calls/{id}/export?fmt=md|json`, `GET /targets`), so the
  page (`apps/web/index.html`, served by `GET /ui`, no build step) and the `nbq` CLI are both thin clients and export
  identically. Validated in a real headless Chrome driven over the DevTools protocol (Node, no packages) with the domain
  team's own call. Serving it surfaced two conversation defects, now fixed: a misread 'no' at the ready question ENDED
  the call on a rep who had begun ('yes just a moment' ... 'I have met with dr shah') - ending a call now needs an
  explicit decline; and a short reply belongs to the question it answered EXCEPT in the ready flow (excluding every
  question without `asks_for` instead freed 'Yes.' to answer later questions: hand suite 147 -> 132 -> 143 once
  narrowed). Deployment: `API_HOST`/`API_PORT` in .env (the image had bound 127.0.0.1 inside the container and did
  not ship `fixtures/`); the API has NO authentication and the between-visit memory is in-process only.
- **The scripts and the tree CONFINE the bot to the domain; they are NEVER followed blindly** (user directive after
  the domain review of 2026-09-19: the bot said "Outside of that access step and the staff training you mentioned"
  to a rep who never mentioned staff training - a false claim about the call). Every scripted wording was written
  for ONE scenario and may carry its assumptions; 60 of the tree's wordings take something for granted, and the
  domain's own scripts use that line in 15 of 80 cases where training was never mentioned - the corpus is not the
  oracle for WHEN a wording is legitimate. So (`core/conditions.py`):
  a node states `needs` (without them the QUESTION has no basis and is passed over), a loaded wording states what it
  `builds_on` (`needs` conditions, or `guaranteed_by` the walk's position, or `open` = known and unresolved), and the
  engine says only the most specific wording whose conditions the RECORD confirms (`tree.wordings`; `inventory.render`
  is strict - it never falls back to 'any wording'). Conditions: `said:<fact>` (tree `facts`: only things a reply
  states LITERALLY, each kept only with the rep's exact words as proof AND a second look; the negated forms are listed
  as `opposites` so 'training is already complete' has somewhere to go), `outcome:<node>=<v>` (the node's `outcomes`,
  or `tells` = what an OPEN question's answer also tells us, e.g. scheduled / not scheduled), `answered:`, `event:`, `known:`, `single:`,
  `phase:`, `flag:`, `not:`, `a|b`, `unverifiable`. No model chooses or writes a question: measured, letting the small
  model pick or compose the wording made false claims MORE frequent (31-38% vs 28% off-scenario) and half of all
  failures were the QUESTION, not its wording - the fix is answer-dependence in the tree, which is also what makes a
  richer tree safe to grow. `tests/postcall/test_debrief_core.py` holds the authoring check (every question can be asked
  without assuming anything; every condition names something that exists); `postcall/tools/wording_audit` is the authoring aid.
- **Understand the MEANING of a reply; never flatten it into one slot, never decide it with a word or length rule**
  (user directive 2026-09-19: "should understand the meaning and not blindly fill the slot like a robot ... semantic and
  contextual meaning is important, not the word regex"). "Yes, just a moment" is ready AND wait: event `hold_on` is read
  on every reply, the domain's pause line is said, the call stays open, and the question left hanging is asked again
  (move `resume` = "okay, go ahead"; after a pause the reply is read against the open question, or against the one that
  comes next - "okay, I met Dr. Fulton" answers it before it is asked). A CLOSED question still hears the rest of the
  reply (`says_more`: routed, kept, said back) and a note is NOT closed on "yes, and also ..."; a yes that names another
  account is not a confirmation. A spelled name is understood by the identity reading ('F as in Frank, U, L, T, O, N'),
  not by a letter pattern; "Okay." after a line that asked nothing is READ, not dropped by a word count. The only
  pattern/length rules left compare names as names, check the bot's own generated text, or trigger latency speculation.
- **The recap restates a long answer for what matters** (`Comprehender.summarise`, prepared BETWEEN turns by the stronger
  reading model): cutting at 28 words read back "He initially talked about 3 patients ..." and dropped "the remaining 3
  are not scheduled yet". Generated text in a clinical log, so: compliance guard + a faithfulness check with its OWN
  schema (`FaithReading`: what differs, '' is normal - reusing another reading's schema made it reject the rep's own
  words) that also refuses uncertainty turned into fact ("I believe he has one coming" -> "he has one coming"). A failed
  check = the rep's own words are read back. `postcall/tools/recap_eval`: 0 unfaithful on dev and held-out, ~70% of long answers
  restated, the rest fall back. Short answers are never restated.
- **After an INDEPENDENT review (2026-09-19, verdict 'mixed') the four causes it named were fixed as classes**:
  (1) EVERY assumption is a checked condition - node `needs` = what the QUESTION builds on (a doctor who decided
  against is not walked through scheduling), wording `builds_on` = what that wording additionally assumes; no prose
  `guaranteed_by`, no `open` (a test forbids them); new conditions `known:` / `single:`; only what the rep SAID ranks a
  wording; every question has a wording that can always be said, the engine walks down the tiers before giving up, and
  a question never asked is logged NOT ASKED (strict rendering had silently lost one and logged 'not answered').
  'I found matches for both physicians' is made TRUE (other physicians are really looked up) instead of silenced.
  (2) NO reading licenses a claim without proof: `outcome` / `tells` quote the rep's words, judge the FINAL state
  ('booked, then cancelled' = not scheduled), and treat a hypothetical or someone else's situation as stating nothing;
  a patient placed 'under evaluation' gets a second look; the spoken 'Noted - ...' gets the recap's faithfulness check;
  a repeatable event is followed up again only for a NEW occurrence. (3) Identity and 'hold on' are decided by MEANING:
  `match_reply` (CONFIRMS / SAME_DOCTOR_OTHER_PLACE / OTHER_DOCTOR / REJECTS_NO_DETAIL) replaced a name-similarity
  threshold; `waits` = is the rep STILL asking to wait when the reply ends (a cue-phrase event paused after 'hang on -
  okay, he has one patient'). State a definition POSITIVELY: the exclusions-first version caught 3 of 14 real holds.
  (4) Gates the author cannot tune on - see below. `ask_always` is only on the catch-all sweeps: the domain team allows
  skipping an answered question, so the STRICT script gate is ~93% and ~96.5% counting approved skips.
- **Domain review 6 (2026-09-22, three calls on 82378af) - five causes, fixed as classes (`fix/feedback6`).**
  (1) The identity steps advanced on 'already asked', never on what is KNOWN: 'sure' to 'can you spell the last name?'
  moved the walk on with nothing spelled (3 calls of 3); 'What city and state?' was asked of a rep who had just given
  them; the reply to the city question overwrote the ACCOUNT ('Dr. Chao at cleveland Ohio in cleveland Ohio'). Now
  `policy._as_provided` walks the 'as provided' path from what is known (`Identity.spelled`, `location`), each step at
  most twice and only while the rep gave NOTHING to it (an account named to the city question is still their answer -
  the domain's own review call 4); a reply is taken within the scope of the question asked (`_identity_content`,
  `_take_identity`); a rep who AGREES to give something is read as such (tree move `will_do`, sized on nothing but hand
  probes: 10/10 on MiniMax, 'sure' to the ready question aside - there the yes/no reading decides) and the bot WAITS
  (`go_ahead` bridge, draft): the line said is 'Go ahead.', the reply is read against the question it waits for
  (`fold(spoken=)`, `DebriefEngine._read_as`). (2) A correction re-placed patients even when it was not about patients
  ('sorry, he tries another product first, due to cost' moved 'one or two patients in mind' to eligible / decision open
  and the bot asked whether the doctor was proceeding with that case): `read()` re-places on a correction only when
  `about_patients`, else only a COUNT proved by its quote survives. (3) The domain's reason probe (`no_candidate_barrier`)
  was taken as answered by 'no new patient opportunities right now' - their scripts ask it every time (107 of 107 true
  no-patient openers). `ask_always` was tried first and re-asked it of a rep who had just given the reason ('prefers
  cystectomy, no other in-office workflow' - live gate): it cannot tell the reason from the absence. The memory can when
  the question SAYS it: its `asks_for` now states that 'no candidate' is the premise and only the reason answers it -
  measured on MiniMax, the reading separates 'absence only' from 'a reason given' 12/12; on gpt-5.4-mini the absence reads
  as 'partly' 6/6 (asked) but a blocker given reads 'partly' too 5/6 (one extra probe, building on what was heard - the
  reader treats the either/or as two parts; the outcome reading instead read the absence as 'no appropriate patients',
  the original miss). The question's `premise` ('there is no confirmed candidate') is REMOVED: the branch guarantees it,
  and stated as a negative the premise reading once inverted it on gpt-5.4-mini - the probe was dropped as not applicable
  (OpenAI validation). Plus an `after_heard` wording (draft). (4) A rep's question ABOUT the question ('is this for the
  new patient or the old
  one?') was answered with the recap of what is recorded: `Comprehender.asks_about` reads the KIND (ABOUT_THE_QUESTION |
  REPEAT | WHAT_IS_RECORDED | OTHER; 7/7 hand probes on MiniMax - the domain's scripts hold no rep question but 'are you
  there?', 538 of 538), and the line is the question's own `clarify` wording (tree `questions[*].clarify`, drafts for 14
  questions) else 'I mean <topic>.' (`clarify_plain`), the question repeated, or the recap - only for 'what have you
  got?'. (5) The recap left out the possible new patient (`other_patients` is now a recap node) and called two patients
  ON INLEXZO '2 identified' (the placement prompt: ONE short line, a count of patients on treatment is `started` - a longer
  version placed 'one or two patients in mind, not ready yet' as ELIGIBLE 4/4); a name typed in lower case is said back
  as written (`_as_written`: 'dr.gary bose' -> 'Dr. Gary Bose'). Found by the OpenAI validation: that same opener was
  placed as eligible 2 times in 4 on MAIN's prompt too (the team's call had got 'being evaluated'), and the walk then
  asked whether the doctor was proceeding with 'that case'. Now an eligible (B) placement gets a second look of its own,
  by the tree's definition ('whether they are eligible is not established yet' -> U): `_eligibility_established`. Asking
  the placement for the rep's words as proof instead demoted '4 identified, 1 started' 1 in 4. Measured, 9 openers x 4:
  36/36, including the hypothetical 'if one comes up' that was a patient 2-3 times in 4 before. The three calls are regression
  scripts (`docs/postcall/nbq/scripts/domain6_*.txt`); found on them: `nbq run`'s `stage=` / `asks=` / `never-asks=` checks read
  the legacy `qg_*` fields, which the debrief core never sent - `stage=` always failed and `never-asks=` always passed
  (fixed: the checks read `debrief.node` / `debrief.stage` too). Open for the DOMAIN TEAM: a place in the tree for 'the
  doctor prefers another product' (their reviewer's ask; no script and no node holds it - the words land under the
  post-BCG question and the future barrier), and the draft wordings above.
- **Identity: the rep's word wins.** The roster is a lookup aid. A rejected match ("no, account is Boston Medical
  Center") takes the domain's own 'as provided' path, is never asked twice, and the log keeps both versions. A doctor
  the roster does not have is written as an UNMATCHED visit: no HCP record and no stage is touched (it used to fall
  back to the call's default HCP). A question the rep already answered unasked may be skipped (domain decision); the
  script gate reports those skips separately because the scripts always ask.
- **Gates - always run the script gate AND the off-script gates together**:
  `python -m callbot.postcall.tools.replay_eval --system policy --split dev|heldout` (next-question agreement
  with the domain scripts, teacher-forced; order-only baseline 72.3%),
  `python -m callbot.postcall.tools.deviation_eval --repeats 3` (hand-written off-script floor) and
  `python -m callbot.postcall.tools.deviation_random --runs 140` (off-script lines written by the large model
  at random points of held-out scripts, fresh readings). A change that helps one and costs the other
  is not a fix.
- **The grounding gate**: `python -m callbot.postcall.tools.grounding_eval` - the engine's OWN next line at sampled script
  positions, in-scenario and off-scenario (the rep's later replies made terse), judged by the large model for a false
  claim about the call. The judge is itself checked first (`--calibrate`, 10 cases whose answer is not in doubt);
  `--rejudge` re-judges saved lines. 2026-09-19: 12% -> 4% off-scenario on dev, 0% on held-out positions.
  `postcall/tools/facts_eval` sizes the said-facts reading (invented facts per 100 replies: 28 with fuzzy facts, 9 literal,
  6.5 with opposites, 0 with the second look - at the price of missing ~1/3, which only costs a plainer wording).
  `postcall/tools/filing_eval` sizes the check that lets a volunteered answer SKIP a question, on its REAL input (what routing
  proposes; only ~15% of those candidates truly answer): wrong skips 9.6% -> 1.1% dev / 4.5% held-out.
- **Gates the author cannot tune on** (the review: 'teacher-forced, scenario-bound, tuned on what they report'):
  `postcall/tools/live_judge_eval` - the LARGE model writes the visit scenarios AND plays the rep, the real engine answers, every
  bot line is judged for a false claim / a re-ask; `--set dev` to work on, `--set sealed` to REPORT only (2026-09-19
  sealed: 4.4% of bot lines, 16% re-asks). Same dev/sealed split for `outcome_eval` (invented outcomes 6.5% -> 1.1% dev,
  0.4% sealed), `identity_eval` (108/108 both) and `deviation_random --bank sealed` (no example phrases in the briefs;
  91.3%). NEVER look at a sealed set's failures to change a prompt. `postcall/tools/label_export` writes the sheets for the
  DOMAIN TEAM to label (`docs/postcall/nbq/labelling/`); `filing_eval --labels <csv>` then scores against THEIR labels - the
  model reference calls 10% of skips wrong, several of them arguably right.
- **Size ONE reading on domain truth, never on hand probes**: `python -m callbot.postcall.tools.answers_eval`
  (`--reading answers|second_look`, `--prompt-file`, `--repeats`) uses the scripts' own question/reply
  pairs plus out-of-step pairs cleaned by the large model. Eight hand probes once went 12/12 while the
  script gate lost a point. `postcall/tools/second_look_probe` compares label pairs quickly (a floor, not a
  measurement); `postcall/tools/replay_why WANTED GOT` shows the reply behind a gate confusion and how it was read.
- **A failed model call reads as an EMPTY reply, which looks like a measurement.** Every gate prints
  `*** INVALID RUN ... ***` when any call failed (quota, network) and live turns carry `read_failures` -
  look for that line before believing a number. (An exhausted OpenAI balance once produced a plausible
  94.9% / 52% / "19%" and a prompt was rewritten on it before it was noticed.)
- **A cached reading belongs to the MODEL that made it**: the on-disk cache is one file per reader model
  (`.debrief_cache/readings.<model>.jsonl`, `comprehend.cache_file`). With one shared file, switching
  `CLASSIFIER_PROVIDER` in `.env` replayed the previous model's readings and every cached gate (script gate,
  grounding, filing) would have reported the OLD model's numbers under the new model's name. The `*_bank.json`
  files are the TEST SETS (written by the large model) and are shared on purpose, so two readers are compared on
  the same items.
- **Live check over HTTP**: `python -m callbot.postcall.tools.debrief_call_check` (API running with
  `DIALOGUE_CORE=debrief`) - a rep that answers the node actually asked, four deliberate off-script
  replies, per-turn wall-clock and the write-back. Read the transcript; the exit code only covers the
  call closing, the log + stage being written and no failed model call.
- **Latency of a debrief turn (2026-09-21, `perf/turn-latency`) - the same readings, only EARLIER; never different ones.**
  Measure with `postcall/tools/latency_profile` (every stage and model call of four real calls; `read` is ~80% of a turn).
  (1) `DebriefRuntime.warm_up` at start-up: the first request of each model client paid 9-15 s, the first turn after a
  start took 30.4 s -> 1-2 s. (2) The memory reading is RE-AIMED once the first wave of `read` knows the branch
  (`read(on_wave1=)` -> `DebriefEngine._aim_after_wave1`): the start-of-turn guess cannot know the reply, so the opener and
  the reply after a pause changed the branch and `decide` waited 2-4 s; now opener decide 2.2 s -> 0-1.1 s, after a pause
  2.6-4.2 s -> 1.8 s, wall p90 4.3 -> 3.8 s. Its FIRST version was never joined: it re-folded a record already half-folded,
  heard a conversation one line longer than `decide` reads, and the cache key never matched - the unit test now asserts
  every reading `decide` needs was started with the SAME key. Proof of neutrality: `postcall/tools/ahead_ab` (hear-ahead off vs on
  over one shared cache: 64 steps identical, 0 readings the turns needed that the plain run had not made; the guesses cost
  ~10% more readings). (3) A guess WAITS on the readings it starts, so it runs on its own workers (`Comprehender._ahead`):
  in the shared pool, 24 calls at once hung EVERY call (16 with the re-aim) - found with `postcall/tools/load_check` (the real
  service, a fake model that sleeps like one, no key). Not done, a user decision: starting the 'Noted - ...' reflection
  and its check earlier (1.75 s + 1.0 s, read's longest chain) and the provider's priority tier.

## Models (per-job roles, all provider-agnostic via `.env`)
| Role | `.env` | Model | Used for |
|------|--------|-------|----------|
| LARGE | `LARGE_MODEL_ID` | `gpt-5.4` | agenda generation (one-time, pre-call — off every latency path) |
| SMALL | `SMALL_MODEL_ID` | `gpt-5.4-nano` | user-facing **phrasing** (every turn) |
| CLASSIFIER | `CLASSIFIER_MODEL_ID` | `gpt-5.4-mini` | per-turn comprehension → **turn intent (drives routing)** + `gate_answer` + in_domain/AE/objection/fills/notes; reads short replies IN CONTEXT; regex = safety backstop only |
| EXTRACT | `EXTRACTOR_MODEL_ID` | `gpt-5.4-mini` | **in-call rolling** extraction (runs during the call → must be fast) |
| WRITEBACK | `WRITEBACK_MODEL_ID` | `gpt-5.4` | **end-of-call** write-back (post-call, no latency constraint → strongest model); falls back to EXTRACT |
| INCALL | `INCALL_MODEL_ID` | `gpt-5.4-mini` | §4a in-call reasoning (proposes barriers; may enrich a tree question via `context_fact`) |

**Providers are pluggable client-side** (`llm/openai_client.py` is ONE class for every
OpenAI-protocol vendor; `Settings.client_options_for` supplies base URL / Azure auth /
json_mode / vendor extra_body). `*_PROVIDER` accepts `openai | azure | minimax |
openai_compat | google | anthropic | mock` — switching vendor or model is a `.env` edit,
never a code change. Azure: `*_MODEL_ID` is the DEPLOYMENT name + `AZURE_OPENAI_ENDPOINT`.
A subscription 'Token Plan' MiniMax key answers 429 to a burst (one debrief turn fires ~10 readings): `MINIMAX_MAX_CONCURRENCY`
caps requests in flight per endpoint process-wide (`llm/openai_client.py`), with `LLM_MAX_RETRIES` for the SDK's back-off -
cap 4 + 6 retries ran whole gates with no failed call (~3 calls/s; one gate at a time, the cap is per process).
MiniMax: M2.x always think (inline `<think>…</think>`; the client strips it in both
`complete` and `stream`), only M3 can disable thinking — measured M3 + `thinking:disabled`
is ~2-4x faster than M2.x on both on-path shapes: use **MiniMax-M3** with
`MINIMAX_EXTRA_BODY={"thinking": {"type": "disabled"}}` when developing on MiniMax. The domain team validates on
OpenAI (gpt-5.4 / gpt-5.4-nano / gpt-5.4-mini, with `MEMORY_MODEL_ID=gpt-5.4-mini`) - see `.env.example`.

`Settings.provider_for(role)`/`model_for(role)` dispatch; unset CLASSIFIER/EXTRACT/INCALL
fall back to SMALL/LARGE.

**Role sizing is MEASURED, not assumed** — `legacy/tools/gate_eval` (81 gate cases) and
`legacy/tools/phrase_eval` (14 tree nodes, LLM-judged topic fidelity). Latest, gpt-5.4 family:

| | phrasing | gate answers | p50 |
|---|---|---|---|
| `gpt-5.4-nano` | **100%** on every check (topic fidelity, one question, no stiffness, no leaks, brevity, weaves the §4a fact) | **9%** — returns an empty `gate_answer` | 540 ms phrase / 886 ms classify |
| `gpt-5.4-mini` | 100% (93% weaving the fact) | **100%** | 656 ms / 884 ms |

Note the asymmetry: nano *writes* fine but does not reliably populate an optional JSON
schema field from an instruction carried in the user-context blob. So **nano phrases,
mini classifies** — and since both classify at ~885 ms, nano buys nothing there.
The old "nano underperforms at phrasing" note is obsolete: that was when the phraser also
had to PICK the topic from a pool. With `fixed_topic` it renders one chosen topic and nano
is equal to mini and ~116 ms faster.
**Model access (this key):** OK — `gpt-5.4{,-mini,-nano}`, `gpt-5{,-mini,-nano}`,
`gpt-4.1{,-mini,-nano}`. 403 — `gpt-4o-mini`, `gpt-5.1`.

## Architecture (phase × intent, two-speed)
- **Routing core** — `dialogue_manager.py` (`process_turn`): an explicit conversation
  **PHASE state machine** (`models.Phase`: GREETING→IDENTIFY→CAPTURE→WRAP→CLOSED on
  `CallSession.phase`) × an LLM **turn intent** (`TurnAnalysis.intent`, closed set in
  `models.INTENTS`, from the nano CLASSIFIER) → `BotAction`. **Routing is NOT regex** — the
  old regex/elif soup was replaced by `_route` + per-phase handlers (`_h_identify/_h_capture/
  _h_wrap/_h_closed`, `_capture_action`, `_offer_wrap`). Each phase defines its legal actions,
  so the "anything else?" loop, post-wrap agenda bleed, and confusion-as-fabricated-concern
  are impossible by construction. Only safety backstops remain (AE detector + `_OFFDOMAIN_RE`,
  fail-open). The bot **initiates** the call (`open_call` greets first). Short replies are read
  IN CONTEXT (a "no" answering "any barriers?" = provide_info, not a wrap — see classifier
  `_SYSTEM`). DON'T add routing regexes (user directive); fix mis-routes via the classifier
  prompt or phase logic.
- **Product QUERY GRAPH (the domain team's tree)** — `query_graph.py` +
  `fixtures/jnj/query_graphs/inlexzo_os.json` (from `Flow NBQ.docx`). A brand with a graph
  gets a **stage-gated** debrief instead of a flat checklist: the HCP×product **stage**
  (persisted on the graph edge, `store.get/set_product_stage`) picks the branch, and only
  that branch's few topics are open. Node kinds: **gate** (closed answer → `on[answer]`
  advances the stage) and **capture/topic** (logs one fact, `next`). The nano/M3 classifier
  returns `TurnAnalysis.gate_answer` on the SAME call that yields intent — it is handed the
  gate's legal answers, so it makes a constrained choice rather than inferring yes/no.
  **While the tree has open nodes it outranks the generic SURFACE and ACK_CONCERN detours**
  — a detour there pushes the pending gate a turn late and desyncs the tree from the
  conversation (found by `legacy/tools/stress`). Brands without a graph keep `Product.followups`.
  **Trees are per (brand, ROLE)**: every file in `fixtures/jnj/query_graphs/` declares its
  own `product_id` + `roles`; `load_query_graphs()` scans the folder and
  `Product.graph_for_role(role)` selects by the calling rep's role. Adding a tree is dropping
  in a file. The tree NODE is the position (`qg_node`), never a queue item: an unread answer
  RE-ASKS it (bounded by `_MAX_NODE_ASKS`), and after the bound it moves on recording NOTHING
  — a skipped question is recoverable, a fabricated answer in a clinical log is not.
  **Nothing may spend a turn ahead of an open tree question** — every detour shifts the rep's
  later answers onto the wrong gate. So: the phraser renders the FIXED topic (`fixed_topic`,
  never picks from the pool); §4a's proposed fact rides the question as `BotAction.context_fact`
  instead of taking a SURFACE turn; cross-visit continuity rides it the same way
  (`session.continuity_context`), one piece of context per question, §4a first. Declined
  off-domain turns are excluded from the phraser's "discussed" context (else the next turn
  acknowledged "lunch tomorrow is on the calendar").
  **Interruptions keep the question** (`_attach_tree_question`: DECLINE / RECAP / clarify /
  AE_ACK re-carry the pending node without spending an ask) and a yes/no gate that exhausts
  its asks STOPS the walk — never follow the `likely` branch on no answer.
  **Corrections** (`_is_correction`: an explicit `intent=correction` is trusted; `revises_earlier`
  alone counts only WITHOUT a `gate_answer`) undo the last recorded answer (`qg_history`) and
  apply `revised_answer` when the correction states it — and SAY the revision back like a
  volunteered answer, so a misread one is heard. The rule is measured on what ends up in the
  record (`legacy/tools/correction_eval`, 19 cases: real corrections, look-alike answers, controls):
  1/95 wrong once the revision hint also NAMES THE CURRENT question's subject ("no, still
  waiting" to "has it happened?" then reads as an answer, not a revision of "it's booked");
  2-4/95 before that. The alternative "never a correction when a pending answer is present"
  (briefly committed) leaves 6-13/95 retracted answers in the record — real corrections carry
  a stray pending answer ~20% of the time. A "revision" to the answer ALREADY recorded is a normal turn
  (`_drop_no_op_revision`); a `gate_answer` is cleared when no yes/no question is pending (it
  blocked a real correction); a correction with nothing to undo re-carries the pending question.
  **Answers given AHEAD** ("there's a patient AND he's going ahead"): the classifier sees the
  questions `_AHEAD_DEPTH`=3 answers deep on every branch (`ahead_hint`) and returns
  `ahead_answers` as `id=answer | quote`. `usable_ahead` keeps one only if the quote is in the
  reply, its words are not already another answer's evidence (`gate_quote`; shared words only
  for a YES gate and the open question it leads to), and no accepted answer excludes its
  branch. An OPEN question's answer claims the whole reply (the model mis-quotes which words
  answer an open question), and at IDENTIFY a quote covering the whole opener is who they
  saw, not an answer. When the PENDING gate went unanswered, nothing that exists only behind
  one of its answers is banked (`QueryGraph.depends_on`). Kept answers are banked (`qg_known`),
  recorded when the walk reaches them
  (`_drain_known` → `_record_answer`, the single recording path) and SAID BACK so a misreading
  is audible and correctable. The tree gives the SPOKEN form per gate answer (`say`: "the
  script's in"); with it the say-back is a ready line (`BotAction.confirmed_line`, "Got it —
  the script's in.") prefixed to the SAME pre-phrased question a plain turn reuses, so
  say-back turns stay on the fast path. Without `say` the model words it (`confirmed`, a fresh
  phrasing call; `nbq validate` warns). Prompt rules alone
  invented answers on 1/3 of held-out runs; with the evidence check ~1-3/144 (`ahead_eval`),
  at the price of misses (~25%: the rep is asked once more). Two gates may share one reply
  only when the second answer follows an explicit CONJUNCTION (`_new_clause`) and the gate's
  quoted evidence has words of its own (`_own_words`): "there's a patient, AND he's going
  ahead" yes; "a patient he's thinking about", "Yes, he's got someone in mind" and "He's
  decided, he's going ahead" no — each of those was recorded as a second answer live (rounds
  10-11). A comma alone was tried and reverted; a comma AFTER the conjunction (". Also, patient side is fine") or a quote that begins with it ("Plus no, that side is clear") still counts - the reps joiners the stress sim uses. An open question's answer still claims the
  whole reply. Known limit: a reply entirely about
  later questions can still be read as answering the pending gate; and ANY on-topic reply
  counts as answering an open question (elaborating the barrier "answers" how it is addressed).
  **Signals / transitions (the tree's own jump mechanism, implemented after the domain team's
  first live feedback, 2026-09-17)**: a node's `transitions` name the state changes a rep may
  volunteer there (`signals`, written as the bot says them back); the classifier is offered only
  those (`signal_hint`) and returns `signal`; `_apply_jump` moves the walk to the target, the
  stage follows, banked ahead answers are dropped and the jump is said back. It applies on an
  AE / decline / recap turn too (`_attach_tree_question`). `patients_on_treatment` takes first
  contact straight to monitoring — before it, "3 active patients on INLEXZO" was walked through
  "has he decided to prescribe?". **IDENTIFY checks the HCP by name** once (`_mentions_person`,
  fuzzy on first or last name; `confirm_hcp` phrasing) when the reply only names an account,
  and a decline at the ready-check ("not at the moment") is a `postpone` sign-off, not a
  debrief. An `affirm` answers an open question ("yes he is aware"). Discovery TOPICS may share
  the gate's evidence and the whole topic chain is offered ahead (`ahead_with_topics`); the
  immediate next OPEN question may take part of an open reply that says more than one thing.
  The domain team's three calls are regression scripts: `docs/postcall/nbq/scripts/domain_*.txt`.
  **Which answers may be taken in passing is TREE config, not a word-rule**: a node's
  `volunteerable` lists the answers that may come from a hint (the prescribing decision:
  `["yes"]` — "and he's going ahead" is taken, a "no" is always asked, because every
  inferred answer seen live was a "no" read into "interested but..."); `ask_always` blocks
  all of them. An OPEN question may say what counts as having answered it (`answered`, the
  domain team's words): without it the classifier is told a yes/no in other words is not an
  answer — right for "what's the barrier?", wrong for "any upcoming patients?" ("no new
  patient opportunities" closes it; round 18, ahead_eval 1/3 → 5/5). It is an ADDITION to
  the strict rule, one inclusion in the tree's words — as a replacement gloss it made the
  model mark neighbouring questions answered (A/B: h2_one_guy 5/5 → 0/5). `signal_hints` carries
  classifier-only wording for a signal, kept out of the spoken form. nbq's stage check reads the stage the bot reports each turn (a jump records
  no answer). Don't add heuristics to the ahead/clause rules — every one traded a case for
  another; change the tree config or the classifier prompt, and measure.
  **Why my own rounds missed all eight** (the user asked): the test language was mine —
  scripts written from the tree outward, HCP named in every opener, stages set with `@stage`
  instead of the rep saying where things stand, known limits documented in prose. So: the
  scripts now include a set written the way reps talk (39 scripts), a documented limit is an
  `@xfail` scenario in the suite (visible every round; `asks=NODE` asserts a question was
  asked rather than inferred), and the stress sim has a "how reps talk" layer (account-only
  openers + answering the HCP check, a `postpone` journey, `on_treatment_*` journeys that
  state the situation at first contact via `@signal` steps, bare affirmations to topics,
  varied joiners). Build scenarios from the domain team's own words first.
  **Safety detection reads the REP's words only** (write-back `detect_adverse_event` and the
  extractor rule) — the bot's own "(like side effects, cost...)" raised false safety reports.
  `read` in the turn response is what the classifier read (diagnosis only).
- **IDENTIFY → product-driven debrief** — IDENTIFY confirms the **HCP + account FIRST** (the
  identity question; never name a product/brand there). The **product is NOT asked — it's
  derived SILENTLY from the graph** (`store.products_for_hcp` matches HCP `disease_group` →
  `Product`; we already know it, so no "is this INLEXZO?" step), then loads the **debrief
  queue**: cross-visit CONTINUITY (last call's commitments/objections, via
  `surfacer.continuity_followups`) + the product's PREDEFINED topics (`Product.followups` — the
  per-brand query graph in `data/jnj.py`; e.g. INLEXZO → insertion procedures, Tremfya →
  step-edit/injection-training). CAPTURE walks the queue, rendered as DEBRIEF prompts ("did this
  come up?"), never the raw clinical question.
  **Coverage is a HYBRID LLM judgment, never hard-coded skip rules**: on-path the phraser sees
  the open pool + what's discussed and picks the next genuinely-open topic (skip covered,
  re-ask per-patient); off-path §4a prunes covered topics from the queue.
- **Latency — classifier OFF the blocking path (speculation)**: every turn, the API phrases
  candidate replies IN PARALLEL with the real classifier and reuses one when the real route
  matches (`_actions_match`): the LLM-FREE phase-default action (`process_turn(...,
  speculative=True)`), every outcome of a pending gate (`gate_candidates`), and two CONTROL
  guesses phrased with `assume_intent` — the wrap-up offer and a clarification (10% + 7% of
  stress turns). At IDENTIFY the extra guess is the tree's first question: the speculative
  pass may READ the store (`_products_for_hcp`), it only never writes. Measured on stress
  (36 calls, noise + answers ahead): hit rate 47% → 74%, opener turns 0/36 → 36/36 reused,
  wall p50 1,669 → 1,175 ms, ~4 candidates/turn (tokens, not wall-clock). Divergence safely
  re-phrases; falls back to the sync path on any error; phrasing degrades to the instant
  PassthroughPhraser if the live model stalls. `OPENAI_SERVICE_TIER_HOT=priority` puts only
  the two hot roles on OpenAI priority processing (same model/outputs).
- **Three slow/background lanes (all OFF the latency path)** — in `session.py`:
  1. **§4a in-call reasoning** (`reasoner`, INCALL): continuous propose/dispose between
     turns, consumed opportunistically — surfaces relevant barriers AND judges product-checklist
     coverage (`covered_topics`, common-sense/per-patient) to prune the debrief queue off-path.
  2. **Rolling extraction** (`extractor`, EXTRACT): every N turns re-extracts the
     transcript in the background and folds it (monotonically) into `slot_state` +
     `covered_agenda_ids`, keeping the agenda thread authoritative mid-call. Runs DURING the
     call → fast model (gpt-4.1-mini).
  3. **End-of-call writeback** (`end_call`, `writeback_extractor`, WRITEBACK role): post-call
     authoritative commit → store → regenerate agenda → snapshot. No latency constraint →
     gpt-5. Split from the in-call EXTRACT lane so each is sized to its own budget.
- **In-memory GraphRAG** — `store.py` (networkx DiGraph + O(1) dicts), per-rep stores
  served by `warming.py` `GraphWarmer` (LRU+TTL, lazy fallback). `data/jnj.py` builds the
  synthetic J&J dataset (accounts/HCPs/reps/barriers/insights).
- **Composition root** — `container.py` (`build_system`) wires everything from `Settings`;
  every component is behind an ABC + registry (pluggable, provider-agnostic).

## Key modules
`dialogue_manager.py` (phase×intent routing) · `turn_classifier.py` (LLM comprehension →
intent) · `surfacer.py` (entity-triggered barriers/insights, product/continuity lookups) ·
`phraser.py` (instant PassthroughPhraser — also the speculation/stall fallback) ·
`compliance.py` (AE detection + output guard) · `incall_reasoner.py` (§4a + coverage) ·
`session.py` (lifecycle + slow lanes + enrichment) · `store.py` · `warming.py` ·
`query_graph.py` (stage-gated product tree) · `agenda*` · `extractor*` · `models.py` (pydantic v2; `Phase`, `INTENTS`, `BotAction`) ·
`config.py` · `data/jnj.py` (brands + per-product query graph) · `apps/` (api — LLM phrasing +
parallel speculation; qa_cli — `_bot_prompt`; qa_suite, live_demo, forensics).

## Conversation-quality invariants (don't regress — see auto-memory)
- **Bot initiates** the call and greets the rep **by name** (from the warmed graph).
- Opener order: greet → **confirm HCP + account FIRST** (the identity question; never name a
  product/brand there) → **product derived SILENTLY from the graph** (not asked/confirmed) →
  product-specific debrief. Never inject the product/barrier agenda question into the opener.
- **Short replies are read IN CONTEXT** (the bot's last line): a "no" answering "any barriers?"
  is *"no barriers"* (`provide_info`, keep walking the checklist), NOT `decline_more`/wrap.
  `decline_more`→wrap only when declining an open "anything else?".
- An in-call **commitment** ("I'll send the dossier") is opened as a commitment, **never a
  barrier** — even when it names prior-auth/formulary (`_COMMIT_TRIGGER` guards `enrich_from_utterance`).
- Post-wrap empty turns ("no"/"yes") terminate with a brief `WRAP_UP(final=True)` sign-off —
  never loop "Anything else to log?".
- SURFACE must bridge from the rep's line AND name the specific barrier.
- Concern turns ENGAGE the concern (ACK_CONCERN); don't surface an unrelated note.
- A forward commitment is logged (ACKNOWLEDGE), not probed.
- Concrete facts ("I left N samples") are acknowledged that turn, never overridden.
- Off-domain (traffic/car/lunch) is politely DECLINED + steered back (`_OFFDOMAIN_RE`
  backstop catches what the classifier misses).
- AE_ACK / ACK_CONCERN vary phrasing; ACK_CONCERN offers to route, never fabricates
  pharma specifics or generates clinical content.
- An HCP "side-effect profile concern" is NOT a patient AE conversationally, but the
  regex backstop still routes it to the safety queue (fail-open; a human triages).

## Performance reality (measure, don't assume)
- The nano classifier (~0.9–1.0 s) is the dominant on-path cost. It's **no longer in front of
  phrasing**: the API phrases the LLM-free phase-default IN PARALLEL with it (speculation) and
  reuses that when the real route matches. **Wall-clock ≈ 0.9 s on common CAPTURE turns**;
  divergent turns (control intents / SURFACE / recall) re-phrase at ~1.5–1.7 s. Wall-clock is
  **noisy run-to-run** (the nano call itself varies ~0.9–1.2 s) — don't over-read one run.
- The QA suite's per-turn `first-token | full` numbers are **phrasing only** (~0.5 s / ~0.8 s
  p50) — they exclude the classifier; for true latency measure **wall-clock** request→reply.
- §4a in-call reasoning + rolling extraction are **off** the path (inter-turn gap). Agenda gen
  (gpt-5, ~50–110 s) and end-of-call writeback (gpt-5) are off the hot path (one-time / post-call).
- **Not yet built:** the voice loop (ASR / endpointing / TTS) — the one real gap. Realistic
  end-to-end time-to-first-audio ~1.5–2.5 s. Remaining on-path win: extend speculation to more
  divergent turns. See `docs/legacy/SOLUTION_DESIGN.md` §6.

## Testing
`pytest` (488 tests, offline/mock — incl. `tests/legacy/test_api.py`). For
conversation quality, run `qa_suite` scenarios 0–19 (OS/IS reps × brands × themes ×
barrier/clean) and judge: contextual_relevance, naturalness, off_domain, adverse_event,
barrier_surfacing, access_engagement, samples_ack, no_repeat, response_time (flag non-first
turn full > 2000 ms). Latest realistic run (§4a + rolling active): 20/20.

**`legacy/tools/stress.py`** is the harness for the INLEXZO/OS query graph and is the one to run
after touching routing, the classifier prompt or the tree. It generates calls instead of
replaying scripts: a **phrase bank** of natural variants per (node, answer) so the
classifier must read meaning, a **responsive `RepSim`** that answers the node the bot
ACTUALLY asked (`qg_asked` from the turn response) — repeating its answer when re-asked,
sometimes answering the NEXT question in the same breath (`--ahead`) and sometimes correcting
itself — and **injected noise** (off-domain, questions, confusion, filler) that must not
advance the tree. Every call (stress AND `nbq run`) also gets the behavioural checks in
`apps/flow_checks.py` — what a person reading the transcript would object to (contradicted
branch, dropped question after an interruption, restart menus, declined chatter logged,
expected answers, re-asking a recorded or volunteered answer). **Each check has a unit test
proving it FAILS on the defect** (`tests/unit/test_flow_checks.py`): the older harness passed
calls with six defects because its checks counted state and could not fail on them. It asserts stage reached,
answers recorded, no repeats, off-domain declined, AE routed, no id leaks — and reports
wall-clock + speculation hit rate. `--until-converged` repeats with fresh paraphrases until
pass rate and p50 stop moving.
