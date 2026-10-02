# Known account barriers in the debrief

Status: design, revision 2 (2026-09-26), after an independent review (section 10). Branch `feat/account-barriers`.

## 1. The requirement

An account often already has a barrier documented: a prior authorization pending with a payer, no buy-and-bill process
at the surgery center, cystoscopy slots booked out, staff not trained. When a rep confirms a visit to a doctor at that
account, the bot brings the barrier up if it has not already come up in this call, for two reasons:

- the rep may have news on it (resolved, partly, still stuck), which the account's record needs;
- if there is no update, it becomes a topic for the rep's next visit.

## 2. What exists today

- A per-(HCP, product) file left by the last debrief call on the same doctor (`record.OnFile`), whose open items are said
  before the tree question they were recorded under. It only covers what an earlier debrief on the SAME doctor logged.
- The legacy `Account.barriers: list[str]` (free text, no status, date, source or spoken form). The debrief never reads it.
- One urologist on the INLEXZO/OS roster (`hcp_uro_fulton`).

## 3. Data

**Synthetic accounts and doctors** (`fixtures/jnj/accounts/inlexzo_os_accounts.json`, loaded by `data/jnj.py`): 12 US
urology accounts (group practices, surgery centers, an academic center, community hospitals, a VA medical center; real
city/state pairs, invented names), 28 urologists aligned to OS reps `os_001`-`os_003` (one shared by two reps), INLEXZO
added to those reps. `acct_uro` / Dr. Fulton (the domain regression scripts) are untouched and carry no barrier.

**Documented barriers** live in ONE process-wide repository (`callbot/account_barriers.py`, `BarrierRepository`), not
in the per-rep stores: an account's barrier is the same for every rep, so it must not depend on which rep's store was
warmed. It has its own lock, is seeded from the fixture and persists every update to `DEBRIEF_BARRIER_STATE` (a JSON file
of status and history per barrier). Record fields:

| field | meaning |
|---|---|
| `id`, `account_id`, `product_id` | the barrier is about one product at one account |
| `hcp_id` | '' = the whole account; else the one doctor it concerns |
| `category` | prior_auth, coverage, formulary, buy_and_bill, site_of_care, capacity, staff_training, patient_cost, contracting, clinical_preference |
| `documented` | the CRM text - never spoken |
| `say` | the only spoken form: short, states the open problem ("the Blue Cross prior authorization still pending for the first two patients"), no pronoun that assumes a gender |
| `as_of`, `review_by` | logged date; the date after which the record may be out of date (a P&T meeting in November) |
| `logged_by`, `source` | rep id or ''; `rep call note` / `account manager` / `field reimbursement manager` |
| `status` | open, reported_resolved, resolved |
| `history` | {date, rep_id, call, outcome, words, next_visit} per debrief that raised it |

## 4. Which barriers a call raises

Loaded at the VISITED doctor's own roster lookup (never at the lookup of another physician the rep names - that path
also stops reloading the visit file, an existing defect). Raised only when the identity is confirmed, the match was not
rejected and the doctor not changed. Candidates:

- this product, this account, account-level or about this doctor;
- status `open`; `say` present;
- **speakable**: not `clinical_preference` and not from a field reimbursement manager until compliance rules (both are
  kept on the record and the log, never spoken);
- fresh: the last confirmation (`as_of` or the latest history entry that found it still open) within
  `DEBRIEF_BARRIER_DAYS` (180), and `review_by` not passed;
- not in cooldown: this rep did not answer on it within `DEBRIEF_BARRIER_COOLDOWN_DAYS` (14) - any answer, so a rep who
  just gave an update is not asked again at the next doctor of the same account; other reps still hear it;
- ordered: about this doctor first, then least recently raised, then newest.

At most `DEBRIEF_BARRIERS_PER_CALL` (default 1; the tree has two slots) are bound to the call. `DEBRIEF_ACCOUNT_BARRIERS`
(default off in code, on in `.env`) switches the whole feature.

## 5. How it is asked

**Fixed tree nodes, slots bound in the record.** The tree gains `account_barrier_1` and `account_barrier_2` (frame,
level 2). `record.account_barriers` binds slot 1/2 to a barrier: {id, say, mine, about_doctor, when}. Everything keyed by
node id (walk, asked/taken, the memory, reasks, recap, notes) works unchanged; the barrier's words reach the wording
through slots `{barrier_1}` / `{barrier_2}` and reach every reading through the question text (`tree.canonical` is given
the record's slots, so each barrier's memory reading names that barrier and has its own cache key).

**Where**: right before `close`, after the whole branch walk and its sweeps. Every branch then has had the whole debrief
to mention it, including the sweep ("any other challenges?"), and the domain's order is untouched. Not raised when the
rep wants to stop (that goes straight to close already).

**Wordings** (tree, draft), one open question, never a time claim, the doctor only when the barrier is about the doctor:

| condition | wording |
|---|---|
| any source other than this rep's own call note | "Before we wrap up, one item on the account's file: {barrier_1}. Any update on that from this visit?" |
| this rep's own call note, dated | "Before we wrap up - {barrier_1_when} you logged {barrier_1}. Any update on that from this visit?" ("in September") |
| this rep's own call note, no date | "Before we wrap up - on an earlier call you logged {barrier_1}. ..." |
| any of the above about the visited doctor | "... Any update on that from {dr}?" |

A barrier may come from a CRM note, an account manager, the reimbursement team or another rep, so it is an item on the
account's file; only this rep's own call note is "you logged" (user rulings, 2026-09-26), and it is dated because
"earlier you logged" was heard as "earlier in this call" (found by the naturalness reading). "Before we wrap up" signals
the shift: without it the question jumped from the doctor's clinical approach to a payer item (user review).
Conditions `barrier:1_mine` (this rep AND `source: rep call note`), `barrier:1_dated`, `barrier:1_doctor`. `clarify`
("which barrier?"): "I mean the item on the account's file: {barrier_1}." followed by the SHORT form ("Any update on the
prior authorization from this visit?"), which is also what the bot says when it comes back after a pause - never the
whole long line twice.

**Never built on a partial hearing.** A barrier is asked in full, or passed over only when the rep STATED where it
stands (the outcome reading proves it from their words; "no update" never counts from earlier words). Live, a "you
mentioned" say-back built on a partial reading told a rep "You mentioned the formulary review earlier" when they never
had - a false claim, the costliest error there is. The redundancy of asking a rep who touched on it is the price.

**The memory decides first** (`policy.decide`, unchanged). `asks_for`: any update on the barrier named in the question
from this visit. No premise (a premise "it is still open" would drop the question on "that got sorted" and lose the
resolution). `answered_by_outcome`: a stated outcome heard earlier is the answer, said back, not asked.

**Outcomes**: `resolved`, `partly_resolved`, `still_open`, `no_update` (did not come up, did not get to it, does not
know), `disputed` (the rep says it was never an issue).

**Said back on the next line** (bridges, draft), so a wrong reading is heard:
resolved "Good to hear - I'll update that on the account's file." (the same line whoever owns the record) · partly "Noted - partly sorted, I'll keep it open." ·
still open "Noted - still open." · no update "Okay - I'll keep it as a topic for your next visit." ·
disputed "Understood - I'll flag that for review." The rep's words are then marked as said back, so the close does not
repeat them.

**Recap**: "For your next visit: {say}." when the outcome is no_update.

## 6. Write-back (`DebriefCall.end`, after the call)

For each raised barrier: a history entry {date, rep, call, outcome, words, next_visit} (words dropped when they look like
a patient identifier). Status: `resolved` only when the rep who logged it reports it resolved, else `reported_resolved`
(for the owner to confirm); every other outcome leaves it open. One Interaction note per raised barrier, and a
`commitments` entry "Next visit: follow up on {say}" for no_update. `GET /accounts/{id}/barriers` returns the records
with status and history (the next-visit list). Barrier answers are not copied into the visit file.

New barriers raised during a debrief are NOT written to the account in this iteration (they stay in the visit file as
today): merging them onto existing records needs a matching step and a compliance review.

## 7. What does not change

The script gate and the off-script gates (no barriers are loaded in replay), the domain regression scripts (Dr. Fulton's
account has none), the tree walk up to close. Latency: loading is a dictionary read; the barrier's memory reading is
proposed like any question, so hear-ahead starts it; measured in the test run (section 8).

## 7a. Read by the pre-call prep too (2026-10-02)

The pre-call brief (`callbot/precall/`, [`docs/precall/PRECALL.md`](precall/PRECALL.md)) reads the same repository with
the same speak rules: open, speakable, fresh, past-review, "you logged" only for the rep's own call note, a detection
record as a possible issue, and never FRM or clinical-preference records. One difference: **no cooldown**. A brief says
where things stand even if this rep answered on the barrier last week. The prep **never writes** to the repository;
status updates stay the debrief's job. When the debrief runs in the same server, both use the one repository.

## 8. Tests

Unit (offline): repository filters (stale, review_by, resolved, cooldown, speakable, ordering, cap); the policy puts the
slot before close and never before the walk ends; nothing raised when unconfirmed / rejected / doctor changed / stopping;
wordings by attribution and level; the reading prompt names the barrier; hold on / sure keep it open; bridges per
outcome; recap line; write-back status rules and patient-identifier drop; persistence round trip; another physician's
lookup changes nothing.

Live (`postcall/tools/barrier_check.py`, real engine in-process, MiniMax readings), in the reps' own language: update given; already
said in the narrative (not asked, said back); mentioned without status; resolved; partly (one patient approved); "didn't
get to it"; "I don't know"; "we never had a PA issue there"; "talked to the billing lady, not the doc"; "what barrier?";
"hold on"; stop at the barrier; a different barrier in reply; AE in the reply; no barrier / stale / resolved / FRM-only
accounts; another rep's barrier; rejected match; another physician looked up; the shared doctor on the second rep; a
second call on the account after an update. Plus an LLM-played rep with a hidden truth about the barrier, judged on the
record. Converged = every scenario passes on two consecutive runs and the transcripts read right; then pytest, the
script gate and the live call check.

## 9. Decisions (taken 2026-09-26; each is a setting or a tree entry, so it can be changed without code)

| question | decision | why |
|---|---|---|
| where in the call | right before `close`, after every branch and sweep, opened with "Before we wrap up" | the rep has had the whole debrief to raise it; the domain's order is untouched |
| attribution | this rep's own call note: "in September you logged ..."; any other source: "one item on the account's file" | a barrier may come from any source attached to the account; never put someone else's record in the rep's mouth |
| per call | 1 (`DEBRIEF_BARRIERS_PER_CALL`, at most 2) | two items read from the file at wrap-up reads as an audit |
| a rep's "resolved" on another's record | stored `reported_resolved`; the rep hears "I'll update that on the account's file" | the owner confirms; the rep is not told they are not the owner |
| reimbursement-manager and clinical-preference records | not spoken (`NOT_SPOKEN_*` in `account_barriers.py`) | compliance risk until ruled otherwise |
| doctor not on the roster, account known | nothing raised | the account is then not certain |
| no update | a next-visit topic (recap line, `commitments`), then quiet for that rep for 14 days | surfaced once, not at every call |

The wordings and bridges stay marked draft for the domain team's review, like every engineering wording in the tree.

## 10. Independent review (2026-09-26) and what changed

| # | severity | finding | change |
|---|---|---|---|
| 1 | critical | instance ids `account_barrier#id` break silently (no asks_for, shared cache key, inventory slot patterns, silent NOT ASKED) | two fixed slot nodes, barrier text via slots and the reading prompt |
| 2 | critical | per-rep stores share mutable Account objects; who sees an update depends on process history | one process-wide repository with its own lock and persistence |
| 3 | critical | looking up another physician reloads the visit file (existing defect) and would load that doctor's barriers | load only on the visited doctor's lookup; gate on confirmed, unrejected |
| 4 | major | the policy and the say-back need new code | stated (sections 5, 8) |
| 5 | major | "last time", "with the doctor", two questions in one, gendered `say`, audit tone, clinical preference | open question, no time claim, doctor only for doctor-level, cap 1, clinical preference not spoken |
| 6 | major | outcome set incomplete; a premise would lose "resolved" | five outcomes, no premise, answered_by_outcome |
| 7 | major | a rep closing another team's record; reimbursement information to sales | reported_resolved; FRM records not spoken |
| 8 | major | staleness from creation, time-bound records, third barrier never raised, re-raised every call | last confirmation, review_by, least recently raised, cooldown |
| 9 | major | writing new barriers duplicates and pollutes | not written in this iteration |
| 10 | major | latency of a taken barrier is several serial calls | measured in the live run |
| 11 | major | test plan in our own words | reps' language, LLM-played rep, legacy suites |
| 12 | minor | over-built parts | follow-up node, resolver and write path cut |
| 13 | major | the next-visit half | commitments + `GET /accounts/{id}/barriers` |
| 14 | minor | fixture/write-back details | fixed |

Not taken: raising it before the final sweep. Before `close` puts it after the sweep on every branch (the review showed
one branch has a sweep mid-walk), and a barrier the rep raises in the sweep is then heard, not asked.

## 11. Validation (2026-09-27)

- `pytest`: all pass, including 35 barrier unit tests and 7 HTTP integration tests.
- The scripted flow is unchanged: the 281 dev scripts replayed through `main` and this branch with a recording stand-in
  model give identical next-question decisions (3,998), labels and prompts.
- `postcall/tools/barrier_check` (27 live scenarios in reps' wording, MiniMax-M3 readings, the barrier line judged in context):
  converged over two consecutive runs with no behaviour failure. Remaining failures were rate-limit errors (the
  behaviour was right) and one borderline reading ("still with Blue Cross as far as I know" read as no update; both
  readings keep the barrier open).
- `postcall/tools/barrier_wording_eval`: the chosen wording judged natural in 54 of 54 readings (18 real contexts x 3).
- Fixed on the way, each with a test: "Hang on" read as no update; "which barrier?" read as no update; the whole line
  said twice after an interruption; a partial hearing turned into "You mentioned ..." (a false claim); "no support
  needed" taken as a different barrier resolved; and domain review 7 - "oh I missed on that" logged as unread and
  passed over in silence.

## Appendix - reference: the fixture, the settings, the API

When the rep confirms a visit to a doctor whose account has a barrier on file (a prior authorization pending, no
buy-and-bill process, cystoscopy slots booked out ...), the bot brings it up right after the rep confirms the account (or before the close, `DEBRIEF_BARRIER_POSITION=end`) - unless the rep
already said where it stands - and writes the rep's update back to the account. A barrier with no update becomes a
topic for the rep's next visit. Design, rules and the review: the sections above.

**Where the barriers are set**: `fixtures/jnj/accounts/inlexzo_os_accounts.json`. The same file holds the synthetic US
accounts and doctors they belong to. A doctor is linked to an account by `hcps[].account`, and to the reps who call on
them by `hcps[].reps`; a barrier is linked to the ACCOUNT by `barriers[].account`, and optionally to ONE doctor there by
`barriers[].hcp`.

```json
{
  "accounts": [{"id": "acct_us_uro_01", "name": "Lakeshore Urology Associates", "account_type": "Urology Group Practice",
                "city": "Chicago", "state": "IL", "region_id": "reg_east"}],
  "hcps":     [{"id": "hcp_us_01", "name": "Dr. Elena Marsh", "account": "acct_us_uro_01", "reps": ["os_001"]}],
  "barriers": [{"id": "bar_01a", "account": "acct_us_uro_01", "hcp": "",
                "category": "prior_auth",
                "documented": "Prior authorization for INLEXZO pending with Blue Cross ... (CRM text, never spoken)",
                "say": "the Blue Cross prior authorization still pending for the first two patients",
                "as_of": "2026-09-08", "review_by": "", "logged_by": "os_001", "source": "rep call note",
                "status": "open"}]
}
```

| field | what it does |
|---|---|
| `account` | the account it is documented at (an `accounts[].id`) |
| `hcp` | `""` = about the whole account (asked "from this visit"); a doctor's id = only raised when that doctor is visited, asked "from Doctor X" |
| `category` | `prior_auth`, `coverage`, `formulary`, `buy_and_bill`, `site_of_care`, `capacity`, `staff_training`, `patient_cost`, `contracting`, `clinical_preference` |
| `documented` | the text as logged in the CRM. Never spoken and never returned by the API |
| `say` | the ONLY words the bot speaks about it: short, states the open problem, no pronoun that assumes a gender. No `say` = never raised |
| `as_of` | when it was logged. Older than `DEBRIEF_BARRIER_DAYS` (and not confirmed open since) = not raised |
| `review_by` | optional: after this date the record may be out of date (a P&T review in November) and is not raised |
| `logged_by` | the rep id who logged it, or `""`. With `source: rep call note` and the calling rep, the bot says it as that rep's own note, dated: "Before we wrap up - in September you logged ...". From any other source it is "Before we wrap up, one item on the account's file: ...". Only that rep's "resolved" closes it; anyone else's makes it `reported_resolved` (the rep hears the same line either way) |
| `source` | one of `rep call note`, `another rep`, `account manager`, `field reimbursement manager`, `detection engine` (anything else is never spoken) |
| `status` | `open` (raised), `reported_resolved` / `resolved` (not raised) |
| `confidence`, `reviewed`, `evidence` | detection engine only (`source: detection engine`, a backend that detects barriers and logs them against the account): spoken only when `reviewed` or `confidence` >= `DEBRIEF_DETECTION_MIN_CONFIDENCE`, and always as a question ("The account's file flags ... as a possible issue. Is that the case there?"); `evidence` is never spoken |

Never spoken, by rule, until the compliance team rules otherwise: `category: clinical_preference` and
`source: field reimbursement manager` (both stay on the record). The fixture covers the cases on purpose - an account
with three barriers, one about a single doctor, a resolved one, a stale one, one past `review_by`, ones logged by the
calling rep, another rep and the reimbursement team, a doctor shared by two reps; the Dr. Fulton account used by the
domain regression scripts has none.

**Settings** (`.env`): `DEBRIEF_ACCOUNT_BARRIERS=true` (off in code), `DEBRIEF_BARRIER_POSITION` (`start`: right after the identity, then 'Anything else from the discussion with Dr. X?'; `end`: before the close), `DEBRIEF_MAX_FOLLOWUPS` (follow-up questions after the open question: -1 = the tree's budget of 5, 0 = no limit), `DEBRIEF_DETECTION_MIN_CONFIDENCE` (0.8), `DEBRIEF_BARRIERS_PER_CALL` (1; at most 2: one up front, one at the end),
`DEBRIEF_BARRIER_DAYS` (180), `DEBRIEF_BARRIER_COOLDOWN_DAYS` (14: after a rep answered on a barrier it is not raised
again for that rep for this long; other reps still hear it), `DEBRIEF_BARRIER_STATE` (the JSON file that keeps each
barrier's status and history across restarts, default `.debrief_state/account_barriers.json`). The fixture is the seed;
updates from calls go to the state file, never into the fixture. Delete the state file to start again from the fixture.
The barriers are held once per process (`callbot/account_barriers.py`), shared by every rep's call.

**What a call returns**: `POST /calls/{id}/end` adds `barriers` (per raised barrier: `id`, `outcome` = `resolved` |
`partly_resolved` | `still_open` | `no_update` | `disputed` | `not_answered`, the rep's `words`, `taken` = not asked
because the rep had already said it), `written.barriers`, an Interaction note per barrier and, for `no_update`, a
`commitments` entry "Next visit: follow up on ...".

**Reading them**: `GET /accounts/{account_id}/barriers` returns the speakable barriers at an account with status and
history, and `next_visit` - the ones a rep said had no update, to follow up at the next visit.

Live check (real models, reps' own wording, transcripts to `out/barrier_check/`):
`python -m callbot.postcall.tools.barrier_check` (`--list`, `--only a,b`).
