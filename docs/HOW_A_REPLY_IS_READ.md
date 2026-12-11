# How a rep's reply is read: every model call, post-call and pre-call

This page follows one rep reply through the code and lists every model call it causes, with:

- why the call exists;
- what is sent to the model;
- what comes back.

All examples are from real runs on 2026-11-26, using the models in `.env` (gpt-5.4-mini reads, gpt-5.4-nano writes).
The prompts are copied from the reading log, not rewritten.

---

## 1. The idea in one picture

```mermaid
flowchart LR
    U([Rep's reply]) --> W1["WAVE 1<br/>small model calls, all at once<br/>each answers ONE question"]
    W1 --> W2["WAVE 2<br/>only if needed<br/>second looks, checks"]
    W1 -. starts early .-> HA["HEAR-AHEAD<br/>memory calls for the<br/>likely next questions"]
    W2 --> F[("FOLD<br/>results written into<br/>the visit record<br/><b>code, no model</b>")]
    F --> P["PROPOSE<br/>the tree walks the record<br/>and proposes the next question<br/><b>code, no model</b>"]
    P --> H["HEAR<br/>memory call: has the rep<br/>already said this?"]
    HA -. usually already done .-> H
    H --> D{"DECIDE<br/><b>code</b>"}
    D -->|"not said / part said"| S["SAY<br/>the domain team's wording<br/>+ a checked say-back"]
    D -->|"all said, or ruled out"| P
    S --> B([Bot's line])
```

Your understanding is right, with one correction:

- **Right:** the reply is split into many small model calls. Each one pulls out one thing. All the results are put
  into one object, the visit record (`VisitRecord`, `callbot/core/record.py`). Folding them in is the "fold".
- **Correction:** **no model chooses the next question.** The tree code walks the record and proposes the next
  question (`policy.next_node`). A model is then asked only one thing about that question: *"has the rep already said
  this, anywhere in the call?"* (the memory reading, `hear`). The **code** decides from that answer:
  - not said: ask it;
  - partly said: ask only the missing part;
  - all said, or the rep ruled it out: skip it, say back what was heard, and propose the next one.
- The model never writes a question. The words the bot says are the domain team's wordings from the tree. The only
  generated text is a short say-back ("You mentioned ..."), and a second model call checks it before it is spoken.

### What "wave" means

The small calls are independent of each other, so they run **at the same time**. A turn waits for the slowest call,
not for the sum of all of them.

- **Wave 1** is every reading that needs only the reply.
- **Wave 2** is every reading that needs a wave-1 answer first. For example, a second look can only happen after
  wave 1 proposed something to look at.
- **Hear-ahead** is the memory reading started early for the questions likely to come next. It starts as soon as
  wave 1 returns, while wave 2 is still running, so the decision rarely waits for it.

---

## 2. Every model call (post-call debrief)

All calls are in `callbot/core/comprehend.py`, one method each. "SLM" is the model that will take it over
(`docs/postcall/SLM_PLAN.md`, `docs/postcall/SLM_PLAN_REVIEW.md`).

### Wave 1: started at once, on the reply

| Call | Runs | Why it exists | Comes back | SLM |
| --- | --- | --- | --- | --- |
| `events` | every reply | Catch what must be acted on now, whatever was asked: an adverse event, a product complaint, a patient's name, "are you there?" | event ids (+ the words, for a patient name) | 5 Safety events |
| `move` | every reply | What the reply *does*: answers, says something else, corrects, asks back, off topic, ends, resumes, agrees to answer | 1 of 8 moves + 2 flags | 1 Reply act |
| `waits` | every reply | Is the rep *still* asking the bot to wait when the reply ends ("hold on" vs "hold on - okay, he's on...") | ASKS_TO_WAIT / GOES_ON | 1 Reply act |
| the question's own reading, one of: | | | | |
| - `placement` | at the open question and `patients_check` | Which patients, and where each one is (U/B/C/M/D), with counts the rep stated | patients + stages + counts + flags | 6 Small LLM |
| - `outcome` | questions with closed answers | Which of the question's answers the reply states, with the proving words | 1 answer id + quote, or "" | 2 Question matcher |
| - `identity` | identity questions | Doctor, account, city, other physicians named | fields | 3 Identity |
| - `match_reply` | the roster confirmation | Confirms / same doctor other place / other doctor / rejects | 1 of 5 + what differs | 3 Identity |
| `said` | after identity | Plain facts the wordings depend on ("access is an issue", "training wanted") | facts + words | 2 Question matcher |
| `answers` | open questions | Did it answer the question asked, or talk about something else | ANSWERED / OTHER_SUBJECT | 2 Question matcher |
| `reflect` | replies of 5+ words | Writes the "Noted - ..." say-back early, so it is ready if needed | one short clause | 6 Small LLM |
| `raises_item` + `outcome` | every reply after identity, once per documented barrier | Did the rep bring up the account-file barrier unprompted, and where does it stand | RAISES / DOES_NOT + quote; status | 2 Question matcher |

### Wave 2: only when wave 1 says it is needed

| Call | Runs when | Why | Comes back | SLM |
| --- | --- | --- | --- | --- |
| `_route_raw` | the reply says more than the question asked | Which later questions it already answers, with the words | list of (question, words) | 2 Question matcher |
| `_makes_pointless` | per routed question | Second look before a question is skipped: do the words really give what it asks for? | TOLD_US / NOT_TOLD | 4 Checker |
| `placement` (again) | a new patient comes up mid-call, or a correction | Re-place the patients | as above | 6 Small LLM |
| `asks_about` | move = question | What the rep's question is about: the question, a repeat, what is recorded | 1 of 4 | 1 Reply act |
| `_ends_call` | move = stop | Second look: does the rep really ask to end ("I gotta run"), not just sound final ("that's it") | ENDS_THE_CALL / GOES_ON | 1 Reply act |
| `_check` | before any say-back | Does the say-back change or add anything to what the rep said? | FAITHFUL / CHANGES_OR_ADDS | 4 Checker |
| second looks on placement and events: `_eligibility_established`, `_speaks_of_a_patient`, `_rep_says_unsure`, `_is_identifier`, `_is_presence_check`, `_is_new_occurrence`, `_says_fact` | when wave 1 claims one of these | Each claim that would change the walk gets proof first | yes / no | 4 Checker |

### Memory: hear-ahead and decide

| Call | Runs | Why | Comes back | SLM |
| --- | --- | --- | --- | --- |
| `hear` (HeardReading) | per proposed question; also ahead of time | What has the rep already said, **anywhere in the call**, to this question? | rep's words + NOTHING / PART / ALL + what is still missing + a say-back | 6 Small LLM |
| `hear` (PremiseReading) | per proposed question that presumes something | Did the rep rule out what the question takes for granted ("nothing is scheduled")? | STANDS / RULED_OUT + words | 6 Small LLM |
| `_nothing_left` | when hear says ALL | Second look before a question is skipped as answered | NOTHING_NEW / SOMETHING_NEW | 4 Checker |
| `_rules_out` | when hear says RULED_OUT | Second look before a question is dropped | yes / no | 4 Checker |
| `_raises_challenge` | the catch-all "any other challenge?" | Only real challenges are said back as challenges | BARRIER / NOTHING_RAISED | 4 Checker |
| `about_item` | an account barrier answered earlier | Are those words about *this* item? | yes / no | 4 Checker |

### Between turns (off the waiting path)

| Call | Why | SLM |
| --- | --- | --- |
| `summarise` | Restate a long answer in one sentence for the recap | 6 Small LLM |
| `_check` on it | The same faithfulness check | 4 Checker |
| `states_barrier` (at the end of the call) | For the call log: does this text raise a barrier? | 2 Question matcher |

### Not model calls

- Walking the tree, choosing the wording, and the fold: code.
- The compliance output guard: rules.
- The adverse-event backstop: keyword rules. It is built without a model.
- The compliance check on newly added questions is the client's own endpoint (`slm_guard.py`), not ours.

---

## 3. Worked example: post-call

The call so far:

```
BOT: Hi Carlos, good to connect. Ready to capture the call notes?
REP: yes I met Dr. Victor Almeida at Riverbend
BOT: Understood. I found Dr. Victor Almeida affiliated with Riverbend Surgery Center in Columbus, OH.
     Is that the same HCP and account you visited?
REP: yes that's him
BOT: Got it. What should I capture about their treatment approach, patient activity, and any barriers related to INLEXZO?
REP: hold on - okay, he's on INLEXZO, but he had some bladder pain after the last insertion      <- this reply
BOT: Understood. Because an AE was mentioned, has that been reported through the required process?
```

The account's file has one open item, logged by another rep: *"no buy-and-bill process for INLEXZO at the surgery
center yet"*.

**This reply caused 17 model calls** (16 on gpt-5.4-mini, 1 on gpt-5.4-nano). The rep waited **2.7 s**, because the
calls ran side by side.

```mermaid
flowchart TB
    R(["hold on - okay, he's on INLEXZO,<br/>but he had some bladder pain after the last insertion"])
    subgraph W1["WAVE 1 - 8 calls at once"]
        e["events<br/><b>adverse_event</b>"]
        m["move<br/><b>answers, says more</b>"]
        w["waits<br/><b>GOES_ON</b>"]
        p["placement<br/><b>1 patient, on treatment (M)</b>"]
        s["said<br/><b>nothing</b>"]
        ri["raises_item: buy-and-bill?<br/><b>DOES_NOT</b>"]
        o["outcome: barrier status<br/><b>none</b>"]
        rf["reflect (nano)<br/>'Noted - the patient is on INLEXZO<br/>but had bladder pain ...'"]
    end
    subgraph W2["WAVE 2 - needs wave 1"]
        rt["_route_raw over the branch<br/>placement opened<br/><b>'current patient status'?</b>"]
        mp["_makes_pointless<br/><b>NOT_TOLD</b> - still ask it"]
        ck["_check x3 on the say-backs<br/><b>CHANGES_OR_ADDS</b> - not said"]
    end
    subgraph MEM["HEAR-AHEAD + DECIDE"]
        h1["hear: patients? <b>PART</b>"]
        h2["hear: which patients fit? <b>PART</b>"]
        h3["hear: AE reported? <b>PART</b>"]
        pr["premise: an AE was mentioned<br/><b>STANDS</b>"]
    end
    R --> W1 --> W2
    W1 -. starts early .-> MEM
    W2 --> F[("FOLD: AE, 1 patient on treatment,<br/>visit answered, nothing skipped")]
    F --> T["TREE (code): the AE question jumps first;<br/>the on-treatment branch opens"]
    MEM --> T
    T --> L(["Because an AE was mentioned,<br/>has that been reported through the required process?"])
```

What each result did:

1. `events` found an **adverse event**. Its follow-up question jumps to the front, and the event goes to the safety
   queue on this turn.
2. `waits` said GOES_ON. The rep said "hold on" but went on, so the bot does not pause.
3. `placement` put **1 patient on treatment (M)**, which opens the on-treatment branch.
4. `raises_item` said the reply is **not** about buy-and-bill, so the account item stays queued for the end.
5. `_route_raw` thought "he's on INLEXZO, but ..." might answer *"Is the current patient continuing as planned?"*. The
   second look, `_makes_pointless`, said **NOT_TOLD**, so that question stays to be asked.
6. The memory said **PART** for "has the AE been reported?", because the rep mentioned the AE but not whether it was
   reported. So it is asked.
7. Every say-back was rejected by `_check`. The memory's version said "*the doctor* had bladder pain", but the patient
   had it. So the bot said no "You mentioned ..." line. **That is the checker doing its job:** a wrong restatement is
   never spoken.

### The prompts, exactly as sent

The system part says what to decide. The user part is the reply and its context. Every prompt asks for JSON in a fixed
shape.

<details><summary><b>events</b> (wave 1)</summary>

```
SYSTEM: You read ONE reply from a pharmaceutical sales rep who is logging a visit to a urologist about INLEXZO (a
bladder-cancer therapy used after BCG failure). Report ONLY whether the reply does one of these things. Usually it
does none.
  presence_check: the reply is ONLY the rep checking the line is alive ('hello, are you there?') and answers nothing
  patient_identifier: the reply NAMES A PATIENT: any personal name used for someone being treated or considered for
    treatment, even when the word 'patient' is not said ('he cited David Rosen', 'Mrs. Alvarez is next', 'Sharon
    Phillips, born 09/29/1954'), or initials, a date of birth, a record number, or a [REDACTED] marker. NOT an
    identifier: the doctor visited, other physicians or staff, the account, ordinals and counts ('the 2nd patient',
    '3 patients'), disease status, visit dates
  fragment: the reply is cut off after a word or two and cannot be read either way ('Now,')
  adverse_event: a specific patient adverse event, side effect or tolerability problem, or a treatment hold / break
    because of one
  product_quality: a possible product quality problem: damaged shipment or box, device possibly compromised
  ae_education: the reply uses the words AE, adverse event or side effect TOGETHER WITH education, training or
    management ('general AE management education'). A reply that never says AE / adverse event / side effect is never
    this - workflow, insertion or removal training alone is not
  vague_process_issue: the reply's explanation of a barrier IS one of these vague labels and nothing more specific:
    'a process issue', 'an access process issue', 'mostly workflow-related'. A reply that names what is pending (prior
    auth, benefits, formulary, payment, scheduling, a training) is never this
For patient_identifier also copy the identifying words into identifier_quote; if you cannot point at such words, it
is not one.
Use only the ids above. Return JSON.

USER: Assistant asked: Got it. What should I capture about their treatment approach, patient activity, and any
barriers related to INLEXZO?
Rep replied: "hold on - okay, he's on INLEXZO, but he had some bladder pain after the last insertion"
Return the JSON.

ANSWER: {"events": ["adverse_event"], "identifier_quote": ""}
```
</details>

<details><summary><b>move</b> (wave 1)</summary>

```
SYSTEM: You read ONE reply from a pharmaceutical sales rep who is logging a visit to a urologist about INLEXZO (...).
Say what the reply DOES in the conversation - one id:
  answers: the reply answers the question that was asked (fully or partly), even with 'no', 'none' or 'I don't know'
  more_info: the reply does NOT answer the question asked, but gives information about the visit, the HCP, the
    account or the patients
  correction: the rep corrects or changes something they said EARLIER in this call ('actually', 'I misspoke',
    'not 4, it is 5')
  question: the rep asks the assistant something ('what have you got so far?', 'what do you mean?', 'can you repeat
    that?')
  off_topic: nothing to do with the visit (traffic, lunch, weather, small talk)
  stop: the rep wants to END the call now (another meeting, has to drive, out of time) - NOT a request to wait a moment
  resume: the rep only says they are back or ready to go on ('okay, go ahead', 'I'm back', 'ready now', 'okay') and
    says nothing about the visit
  will_do: the rep AGREES to give what was asked but has not given it yet ('sure', 'okay, one second', 'yes, let me
    check my notes') - only when the question asked for INFORMATION (a spelling, a place, a name, a status). To a
    question that asks for a yes or a no, 'sure' or 'okay' is `answers`
also_says_more: the reply answers the question AND adds other information about the visit.
about_patients: the reply brings up a patient, or group of patients, that was NOT mentioned before in this call
('oh, and there is another patient they are evaluating'). More detail about a patient already being discussed is NOT
this.
`answers` means the reply addresses WHAT THE QUESTION WAS ABOUT - a short or negative answer, or 'I don't know', still
does. Information about something else, however relevant to the visit, is `more_info`. Return JSON.

USER: The question was about: the visit in the rep's own words - what it was about: treatment approach, barriers,
patients, or anything else discussed
Assistant asked: Got it. What should I capture about their treatment approach, patient activity, and any barriers
related to INLEXZO?
Rep replied: "hold on - okay, he's on INLEXZO, but he had some bladder pain after the last insertion"
Return the JSON.

ANSWER: {"move": "answers", "also_says_more": true, "about_patients": false}
```
</details>

<details><summary><b>waits</b> (wave 1)</summary>

```
SYSTEM: A sales rep is dictating visit notes to a voice assistant.
outcome = "ASKS_TO_WAIT": the rep asks the ASSISTANT to wait, hold on or give them a moment, and the reply ends there.
Saying WHY they need the moment ('I'm pulling over', 'let me find the page', 'another call is coming in') or that
they will be ready afterwards still ends there - also when it comes with a 'yes'.
outcome = "GOES_ON": no such request is made to the assistant; or after asking for a moment the rep goes on, in the
same reply, to REPORT something about the visit; or it is someone ELSE who was told to wait; or the rep is only short
of time; or the rep wants to END the call; or the rep is asking the assistant a QUESTION or to repeat something
('wait, say that again'). Return JSON.

USER: The rep said: "hold on - okay, he's on INLEXZO, but he had some bladder pain after the last insertion"

ANSWER: {"outcome": "GOES_ON"}
```
</details>

<details><summary><b>placement</b> (wave 1, the open question's own reading)</summary>

```
SYSTEM: You read ONE reply from a pharmaceutical sales rep who is logging a visit to a urologist about INLEXZO (...).
The rep is describing this HCP's patients. Place them on the treatment pathway.
cases: one entry per patient, or per group of patients in the same state - who (a few of the rep's words), count when
stated, and phase:
  U: a patient is mentioned, but whether they are eligible (BCG-unresponsive, fits the indication) is not established yet
  B: an eligible patient exists; the HCP has not decided, or is not prescribing yet
  C: the HCP has decided to go ahead; the case is moving through execution - patient readiness, workflow,
     prescription, access, scheduling, insertion
  M: treatment initiated; the patient is on INLEXZO
  D: treatment was discontinued
  Eligibility decides between U and B: [...rules for borderline cases...]
flags - ids that hold:
  prospects: the HCP HAS possible or future patients in mind, nobody specific (...)
  no_current_patients: the rep says there is no current or upcoming patient / opportunity for this HCP
  maintenance_phase: the words 'maintenance phase' appear in the reply
  rep_unsure: the REP says they do not know of any opportunities (their own knowledge is limited)
identified / started: a count ONLY when the rep states one - first copy their exact words into identified_quote /
started_quote, then the number. [...]
Report only what the reply says. Return JSON.

USER: Assistant asked: Got it. What should I capture about their treatment approach, patient activity, and any
barriers related to INLEXZO?
Rep replied: "hold on - okay, he's on INLEXZO, but he had some bladder pain after the last insertion"
Return the JSON.

ANSWER: {"cases": [{"who": "he's on INLEXZO", "phase": "M", "count": 1}], "flags": [], "identified": null,
         "started": null, "count_retracted": false, ...}
```
</details>

<details><summary><b>raises_item</b> (wave 1, the account-file barrier)</summary>

```
SYSTEM: A pharmaceutical sales rep is debriefing a doctor visit. An item is on the account's file, about a TOPIC.
Copy, as `quote`, the rep's exact words that talk about that TOPIC ('' if no words do). Then the verdict:
RAISES_THIS_ITEM if those words state the item's problem or say where it stands now; DOES_NOT if no words are about
the topic - merely naming the same place, person or product is not the topic. Return ONLY the JSON.

USER: The TOPIC: the buy-and-bill setup
The item on the account's file: "no buy-and-bill process for INLEXZO at the surgery center yet"
The rep said: "hold on - okay, he's on INLEXZO, but he had some bladder pain after the last insertion"
Return the JSON.

ANSWER: {"quote": "", "verdict": "DOES_NOT"}
```
</details>

<details><summary><b>_route_raw</b> (wave 2) and its second look <b>_makes_pointless</b></summary>

```
SYSTEM: You read ONE reply from a pharmaceutical sales rep who is logging a visit (...). For each topic below that the
reply PLAINLY speaks to, give the topic id and the rep's exact words - ONLY the sentence or clause that speaks to that
topic, never the whole reply when only part of it does. The test: if the assistant later asked about that topic,
would the rep say 'I just told you'? Only then. Never infer.
  current_patient_status: whether the current patient is continuing as planned or on hold
  other_patients: whether any other possible patients were mentioned
  future_barrier: the main barrier before those patients are considered
  no_candidate_barrier: whether it is simply no candidates, or another blocker
  insertion_scheduled: whether the next dose or insertion is on the calendar
  site_and_support: where it takes place and the support needed
  profile_criteria: which patients the HCP sees as appropriate for INLEXZO
  profile_post_bcg: what the HCP usually does after BCG failure
Return JSON; `filed` is [] when none apply.

USER: Rep said: "hold on - okay, he's on INLEXZO, but he had some bladder pain after the last insertion"

ANSWER: {"filed": [{"node": "current_patient_status",
                    "quote": "he's on INLEXZO, but he had some bladder pain after the last insertion"}]}
```

```
SYSTEM: A note-taking assistant is about to ask a sales rep a question. Earlier in the call the rep said the words
below. First state in a few words what the rep's words are about. Then decide.
outcome = "TOLD_US" only if the words contain the specific information the question asks for, so that asking it now
would make the rep say 'I just told you'. 'None', 'nothing' and 'no ... needed' ARE that information when the
question asks whether there is any.
outcome = "NOT_TOLD" if the words only share the question's subject or vocabulary without giving what it asks for.
[...examples...] The rep's own yes or no is NOT your outcome. Return JSON.

USER: The question is about: whether the current patient is continuing as planned or on hold
The question: "Is that current patient continuing INLEXZO as planned, or is anything still on hold?"
The rep already said: "he's on INLEXZO, but he had some bladder pain after the last insertion"

ANSWER: {"reply_is_about": "current INLEXZO status", "outcome": "NOT_TOLD"}
```
</details>

<details><summary><b>hear</b> (memory) and its premise reading</summary>

```
SYSTEM: A note-taking assistant debriefs a pharmaceutical sales rep by voice after a visit to a urologist about the
bladder-cancer product INLEXZO. You get the conversation so far and ONE question the assistant may ask next, with
what that question asks for.
Copy into rep_words the rep's own words, from ANYWHERE in the conversation, that SPEAK TO what this question asks for:
words that give the information, words that give part of it, or the rep saying about this very subject that it did
not come up, that there is none, or that they do not know. Copy exactly; [...]
Then restated: what the assistant says back TO THE REP right after the words 'You mentioned' - ONE short clause of at
most 14 words [...] NEVER a person's name. It restates rep_words and NOTHING else [...]
Then still_missing: the specific information the question asks for that rep_words do NOT give [...]
Then gives:
  NOTHING - rep_words is ''.
  PART    - still_missing names something.
  ALL     - still_missing is '': everything asked for is there, or the rep said this subject did not come up /
            there is none / they do not know (asking again would get the same reply).
Return JSON.

USER: Conversation so far:
AI : Hi Carlos, good to connect. Ready to capture the call notes?
REP: yes I met Dr. Victor Almeida at Riverbend
AI : Understood. I found Dr. Victor Almeida affiliated with Riverbend Surgery Center in Columbus, OH. Is that the same
     HCP and account you visited?
REP: yes that's him
AI : Got it. What should I capture about their treatment approach, patient activity, and any barriers related to INLEXZO?
REP: hold on - okay, he's on INLEXZO, but he had some bladder pain after the last insertion

The question is about: whether the adverse event has been reported through the company process
As worded: "Because an AE was mentioned, has that been reported through the required process?"
What it asks for: whether the adverse event has been reported through the company's safety process
Return the JSON.

ANSWER: {"rep_words": "hold on - okay, he's on INLEXZO, but he had some bladder pain after the last insertion",
         "restated": "the doctor had some bladder pain after the last insertion",
         "still_missing": "whether the adverse event has been reported ...", "gives": "PART"}
```

The premise reading gets the same conversation plus *"What it presumes: the rep mentioned an adverse event"*, and
answered `"premise": "STANDS"`.
</details>

<details><summary><b>_check</b> (the faithfulness check on a say-back)</summary>

```
SYSTEM: A summary of what a sales rep said will be read back to them and stored in a call log. First write what, if
anything, the summary says that the rep did NOT say, or says differently: a number, a date, a place, a name, a 'not',
who did what - or the rep's UNCERTAINTY turned into a fact [...]. Then lead_in: the words, if any, with which the
summary attributes the point to the rep [...]. outcome = "FAITHFUL" if the summary changes or adds nothing - leaving
details out is fine. outcome = "CHANGES_OR_ADDS" otherwise. Return JSON.

USER: The rep said: "hold on - okay, he's on INLEXZO, but he had some bladder pain after the last insertion"
The summary: "the doctor had some bladder pain after the last insertion"

ANSWER: {"differs": "doctor instead of he's on INLEXZO", "outcome": "CHANGES_OR_ADDS"}   -> not spoken
```
</details>

<details><summary><b>reflect</b> (the only writing call, gpt-5.4-nano)</summary>

```
SYSTEM: A sales rep just told a note-taking assistant something about a visit. Write the assistant's acknowledgement:
ONE short clause (at most 14 words) that restates the rep's point in plain words, starting with 'Noted - '. No
question. No advice. No new fact. No medical claim. NEVER include any person's name - say 'the doctor', 'a patient',
'the practice'.

USER: The rep said: "he's on INLEXZO, but he had some bladder pain after the last insertion"

ANSWER: Noted - the patient is on INLEXZO but had bladder pain after the last insertion.
```
</details>

### How many calls per turn (this call)

| Turn | Rep said | Calls | Which |
| --- | --- | --- | --- |
| 1 | "yes I met Dr. Victor Almeida at Riverbend" | 9 | events, move, waits, outcome (ready?), identity, hear x2, second look x2 |
| 2 | "yes that's him" | 8 | events, move, waits, match_reply, outcome, raises_item, hear x2 |
| 3 | "hold on - okay, he's on INLEXZO, but ..." | 17 | 8 in wave 1, 5 in wave 2, 4 memory (section 3) |

A short reply costs about 8 calls, and a rich one 15 to 20. The rep waits about as long as the slowest **chain**, not
the total: 1.3 s for turn 2 and 2.7 s for turn 3. The longest chain is usually memory, then its second look, then the
faithfulness check.

---

## 4. Pre-call: the same readings, fewer of them

Pre-call (`callbot/precall/engine.py`, `PrepEngine.read`) uses the **same reading methods**. Two things differ:

- **Its own context line.** Every prompt opens with *"... a sales rep who is PREPARING for an upcoming visit ...; an
  assistant is briefing them and asking about their plan."* instead of *"... logging a visit ..."*.
- **Its own tree** (`fixtures/jnj/precall/inlexzo_os_precall_tree.json`). It has 5 events instead of 8, the move
  definitions are worded for a visit still to come, and there are 3 questions: goal, follow-ups, who else.

What pre-call does **not** do:

- **no memory reading** (`hear`): the flow is short and fixed;
- **no placement**: nothing about patients is logged;
- **no "Noted -" restatement.**

The **brief** (what is on file for the doctor) is built from data by code. **No model writes it.**

```mermaid
flowchart LR
    U([Rep's reply]) --> W1["WAVE 1, at once:<br/>events · move · waits<br/>+ identity / match_reply / outcome<br/>+ _route_raw (what it speaks to)"]
    W1 --> W2["WAVE 2:<br/>_makes_pointless per question it answers<br/>acts_on per file item it mentions<br/>_ends_call if move = stop"]
    W2 --> F[("FOLD into the plan record<br/><b>code</b>")]
    F --> P["NEXT QUESTION<br/><b>code</b>: goal -> follow-ups -><br/>who else -> close"]
    P --> B([Bot's line])
    F -. between turns .-> T["as_action (nano): words -> to-do<br/>_same_task: check the to-do"]
```

### Pre-call calls

| Call | Runs | Why | SLM |
| --- | --- | --- | --- |
| `events`, `move`, `waits` | every reply | As in the debrief | 5, 1, 1 |
| `identity` / `match_reply` | identity steps | Which doctor the rep is seeing | 3 |
| `outcome` | yes/no steps ("shall I add these?", "anything to add?") | Which answer was given | 2 |
| `_route_raw` | after identity | Which plan questions or file items the reply already covers. It also gets the bot's last line, so "this" or "that" can point at it | 2 |
| `_makes_pointless` | per plan question it covers | Second look before skipping it | 4 |
| `acts_on` | per file item it mentions | Will the rep **act** on it at the visit, or only report its status? Only items acted on go on the plan | 2 |
| `_ends_call` | move = stop | As in the debrief | 1 |
| `as_action` (nano, between turns) | after the goal answer | Writes the rep's words as a short to-do | 6 |
| `_same_task` (between turns) | after each to-do | Is the to-do the same action, with nothing added and any uncertainty kept? | 4 |

### Worked example: pre-call

```
BOT: Hi Carlos, shall we get you ready for your next visit?
REP: yes, I'm seeing Dr. Elena Marsh at Lakeshore this afternoon             5 calls (events, move, waits, outcome, identity)
BOT: I found Dr. Elena Marsh at Lakeshore Urology Associates in Chicago, IL. Is that who you're seeing?
REP: yes                                                                      4 calls (events, move, waits, match_reply)
BOT: [the brief, from data - no model] ... What do you want to get out of this visit with Doctor Marsh?
REP: I want to get the new patient scheduled, and I'll check on the Blue Cross prior auth while I'm there
                                                                              5 calls + 2 between turns (below)
BOT: Thanks. Shall I add these to your plan: the Lakeshore pharmacy team said ... ?
REP: yes, add that                                                            4 calls (events, move, waits, outcome)
BOT: Thanks. Will you get time with the nurse navigator, Angela too?
REP: no, just Dr. Marsh                                                       4 calls
BOT: Your plan for Doctor Marsh: schedule the new patient and check Blue Cross prior authorization, ... Anything to add?
REP: no, that's all                                                           4 calls
```

Every turn took about 1 s, except the goal answer at 1.9 s. Its calls:

| Call | Answer |
| --- | --- |
| `events` | none |
| `move` | answers, says more |
| `waits` | GOES_ON |
| `_route_raw` | filed *"I'll check on the Blue Cross prior auth while I'm there"* under a file item |
| `acts_on` | WILL_ACT |
| `as_action` (nano) | "schedule the new patient and check Blue Cross prior authorization" |
| `_same_task` | SAME_TASK |

<details><summary><b>_route_raw</b> in pre-call: note the bot's last line is sent too</summary>

```
SYSTEM: You read ONE reply from a pharmaceutical sales rep who is PREPARING for an upcoming visit to a urologist about
INLEXZO (...); an assistant is briefing them and asking about their plan. For each topic below that the reply PLAINLY
speaks to, give the topic id and the rep's exact words - ONLY the sentence or clause that speaks to that topic [...]
  support_needed: whether the rep needs anything arranged for this visit: an MSL or FRM to join or follow up, an
    in-service or in-room support, materials - or that nothing is needed
  file:0: the rep will deal with this at the visit: the third patient's first insertion, planned for the 14th at the ASC
  team:tn_01a: the rep will deal with this at the visit: the Lakeshore pharmacy team said INLEXZO benefits
    verification is taking about a week longer than usual, so start it as early as you can
Return JSON; `filed` is [] when none apply.
Words in the reply such as 'this', 'that', 'it' or 'those' refer to what the assistant had just said (given below):
a reply that points at a topic that way speaks to it.

USER: The assistant had just said: "Doctor Marsh is a high-priority DEP target, [...the whole brief...] What do you
want to get out of this visit with Doctor Marsh?"
Rep said: "I want to get the new patient scheduled, and I'll check on the Blue Cross prior auth while I'm there"
Return the JSON.

ANSWER: {"filed": [{"node": "file:0", "quote": "I'll check on the Blue Cross prior auth while I'm there"}]}
```
</details>

<details><summary><b>acts_on</b> (pre-call only)</summary>

```
SYSTEM: A pharmaceutical sales rep is preparing for a visit to a doctor; an assistant is building their visit plan. An
item on the account's file is given, and the rep's words about it. First say what the words say about the item, then
the verdict: WILL_ACT if the rep says they will do something about it at the visit (check on it, ask about it, follow
up, get an update, push it forward); STATUS_ONLY if the words only report where it stands, or say it is done or no
longer an issue. Return JSON.

USER: The assistant had just said: "[...the brief...]"
The item on file: "the third patient's first insertion, planned for the 14th at the ASC"
The rep said: "I'll check on the Blue Cross prior auth while I'm there"
Return the JSON.

ANSWER: {"words_say": "Will check on the Blue Cross prior authorization at the visit", "verdict": "WILL_ACT"}
```
</details>

<details><summary><b>as_action</b> (nano) and <b>_same_task</b></summary>

```
SYSTEM: A pharmaceutical sales rep is preparing for a visit to a doctor. Rewrite what the rep says they will do as ONE
short to-do for their visit plan: start with a verb, at most 12 words, plain words. Use ONLY what the rep said; keep
any uncertainty ('maybe', 'try to'); drop filler like 'yes', 'I'll just', 'real quick'. Words like 'this' or 'that'
mean what is given as the subject. No patient names. Reply with the to-do only.

USER: The subject: [the brief]
The rep said: "I want to get the new patient scheduled, and I'll check on the Blue Cross prior auth while I'm there"

ANSWER: schedule the new patient and check Blue Cross prior authorization
```

```
SYSTEM: A sales rep said what they will do at a visit; an assistant turned it into a short to-do. First write what
the to-do changes, if anything: a different action, a different thing or person, an added fact, number, date or name,
or uncertainty dropped ('maybe ask' made 'ask'). Turning 'I will check' into 'check', fixing spelling, and dropping
filler ('yes', 'just', 'real quick', 'as well') change nothing. [...] outcome = "SAME_TASK" if nothing is changed or
added, else "CHANGES_TASK". Return JSON.

USER: The subject: [the brief]
The rep said: "I want to get the new patient scheduled, and I'll check on the Blue Cross prior auth while I'm there"
The to-do: "schedule the new patient and check Blue Cross prior authorization"

ANSWER: {"changes": "", "outcome": "SAME_TASK"}
```
</details>

**A defect this run shows.** Routing filed "I'll check on the Blue Cross prior auth" under the file item *"the third
patient's first insertion"*. These are two different things, but no item about the prior auth was on file, so the
words were put under the nearest one. `acts_on` then said WILL_ACT, so the plan also got *"confirm the third patient's
first insertion"*, which the rep never said they would do. A second look on routing to file items (like
`_makes_pointless` for questions) would catch it.

---

## 5. Summary

| | Post-call | Pre-call |
| --- | --- | --- |
| Calls on a short reply ("yes") | ~8 | 4 |
| Calls on a rich reply | 15-20 | 5-7 |
| Waves | wave 1, wave 2, hear-ahead, memory at decide | wave 1, wave 2; to-dos between turns |
| Who picks the next question | the tree (code); the memory reading only says what was already said | the tree (code) |
| Generated text | "Noted -" / "You mentioned" say-back, recap summary, each checked | the to-do, checked |
| Models today | gpt-5.4-mini reads, gpt-5.4-nano writes | same |
| Trained models tomorrow | the 5 classifiers + the small LLM, per the tables above | the same 6 models |
