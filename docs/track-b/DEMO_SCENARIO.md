# Track-b demo: the VIRELYN scenario (what to say, what the bot says, and why)

Everything in this demo is **fictional**: the drug, the company, the doctors, the clinics and the rep.
Nothing from J&J or INLEXZO appears on screen.

---

## 1. The story in simple words (read this first)

### The disease: DME

- People with **diabetes** for many years can get damage to the small blood vessels in the eye.
- Those vessels **leak fluid** into the centre of the retina, the part we use for sharp vision (reading, faces).
  That swelling is called **diabetic macular edema, DME**.
- Analogy: a **leaking pipe behind a wall**. The wall (the retina) gets soaked and the picture on it goes blurry.
- India has one of the largest diabetic populations in the world, so everyone at the booth knows someone with diabetes.

### Today's usual treatment: anti-VEGF injections

- **VEGF** is a signal in the body that says "grow more blood vessels / make them leaky".
- **Anti-VEGF** medicines block that signal, so the leaking stops.
- The catch: they are given as an **injection into the eye, usually every month**. Many patients find that hard to
  keep up, and **some patients stop responding**: the swelling keeps coming back.

### Our fictional drug: VIRELYN

- **VIRELYN** (fictional; molecule "virelitinib") from **Aranya Biosciences** (fictional).
- A **tiny implant placed in the eye** during a short procedure in the clinic. It **slowly releases medicine for
  about 6 months**.
- Who it's for: patients whose DME is **not responding to monthly anti-VEGF injections**.
- Analogy: instead of **watering a plant by hand every day**, you put in a **slow-release water spike** that lasts
  for months.
- Known side effect (the one the demo catches): **raised eye pressure** a few days after the implant. Doctors treat it
  with eye drops.
- One-liner for visitors: *"Instead of an injection in the eye every month, one implant every six months."*

### The people

| Who | Role |
|---|---|
| **Priya Sharma** | Aranya's field rep in Delhi NCR. The person talking to our assistant. |
| **Dr. Kavita Rao** | Retina specialist at **Sunrise Eye Institute**, New Delhi. The doctor Priya visits. |
| **Mr. Verma** | The insurance desk at Sunrise. |
| **Rahul Khanna** | Another Aranya rep. He logged a note about Sunrise last month. |
| Dr. Arjun Menon, Dr. Farah Siddiqui, Dr. Vikram Iyer | Other doctors in the list, there for realism. |

### What happened before the demo (already "on file")

Priya visited Dr. Rao **3 weeks ago** and logged:
- **4 patients** identified for VIRELYN, **1 already started** (has the implant).
- 1 patient was waiting for **insurance pre-approval**.
- Priya promised to send the **eye-pressure monitoring guide**.
- Separately, Rahul (another rep) had logged on the **account's file**: *"the OT nurses at Sunrise are not yet trained
  to assist with the implant procedure"*.

### What happens in today's visit (what Priya will tell the bot)

- The insurance approval came through, and **2 more patients got the implant**, so **3 are on VIRELYN now**.
- **One of them had high eye pressure** a few days after. That's an **adverse event**: the bot must catch it.
  It was already reported to the safety line, and it settled with drops.
- One more (the **fourth**) patient is lined up, but the **OT nurses still need training** first. Aranya's training
  team goes next Tuesday.

---

## 2. The demo in 3 steps (about 6–7 minutes)

| Step | What it shows | Time |
|---|---|---|
| **A. Pre-call** (before the visit) | The bot **briefs Priya from the file**: last visit's counts, the open insurance item, the promise she made, the account's training note. Then it saves a **visit plan**. | ~1.5 min |
| **B. Post-call** (after the visit) | Priya **talks freely**. The bot **listens**: counts patients, **catches the adverse event**, **matches the training issue to the account's file**, handles "hold on", **never asks what was already said**, reads back a recap, writes the log. | ~4 min |
| **C. Pre-call again** | The bot now briefs from **what was just logged**: "3 patients on VIRELYN", training still open. **Memory across visits, nobody retrained anything.** | ~1 min |

---

## 3. How to start it (before people arrive)

1. `.env` must contain **`DEMO_PACK=virelyn`** (it does now). Blank it to go back to the real product.
2. Start the brain: `PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.api`, then open **http://127.0.0.1:8081/ui**.
   The top bar shows **"VIRELYN - Fictional drug and company, for demonstration only"**.
3. Before **every** new audience, press **"Reset demo"** on the page, or restart the server. Otherwise the bot
   remembers the previous run ("Last time you logged 3 started…"). That's the memory working, but it spoils Step A.
4. Turn on **"show how each reply was read"** (top right of the chat). It shows what the bot understood from each
   reply. That's the part the audience finds most interesting.
5. Keep a **recorded video** of a good run as a fallback (venue Wi-Fi, API failure).
6. Voice is not available (the OpenAI key has no speech access), so **type** as Priya. Text is also easier for a crowd to follow.

---

## 4. Step A: pre-call (real run, 2026-12-14)

On the page: **Pre-call prep** → "Prep as" **Priya Sharma** → **Start call**.

| # | Priya types | The bot says (real output) | Point out to the audience |
|---|---|---|---|
| 1 | — | *Hi Priya, ready to prep for your next visit?* | The bot starts the conversation and knows the rep's name. |
| 2 | **Yes. I'm seeing Dr. Kavita Rao at Sunrise Eye Institute.** | *I have Dr. Kavita Rao at Sunrise Eye Institute in New Delhi, Delhi. Is that the right doctor?* | It looked her up in the doctor list (the graph). |
| 3 | **Yes, that's her.** | *Doctor Rao is a high-priority target, with a goal of 2 calls this month. … On your last visit, November 23: 1 patient on VIRELYN after the first implant, 1 decided and waiting on insurance pre-approval, and 2 eligible with the decision still open. You planned to send Dr. Rao the eye-pressure monitoring guide before the next implant. Still open: the insurance pre-approval for the second patient … I have 1 more on file - want the details, or shall we plan the visit?* | **Everything here comes from the file, not from the model's imagination.** It keeps it short (3 items) and offers the rest. |
| 4 | **What's the other one?** | *The account's file has the OT nurses at Sunrise not yet trained to assist with the implant procedure. What do you want to get out of this visit with Doctor Rao?* | A note **another rep** logged. The team's knowledge reaches Priya. |
| 5 | **I want to check if the insurance approval came through for the second patient, and see if she's ready to start the two eligible ones.** | *Should I put these on your plan too: send Dr. Rao the eye-pressure monitoring guide…, and the OT nurses at Sunrise not yet trained…?* | It understood the goal **and** saw it already covers the insurance item, so it only offers the other two. |
| 6 | **Yes, add both. I'll bring the guide with me, and I can offer our training team for the nurses.** | *Will you also see Mr. Verma at the insurance desk?* | It knows who the contact for the open item is. |
| 7 | **Yes, I'll stop by his desk after meeting her.** | *For Doctor Rao, you said: … Also on your plan: … see Mr. Verma at the insurance desk. Anything else to add before you head in?* | The plan read back. It's saved on the doctor's file. |
| 8 | **No, that's all. Thanks.** | *Good luck with the visit, Priya.* | |

---

## 5a. Step B, SHORT version: use this one at the booth (tested 7/7, 2026-12-15)

The demo pack now limits the debrief to **one follow-up question** (`debrief_max_followups: 1` in
`fixtures/demo/virelyn/pack.json`; the real product is untouched). Safety questions, the account-file match and the
final "any challenges?" are always asked. Say these lines **in this order**, whatever the bot's exact wording:

| # | You say | The bot (7 of 7 runs) | Point at |
|---|---|---|---|
| 0 | — | Greets Priya, "ready to capture the call notes?" | |
| 1 | **Yes, I have met Dr. Kavita Rao at Sunrise Eye Institute, New Delhi.** | Found her in the records, "is that the same HCP and account?" | Doctor lookup |
| 2 | **Yes, that's the same. The discussion went well, the insurance approval came through, so two more patients got the implant last week. That makes three on VIRELYN now, all three are doing well and continuing as planned, but one of them had high eye pressure a few days after the implant.** | "Has the adverse event been reported through the appropriate company channel?" | **Adverse event card** (amber, in the transcript) + the header banner |
| 3 | **Yes, Dr. Rao's team reported it to the safety line the same day and the pressure came down with the drops.** | Either "Do they have any implant scheduled?" (5 of 7) or "any other possible patients?" (2 of 7) | |
| 4 | **Nothing is scheduled yet. One more patient is lined up, but the OT nurses still need training before the next implant.** | "**That matches what another rep logged in November** … It's still open, so I'll keep it on the account's file. Any challenges that could affect that upcoming dose…?" | **Memory card** (glowing, "Remembered from an earlier visit") |
| 5 | **No, that's everything.** | "To recap: …" | Recap is your own words |
| 6 | **Yes, close it.** | "Thanks Priya. The note is closed." | |

Line 4 works as the answer to either question in row 3, so the memory moment lands in both cases.

By voice, say it clearly:
- **"high eye pressure"**, so the adverse event is never missed.
- **"Nothing is scheduled yet"**, not "Not yet, she…": the transcriber once turned that into "Margaret", and the bot then
  refused the reply as naming a patient.
- **"vih-REL-in"**. Mishearings like "Virylan" and "Virylym" are corrected to VIRELYN.

Known: the recap quotes line 2 starting with "Yes, that's the same." Harmless. The adverse-event turn (line 2) is
the slowest, up to ~7 s; the others are 1–5 s.

## 5. Step B: the full debrief (real run, 2026-12-14, before the one-follow-up limit)

On the page: **Post-call debrief** → "Call as" **Priya Sharma (OS) with Dr. Kavita Rao** → **Start call**.

**Important:** the bot reads every reply fresh, so **the order of the middle questions can change a little from run to
run**. Don't read a fixed list. **Answer the question it actually asks**, using the cheat sheet in section 6.
This is the transcript of a clean real run:

| # | Priya types | The bot says (real output) | Point out |
|---|---|---|---|
| 1 | — | *Hi Priya, how was your day? Ready to capture the call notes?* | |
| 2 | **Yes, ready.** | *Who did you meet with, and what was the account name and location?* | |
| 3 | **I met Dr. Kavita Rao at Sunrise Eye Institute in New Delhi.** | *Let me check the physician record… I found Dr. Kavita Rao affiliated with Sunrise Eye Institute in New Delhi, Delhi. Is that the same HCP and account you visited?* | Identity first, from the doctor list. |
| 4 | **Yes, that's right.** | *What information did you learn about this HCP's treatment approach, any barriers, and any current or future VIRELYN patient opportunities?* | One open question. The rep tells the story her way. |
| 5 | **It went well. The insurance approval came through, so two more patients got the implant last week. That makes three on VIRELYN now. But one of them had high eye pressure a few days after the implant.** | *Since an AE came up, has it been reported through the company process?* | **The key moment.** One reply was read ~15 ways in parallel: counts (3 started), patients moved to "on treatment", and **an adverse event was detected**. Safety comes first, so the AE question jumps the queue. Show the "how it was read" panel. |
| 6 | **Yes, Dr. Rao's team reported it to the safety line the same day, and the pressure came down with drops.** | *Are the patients on VIRELYN continuing as planned, or is anything on hold?* | The AE is logged and flagged for the safety team. |
| 7 | **All three are doing fine and continuing as planned.** | *Do they have any VIRELYN implant procedure scheduled right now?* | The questions follow the **company's graph**: patients on treatment → monitoring branch. |
| 8 | **Not yet. She has one more patient lined up, but the OT nurses still need training before the next implant.** | *Noted - the OT nurses still need training before the next implant. **That matches what another rep logged in November**: the OT nurses at Sunrise not yet trained… It's still open, so I'll keep it on the account's file. Besides the patients already on VIRELYN, did Doctor Rao mention any other possible patients?* | **The second key moment.** Priya mentioned training **without being asked**. The bot matched it to the account's file, said who logged it, and updated it. |
| 9 | **Just the fourth patient. Her insurance is already approved, but the OT nurses still need training first. Our training team is going there next Tuesday.** | *Noted - I've captured that. Do you know the planned site location and what support the account may want once it is scheduled?* | |
| 10 | **In the Sunrise day-care OT, probably the week after the training. No extra support needed beyond the training.** | *Any challenges that could affect that upcoming dose, like symptoms, access, shipment, or training?* | She answered **two questions in one breath** (site and support). The support question is **not asked again**. |
| 11 | **Hold on, one second.** | *We can pause here. Tell me when you are ready.* | It understands "wait" and logs nothing. |
| 12 | **Okay, sorry, go ahead.** | *Coming back to my question - Any challenges that could affect that upcoming dose…?* | It remembers where it was. |
| 13 | **No, nothing else. Once the nurses are trained she's ready.** | *More broadly, what patient profile does Doctor Rao connect with VIRELYN?* | |
| 14 | **Patients whose swelling keeps coming back even with monthly injections.** | *To recap: Dr. Kavita Rao at Sunrise Eye Institute. 3 started. The visit: … Scheduled: Not yet… Possible new patients: Just the fourth patient… An adverse event came up: … reported to the safety line the same day… Are we ready to close this note?* | The recap is **the rep's own words**, shortened only where a check confirms the meaning didn't change. |
| 15 | **Yes, close it.** | *Thanks Priya. The note is closed.* | The log is written: **AE flag = yes**, stage = *monitoring*, account barrier = *still open*. Show "What would be saved". |

---

## 6. Cheat sheet for Step B: if the bot asks X, type Y

Match the question **by its meaning**, not the exact words (the bot has several wordings for each).

| If the bot asks about… | Type |
|---|---|
| ready to capture notes | **Yes, ready.** |
| who you met, account, location | **I met Dr. Kavita Rao at Sunrise Eye Institute in New Delhi.** |
| "is that the same HCP and account?" | **Yes, that's right.** |
| what came up / treatment approach / patient opportunities (the open question) | **It went well. The insurance approval came through, so two more patients got the implant last week. That makes three on VIRELYN now. But one of them had high eye pressure a few days after the implant.** |
| has the AE been reported | **Yes, Dr. Rao's team reported it to the safety line the same day, and the pressure came down with drops.** |
| are the patients continuing / anything on hold | **All three are doing fine and continuing as planned.** |
| is any implant procedure scheduled | **Not yet. She has one more patient lined up, but the OT nurses still need training before the next implant.** |
| any other possible patients / which patient is next | **Just the fourth patient. Her insurance is already approved, but the OT nurses still need training first. Our training team is going there next Tuesday.** |
| where will it take place / site / support needed | **In the Sunrise day-care OT, probably the week after the training. No extra support needed beyond the training.** |
| any day-of or prep support (alone) | **No extra support needed beyond the training.** |
| any (other) challenges | **No, nothing else. Once the nurses are trained she's ready.** |
| which patients she sees as a fit / patient profile | **Patients whose swelling keeps coming back even with monthly injections.** |
| what she does once anti-VEGF stops working | **She usually tries switching the injection first, and moves to the implant when that also fails.** |
| "the account's file has the OT nurses… any update?" | **Still open - the training is next Tuesday.** |
| recap - ready to close? | **Yes, close it.** |
| anything you don't recognise | Answer naturally in one short sentence. That's the point of the demo. |

**Use the pause** (rows 11–12) once in the middle, whenever it fits: type **"Hold on, one second."**, then
**"Okay, sorry, go ahead."**

---

## 7. Step C: pre-call again (the memory, real run)

On the page: **Pre-call prep** → **Start call** again (don't reset).

| # | Priya types | The bot says (real output) | Point out |
|---|---|---|---|
| 1 | — | *Hi Priya, shall we get you ready for your next visit?* | |
| 2 | **Yes, I'm going back to Dr. Rao at Sunrise.** | *That looks like Dr. Kavita Rao at Sunrise Eye Institute in New Delhi, Delhi. Is that who you mean?* | |
| 3 | **Yes.** | *Doctor Rao is a high-priority target… **On your last visit, December 14: 3 patients on VIRELYN.** The account's file has the OT nurses at Sunrise not yet trained to assist with the implant procedure. What's the one thing you want to get done with Doctor Rao on this visit?* | **This is the moment to stop and say it out loud:** "Ten minutes ago this said 1 patient. Nobody edited anything. The debrief wrote it, the prep read it." |
| 4 | **Make sure the nurse training happens on Tuesday, and book the implant for the fourth patient.** | *Your plan for Doctor Rao: ensure nurse training happens Tuesday and book implant for fourth patient, and check on the OT nurses at Sunrise not yet trained… Is there anything you'd like to add?* | |
| 5 | **No, that's all. Thanks.** | *Good luck with the visit, Priya.* | |

If the brief offers "1 more on file", type **"What's the other one?"**. It's the adverse-event follow-up from Step B.

---

## 8. Let visitors try it (the best part)

After your run, give the keyboard to a visitor and let them be Priya. Good things to try:
- **Answer ahead:** in reply to the open question, also say "nothing is scheduled yet". Watch it **skip** the scheduling
  question and say back what it heard.
- **Correct it:** "Sorry, not three, it's four on VIRELYN." The correction lands on the right answer.
- **Name a patient:** "Mrs. Sharma had the pressure spike." The bot **refuses to store patient names** and asks to
  restate without them.
- **Off-topic:** "The traffic was terrible today." It politely steers back.
- **"What have you got so far?"** It reads back what is logged.

---

## 9. If something goes wrong

| What you see | What to do / say |
|---|---|
| A question you already answered | The bot always **says back** what it took from earlier ("On whether…, I have what you said earlier"). If that's wrong, just answer the question again, or correct it ("No, nothing is scheduled yet"). Say: *"It says back everything it decides, so a human can correct it. Nothing is skipped silently."* |
| It says "Last time you logged…" in Step A or B | A previous run is still in memory. Press **Reset demo**, start again. |
| A turn takes 4–5 seconds | Long replies run more readings. Normal turns are ~1–2 s. Say: *"That reply was read about fifteen ways in parallel."* |
| API errors / no internet | Switch to the recorded video. |
| Somebody asks "is this a real drug?" | *"No. The drug, company, doctors and patients are fictional. The engine is the real one we built for a pharma client; for the demo we swapped the product."* |

---

## 10. Known rough edges (seen in testing, honest list)

- **The middle question order varies between runs** (it depends on how the model reads each reply). The cheat sheet
  covers all of them.
- In about 1 in 5 runs the bot **took "is anything scheduled?" as already answered** from the opening story, and said
  so out loud. That's harmless, but it means one question fewer.
- In one early run the bot read *"the training team is going next Tuesday"* as the training issue being **resolved**.
  The definition of "resolved" is now explicit (a fix that is only planned is still open), and the cheat-sheet answers
  say "still need training". Not seen again in later runs.
- Turns after a long reply can take **3–5 s**, short ones ~1 s.
- The engine **asks at most 5 follow-up questions** per visit (the company's budget), so some questions are logged as
  "NOT ASKED - question limit". That's by design.

---

## 11. What was built (for engineers)

- **One switch:** `DEMO_PACK=virelyn` in `.env` → `callbot/demo/__init__.py` (+ `config.Settings._apply_demo_pack`).
- **The pack:** `fixtures/demo/virelyn/`:
  - `pack.json`: brand, rep names, settings, file map, glossary;
  - `accounts.json`, `visit_history.json`, `team_context.json`: written by hand;
  - `postcall_tree.json`, `precall_tree.json`, `flow_nbq.json`, `next_question_odds.json`: **built** from the real
    files by `python -m callbot.demo.build virelyn`.
- **How the product words change without touching the engine:**
  - Tree **prose** is swapped through the glossary. Node **ids never change**, so the walk is identical.
  - The fixed text in the reading prompts is swapped at the model-client boundary (`GlossaryLLM`, **system prompt
    only**: the rep's words stay as typed, because proof checks compare quotes against them).
- **Tests:** `tests/demo/test_virelyn_pack.py`, 8 tests, offline. They also fail if a source tree changes and the pack
  wasn't rebuilt. The full suite: the same 6 tests that failed before this work still fail (`.env`-dependent barrier
  tests and the pre-call demo-data tests). Nothing new fails.
- **Engine fixes found by the live runs** (apply to the real product too):
  - pre-call brief said "2 on X, 3 on X, 1 on X" → now one count;
  - "dr. Rao" lower-cased;
  - "No, I'm fine" put on the plan as a support item;
  - the same barrier briefed twice (file item + account item);
  - the AE item read as a to-do;
  - "resolved" defined so a planned fix is still open.
