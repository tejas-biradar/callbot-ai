# Domain flow requests (2026-09-29): barriers up front, an open question, 3-5 follow-ups, natural wording

Status: design, revision 1, for independent review before building. Branch `feat/domain-flow` (from main b032bd4).

## 1. The requests (domain team)

1. ~~Faster start~~ - the domain team withdrew it.
2. **Barriers up front**: as soon as the rep confirms the account, bring up what is on file, e.g. "Last time you logged
   the Blue Cross prior authorization pending for the first two patients. Any update?"
3. **Then an open question**: "Anything else from the discussion with Dr. Marsh?"
4. **The bot picks the next 3-5 questions** based on the rep's answer and skips anything already covered.
5. **Each question worded naturally**, not from a fixed script.

## 2. What exists and what changes

| request | today | change |
|---|---|---|
| 2 | a bound account barrier is raised right before the close (`policy._account_barrier`, called after the branch walk) | raised right after the identity is confirmed, before `opener_broad`; position is a setting (`DEBRIEF_BARRIER_POSITION=start|end`, default `start`) |
| 2 wording | own call note: "Before we wrap up - in September you logged ..."; other sources: "Before we wrap up, one item on the account's file: ..." | own call note, and it is the rep's latest note on this account: "Last time you logged {barrier}. Any update?"; own but older: "In {month} you logged {barrier}. Any update?"; other sources: "Before we start, the account's file has {barrier}. Any update on that?"; doctor-level: "... from {dr}?" |
| 3 | `opener_broad`: five wordings about treatment paradigm, barriers and patients | when a barrier was raised (`answered:account_barrier_1`), the open question is "Anything else from the discussion with {dr}?" (and variants); otherwise the existing wordings. `opener_broad` becomes `ask_always` so words said in the barrier answer never "take" it |
| 4 | the walk asks every open question of the branches that apply, skipping what the memory takes; typically 5-9 branch questions | a cap, `DEBRIEF_MAX_FOLLOWUPS` (default 5): after N branch questions ASKED (taken ones do not count; event follow-ups, re-asks, clarifications and the catch-all sweep do not count), the walk goes to the sweep and the close. Order stays the domain's (the tree order is their priority). What the cap left out is logged ("not asked: question limit") |
| 5 | every line is a tree wording chosen by conditions; the only generated speech is the "Noted - ..." restatement | the tree still decides WHICH question and its wording tier; a model REPHRASES the question part to fit the conversation; a check accepts it or the tree wording is used (section 3). Setting `DEBRIEF_NATURAL_WORDING` (default OFF until measured) |

**Where a barrier comes from.** A barrier may come from any source attached to the account: the rep's own call note, another rep, an account manager, the reimbursement team, or the **backend detection engine** that detects barriers and logs them against the account (`source: detection engine`, `logged_by: ""`). Only the rep's OWN call note is ever "you logged" (user ruling, again 2026-09-29); every other source is "the account's file has ...".

"Last time" (request 2) needs a basis: the barrier was logged by this rep (`logged_by` + `source: rep call note`) and
nothing later is on file for this rep at this doctor (the visit file's last call by this rep is not after the barrier's
date). Otherwise the dated form. A new condition `barrier:1_last` carries it.

The answer to the up-front barrier may already carry the whole visit ("still pending, and she's got two new
patients"). It is read like any reply: patients mentioned are placed (mid-call placement), volunteered answers are
routed, and the open question that follows is still asked ("Anything else ...") and read as the opener.

## 3. Natural wording (request 5) - the risky part

Measured on 2026-09-19: letting the small model pick or compose question wording made false claims about the call more
frequent (31-38% vs 28% off-scenario), and half of all failures were the question, not its wording. The design keeps
the question choice in the tree and bounds the rewrite:

1. Only BRANCH questions are rephrased. Never: the ready check, identity, the opener, safety follow-ups (adverse event,
   product quality, identifiers), the close, account barriers, re-asks, clarifications.
2. `Comprehender.phrase(convo_tail, question, asks_for)` (speaker model): "Say this question the way a colleague on the
   call would, given the last few lines. Same ask, one question, at most 25 words. Refer only to what the rep said in
   this call. Add no fact, no product claim, no patient detail."
3. `Comprehender._phrase_ok(original, rephrased, convo)` (reader model, own schema, labels not yes/no): first what the
   rephrased question assumes that neither the original nor the rep's words support, then whether it asks for the same
   thing, then `OK` / `NOT_OK`. Plus the compliance guard. Any failure -> the tree wording.
4. The rephrased text is what the rep hears; the readings are still given the tree's canonical question, so reading
   quality is unchanged.
5. Latency: adds the phrase call and the check in series on branch turns (~1.5-2.5 s on MiniMax, ~1-1.5 s expected on
   OpenAI). Mitigation to evaluate after correctness: start the phrasing for the hear-ahead guess.

Decision rule: turn it on by default only if (a) the grounding gate's false-claim rate with it ON is not worse than OFF
on the same positions, (b) the naturalness judge prefers it, and (c) the turn latency cost is acceptable. Otherwise it
stays off and the domain team gets the numbers.

## 4. What must not change

- With `DEBRIEF_BARRIER_POSITION=end`, `DEBRIEF_MAX_FOLLOWUPS=0` (no cap) and natural wording off, every scripted call
  replays exactly as on main (proved with the recording stand-in: identical decisions and prompts).
- The script gate is reported with the cap off (agreement unchanged) and with the cap on (it will drop by design: the
  scripts ask more than 5 questions).
- Safety lines, identity, the close and the recap are never rephrased.

## 5. Tests and convergence

- Unit: barrier position start/end; wordings per condition (`last`, dated, file, doctor-level); `opener_broad` wording
  after a barrier and never taken; the cap (counts asked branch questions only, logs what it left out, never cuts an
  event follow-up or the sweep); rephrase accepted / rejected / never applied to protected nodes; equivalence with all
  settings off.
- Live (`postcall/tools/barrier_check`, updated for the up-front position; new scenarios: the barrier answer that carries the
  visit, a long visit that hits the cap, a rep who says "no, that's it" to the open question), two consecutive clean runs.
- Natural wording: `grounding_eval` ON vs OFF on the same positions; a naturalness comparison with the judge; latency
  from the live runs. Reported whether or not it is turned on.

## 6. Revision 2: after the independent review (2026-09-29) - what is built

The review's verdict was "build with changes"; all findings accepted. What is built, replacing sections 2-3 where they
differ:

| # | finding | built |
|---|---|---|
| 1 | a reply before the opener was not fully read (no said-facts, routing, mid-call placement): "still pending, and she's got two new patients" lost the patients | "walking" = the identity is settled (confirmed or taken as provided), not "the opener was asked"; the opener's placement merges with patients already placed |
| 2 | "Any update?" answered with the visit was re-asked or written as "no update" | up front, a reply that states no status is never `unread_means`: the barrier is DEFERRED and comes back once before the close (where "no update" can then apply) |
| 3 | a status given early could not be revised later | before the close, a barrier answered up front is heard again against the rest of the call; a later stated status replaces the early one and is said back |
| 4, 5, 11 | "Last time you logged" twice in a row; the doctor's own open items ignored; two barriers up front read as an audit | up-front candidates: the doctor's open barrier items from the last visit (visit file) first, then account barriers; ONE up front, a second at the end; the counts are not read back before "Anything else"; an item said up front is not said again at its branch question |
| 6 | "last time" rested on absence of data | "Last time you logged" only for a visit-file item from THIS rep's latest call on this doctor (`item.call == file.from_call`, `item.rep_id == rep`); account barriers are never "last time": dated if the rep's own note, else "the account's file has ..." |
| 7 | detection-engine records spoken as fact; free-text source | `source` is a fixed set (unknown = not spoken); detection records carry `confidence` / `reviewed` and are spoken only when reviewed or above `DEBRIEF_DETECTION_MIN_CONFIDENCE`, as a QUESTION ("The account's file flags a possible ... - is that an issue there?"); `say` checked for patient identifiers at load |
| 8 | the cap truncated instead of choosing | the budget is tree config (`budget.max_followups`, default 5; setting overrides); within it the walk proposes the domain's level-1 questions first, then level 2 in tree order; identity sub-flows, other-physician flows, event follow-ups, re-asks, clarifications and the catch-all sweeps are exempt; what is cut is logged |
| 9, 10 | natural wording repeats the measured failure mode, +1.5-2.5 s per turn, a cheaper path untried | NOT built this round. Next: the domain team's list of lines that sound robotic -> more conditioned tree wordings and bridges -> a blind A/B; a bounded rephraser only if that falls short |
| 12, 13 | opener wording | "Anything else from the discussion with {dr}, like patients or how INLEXZO fits in the practice?" after a barrier (keeps a patient cue); `opener_broad` is `ask_always` so barrier words are never filed under it |
| 14 | equivalence did not cover the new flow | equivalence with the new settings off, plus live scenarios with barriers bound, including the domain regression calls |

## 7. Validation (2026-09-30)

- `pytest`: all pass, including 20 unit tests for this flow (`tests/postcall/test_domain_flow.py`) and an HTTP test of two
  visits to one doctor: the open item logged on call 1 opens call 2 as "Last time you logged that ...".
- Scripted calls without barriers replay exactly as on main (281 dev scripts, a recording stand-in model: identical
  decisions; prompt differences traced to thread timing, identical on single-script re-runs).
- `postcall/tools/barrier_check`, 34 live scenarios on MiniMax-M3 in reps' wording, two consecutive runs: every scenario's behaviour
  right. Remaining flags: rate-limit errors (re-run, correct) and one naturalness verdict on the clarification line
  ("Sorry - I mean the Blue Cross prior authorization still pending ... Any news on that from this visit?"), which names
  the item the rep asked about - read as natural; listed for the domain team's review.
- Found and fixed on the way: a later bare mention overwrote a status given up front; "No, that's it" to an open question
  with a patient cue was read as "no candidate" and the next line built on it (the cue is gone; an empty patient
  picture is asked once, explicitly); the clarification named the item twice.

Open for the domain team: the draft wordings (the barrier lines, "Anything else from the discussion with Dr. X?", the
patient question, "Coming back to ..."); request 5 (natural wording) - their list of lines that sound robotic, e.g. the
existing say-back 'On whether the HCP is proceeding ..., I have what you said earlier. You said: "..."'.

## 8. The open question is not asked when the barrier's answer already told the visit (2026-10-01)

Reviewer note on a live call (export `7cb1c1`): to "Any update?" the rep answered *"it is still pending for one patient.
Doctor has identified a patient who is eligible for Inlexzo"*, and the bot said *"Noted - still open. Anything else from
the visit?"* - the reply was read right (the new patient was placed) but the open question asked for what had just been
said. Now, when the answer to the barrier raised UP FRONT also tells the visit - a patient not mentioned before and
placed (`about_patients` + placement), an event to follow up, or an answer to a later question (routing) - the open
question is TAKEN with those words (`record.taken`, logged "NOT ASKED - the rep had already answered ...") and the walk
goes on from what the reply placed: *"Noted - still open. For that case, is Doctor Marsh proceeding with INLEXZO,
delaying, not starting, or still undecided?"*. A reply that only gives the status still gets the open question. This
follows request 4 (skip what is already covered) and changes the order of request 3 only when the rep has moved on.

- The skip is decided from what the readings FOUND, never from the barrier's own words (`engine._tells_the_visit`), and
  only for the barrier asked up front (`DEBRIEF_BARRIER_POSITION=start`).
- The news is said back only when a restatement of the NEWS PART passes the faithfulness check (the status words, proved
  by the outcome reading's quote, are cut out first - `comprehend._without`), followed by "I'll note {label} on the
  account's file as {status}." (bridge `barrier_status_after_news`, draft). Restating the whole mixed reply merged the
  two ("Eligibility for Inlexzo is still pending for one patient") and passed the check 1 time in 3. Measured live
  (gpt-5.4-nano writer, gpt-5.4-mini check): the news-only restatement is accurate, but the check rejects harmless tense
  changes ("has identified" -> "identified") - 3 of 3 - so today the line is the plain status line and the next question
  ("for that case") shows the news was heard. A less literal faithfulness check is a separate, measured change.
- Found on the way, not changed: "still pending for one patient" of "the first two" was read `still_open` where the
  tree's own definition says `partly_resolved`; the barrier's pending patient was placed as decided / in execution (C).

## 9. The final sweep says back only what raised a challenge (2026-10-01)

Reviewer note (export `eaf060`): *'You said: "no they don't need any kind of support". Any other challenges or concerns to
note for this account?'* - "other" presented "no support needed" as a challenge. The memory reading counts "the rep said
there is none" as speaking to a question (right for most questions, wrong for a catch-all that builds on what was heard
with "Any OTHER ..."). Two changes: the sweep's `asks_for` says that words saying there is no problem do not speak to it;
and before the sweep builds on heard words, each heard passage gets a second look - the write-back's own "does this raise
a barrier" reading (`STATES_BARRIER_SYSTEM`, shared cache) - and only passages read as BARRIER are kept
(`Comprehender._challenges_in`, fail-safe: a failed reading keeps nothing). Nothing kept: the plain sweep question.
Replayed live on both reviewer calls: "no support needed" -> the plain sweep question; "they need day of support" ->
*"You mentioned they need day of support. Any other challenges or concerns to note for this account?"*.
