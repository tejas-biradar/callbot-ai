# Call-debrief bot: solution design (as built)

Status: 2026-09-27. This describes the debrief core that the product runs today (`DIALOGUE_CORE=debrief`,
`callbot/postcall/`). The older `docs/legacy/SOLUTION_DESIGN.md` describes the first ("legacy") core and is kept for reference.
Setup and the HTTP API: `README.md`. Plan for in-house models: `docs/postcall/SLM_PLAN.md`.

## 1. What the product does

After a visit, a pharmaceutical field rep (OS role, product INLEXZO) calls the bot and talks through the visit. The bot
greets the rep, confirms which doctor and account they saw, and walks a debrief: the doctor's patients and where each
stands, the decision to prescribe, scheduling, site and support, barriers, and anything else notable. It reads back a
recap, the rep confirms it, and the bot writes the call log.

What the rep should experience: a colleague who listens, does not ask what they already said, follows up on what is
still open from earlier visits, and never says something about the call that is not true. What the business needs: a
structured, compliant record (the domain team's Flow NBQ stage, barriers, adverse events routed to safety) from a
conversation, not a form.

## 2. Design principles

1. **The domain team's tree is the spine.** Every question the bot asks is the domain team's wording, stored as data
   in one file. The model never writes a question.
2. **State is what is known, not a position in a script.** The record holds what the rep said (with their words), the
   patients and their phases, what was taken as answered, and what is still open. The next question is computed from
   the record.
3. **The decision reads the conversation.** Before a question is asked, the bot checks what the rep already said
   anywhere in the call. Answered questions are not asked again; they are said back so a wrong reading can be corrected.
4. **Nothing is claimed without proof.** A reading that leads to speech or to the record must quote the rep's own
   words. Wordings that assume something are only used when the record confirms it.
5. **The rep's word wins** over the roster, the file from earlier visits and the account's records.
6. **Measure before changing.** Every reading and gate has an evaluation; a change that helps one gate and costs
   another is not a fix.

## 3. Architecture

```
 rep (voice client / /ui page / nbq CLI)
        │  HTTP: POST /calls, /calls/{id}/turn (JSON or SSE), /calls/{id}/end
        ▼
 apps/api.py ──► DebriefCall (service.py) ── one per call
                   │  roster lookup, safety routing, turn notes, write-back
                   ▼
                 DebriefEngine (engine.py)
                   fold ─► Comprehender.read   (small scoped readings, two parallel waves)
                        ─► VisitRecord          (record.py: what is known)
                   decide ─► policy.py          (tree proposes, memory decides)
                        ─► Comprehender.hear    (what the rep already said to a question)
                   say  ─► tree wordings + bridges (inventory.py) + short checked restatements
                   ▲
                   │ loaded once per process
                 DebriefTree (tree.py) ◄── fixtures/jnj/postcall/inlexzo_os_tree.json  (domain-authored)

 backend (store.py, per rep; account_barriers.py, per process)
   roster (reps, doctors, accounts) · visit state per (doctor, product) · Flow NBQ stage · documented account barriers
```

Models are set per role in `.env` and are provider-neutral (OpenAI, Azure, MiniMax, Google, Anthropic, mock):
the classifier reads replies, the memory model reads the conversation, the small model writes the short
restatements. Development runs on MiniMax-M3; validation on OpenAI gpt-5.4 / -mini / -nano.

## 4. The tree file

`fixtures/jnj/postcall/inlexzo_os_tree.json` is written from the domain team's material (their Flow NBQ document and
1,407 scripted calls) and reviewed by them. It holds everything the conversation needs:

| section | what it defines | today |
|---|---|---|
| `product_id`, `roles` | which product and rep role the tree is for | INLEXZO, OS |
| `phases` | where a patient can stand (being evaluated, eligible, decided, on treatment, discontinued) | 6 |
| `frame` | the questions every call can ask: ready check, identity, broad opener, safety follow-ups, account barriers, close | 21 |
| `branches` | groups of questions that apply when the record shows a situation (e.g. `has: M, lacks: B, C, U`) | 10 branches |
| nodes | each question: wordings, `level` (richness), `when` (which parent answers open it), `needs` (what it presumes), `builds_on` (what each wording assumes), `outcomes` (its closed answers) | 58 nodes, 166 wordings |
| `questions` | per question: what it `asks_for`, its `premise`, parts, clarifications, short forms | 31 |
| `events`, `moves` | what a reply can do or raise: adverse event, product issue, patient identifier, hold on, question back, correction, stop | 8 events, 8 moves |
| `facts` | things a rep may state that later wordings build on | 2 |
| `bridges` | the glue said around questions: acknowledgements, say-backs, pause, recap, sign-off | 26 |
| `persist`, `recap` | how the record maps to the Flow NBQ stage, and what the recap reads back | |

A call is a walk of this file over the record: the ready check, identity, the opener, then the branches that apply,
each question once in the domain's order (depth through `when`, breadth through siblings), then the close.
Engineering wordings awaiting domain approval are marked `draft` and are only a fallback.

## 5. How the tree file makes the solution scale

Most of what changes between products, roles and markets lives in the tree, not in code:

| change | what is edited | code change |
|---|---|---|
| a new question | a node in the right branch, its wordings, its `asks_for` | none |
| a follow-up that depends on an answer | a child node with `when: [outcome]` | none |
| a question that must not be asked in some situation | its `needs` / `builds_on` conditions | none |
| a new answer category (e.g. "delaying") | the node's `outcomes`; the readings are generated from these definitions | none |
| a richer or thinner debrief | node `level` against the `richness` setting | none |
| a new product or rep role | a new tree file with its own `product_id` and `roles` | none in the engine; roster data and a store mapping |
| a new wording, or a domain correction to one | the wording in the file | none |
| account follow-ups (documented barriers) | two slot nodes with wordings and outcomes; barrier records are data | done once (this release) |

Why this holds:

- **The readings are generated from the tree.** A question's `asks_for`, `outcomes` and `premise` are the text the
  models are shown, so a new question or outcome is new definition text, not a new prompt. The in-house model plan
  keeps this property: tree labels are model inputs, not fixed outputs.
- **Conditions are checked, not trusted.** A wording that assumes "staff training was mentioned" carries
  `needs: said:staff_training`; the engine only says it when the record confirms it. Growing the tree does not grow
  the rate of false claims.
- **Authoring is tested.** Unit tests check that every condition names something that exists and that every question
  has a wording that can always be said; `apps/nbq validate`, `postcall/tools/wording_audit` and the replay gate check a tree
  against the domain's own scripts.
- **One engine, many trees.** Trees are selected by product and role; the per-role query graphs follow the same rule
  (`fixtures/jnj/query_graphs/`).

What still needs engineering for a new product: the roster data and store mapping, the domain's scripted calls to
measure against, and, for a genuinely new kind of behaviour (not a new question), code. A second tree has not been
built yet; until one is, "no code" for a new product is the design intent, not a measured fact.

## 6. One turn

1. **Read the reply.** Several small readings, each answering one narrow question, run in two parallel waves: events
   (adverse event, identifier, hold on), what the reply did (answered, said more, corrected, asked back, stopped), the
   question's own reading (its outcome, the patients placed, the identity), routing of volunteered content, and the
   facts stated. Second looks check a skip, an event or a placement before it is acted on.
2. **Fold into the record.** The rep's words are filed under the question they answer (or under `unscripted`).
3. **Decide.** The tree proposes its open questions in order; for each, the memory reads the conversation: already
   answered (taken, said back), premise ruled out (dropped, said back), partly given (only the missing part is asked),
   or asked.
4. **Say.** The line is the tree's wording, preceded by what must be said back. The only generated speech is a short
   restatement, checked for faithfulness before it is used.

The rep's reply to a question is also read for what it does besides answering: a hold on pauses the call, a question
back is answered from the tree's clarification, a correction lands on the question it corrects.

## 7. Memory

- **Within a call:** the conversation itself (`record.convo`) and what was heard per question (`record.heard`).
- **Across calls with the same doctor:** a state-of-play document per (doctor, product): counts, where each patient
  stands, answers per question, open items, the stage. It is an expectation, never an answer: a question with an
  answer on file is still asked, as a confirmation; only open items and counts are read back, never an old answer.
- **Across the account:** documented barriers (a pending prior authorization, no buy-and-bill, credentialing), from
  any source attached to the account, including the doctor's own open items from the last visit and a backend detection engine. The bot raises one right after the rep confirms the account (docs/postcall/DOMAIN_FLOW.md), then asks 'Anything else from the discussion with Dr. X?' and at most five follow-ups; the rep's update
  is written back to the account's record, and "no update" becomes a next-visit topic (merged 2026-09-27, MR !9). Design and rules:
  `docs/ACCOUNT_BARRIERS.md`.

Every fact carries its provenance (words, date, rep, call). Another rep's words are never "you logged"; old facts are
not spoken after a configured age.

## 8. Safety and compliance

- **Adverse events** are read on every reply and routed to the safety queue on the turn they are heard; a fail-open
  backstop routes anything that looks like one for a person to triage.
- **Patient identifiers** are never stored: the reading drops the words from the memory and the log, and a second,
  independent check guards anything durable.
- **Output guard:** generated restatements pass the compliance guard and a faithfulness check; failing either, the
  rep's own words or a plain line are used.
- **Records not cleared for sales** (reimbursement-team barriers, clinical preferences) are never spoken or returned
  to a rep.

## 9. Latency

A turn's time is mostly the readings (about 80%). Measured on OpenAI (gpt-5.4-mini readers, 2026-09-21): a warm-up at
start-up removed a 30 s first turn; starting the memory reading once the first wave knows the branch brought the p90
turn from 4.3 s to 3.8 s. Further gains are in the in-house model plan (`docs/postcall/SLM_PLAN.md`): the classification
readings on local encoders in milliseconds, the judgement readings on one small fine-tuned model. The voice loop
(speech recognition, end-pointing, speech synthesis) is not built yet; realistic time to first audio is 1.5-2.5 s.

## 10. Quality: how the bot is judged

| gate | what it measures |
|---|---|
| script gate (`postcall/tools/replay_eval`) | next-question agreement with the domain's own scripts, dev and held-out |
| off-script gates (`deviation_eval`, `deviation_random`) | hand-written and model-written deviations at random points |
| grounding gate (`grounding_eval`) | false claims about the call in the bot's own lines |
| live judge (`live_judge_eval`) | a large model writes scenarios and plays the rep; bot lines judged for false claims and re-asks; a sealed set is reported only |
| per-reading evals (`answers_eval`, `filing_eval`, `outcome_eval`, `identity_eval`, ...) | one reading at a time, on domain truth |
| account barriers (`barrier_check`, `barrier_wording_eval`) | 27 live scenarios in reps' wording; the barrier line judged in context |
| domain reviews | the domain team's own calls, read by a person; each round's findings are fixed as classes and kept as regression scripts |

Numbers are dated in `CLAUDE.md`. Two rules that keep them honest: a run with any failed model call is invalid, and a
cached reading belongs to the model that made it.

## 11. Deployment and configuration

All configuration is in `.env` (models and providers per role, API host and port, feature switches such as
`DEBRIEF_ACCOUNT_BARRIERS`). The service is `python -m callbot.apps.api`; `/ui` is a validation page for the domain
team; the `nbq` CLI is a thin client of the same API. The backend is pluggable (in-memory with file snapshot, SQLite,
Postgres) behind one state document.

## 12. Known limits and next steps

- **Voice loop** not built (the main gap for field use).
- **No authentication** on the API; between-visit memory is per process unless a SQL backend is configured.
- **A terse opener** ("One on INLEXZO, fine.") is sometimes read as the rep wanting to stop; to fix on its own.
- **The general re-ask line** ("Coming back to my question - ...") reads stiffly; to soften for every question.
- **A second tree** (another product or role) to show the scaling claim in section 5 on evidence.
- **In-house models** (`docs/postcall/SLM_PLAN.md`): five classifiers and one small LLM, judged on a gold set labelled by the
  domain team.
