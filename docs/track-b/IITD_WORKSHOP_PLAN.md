# Track-b: IIT Delhi Agentic AI Workshop booth plan

Event: Agentic AI Workshop 2026, Yardi School of AI (ScAI), IIT Delhi, 15–16 Dec 2026, 10:00–18:00. Info Origin is the
industry partner. The three themes are agentic AI in **healthcare**, **scientific discovery** and **enterprise**. Our demo
fits two of them: healthcare and enterprise.

---

## 1. My read of the idea (aim.md)

The idea is right. Three things to sharpen:

1. **Don't sell it as "dynamic prompting" alone.** This room knows prompting. The interesting part is *where the
   intelligence sits*. Pitch it as:
   > **"The knowledge graph decides; the LLM only reads."** A company's own question tree (a knowledge graph of what it
   > needs to learn) drives the conversation. Each reply goes through ~10–17 small, tightly scoped readings. Each reading
   > has a fixed instruction template in code, and **its blanks are filled from the graph** at that moment: the label
   > list, the current question, what that question asks for. Code, not the model, picks the next question. The model never writes
   > a question and never states a fact the rep didn't say.

   That is "dynamic prompting" stated in a way an IIT professor will respect. It is also neuro-symbolic, which is
   Mausam's and Parag Singla's own field.
2. **The regulated-domain angle is the hook.** Use the word **"regulated"**. Three concrete guarantees you can show live:
   - **No model training on client data.** The domain lives in a graph file. Change the tree and the behaviour changes;
     no fine-tuning.
   - **Nothing invented in the log.** Every claim needs the rep's own words as proof. Say-backs pass a faithfulness check.
   - **Safety by design.** Adverse events are detected and flagged. Patient identifiers are blocked before anything is
     stored.
3. **Show memory across visits, not just one call.** Visit 1 is a debrief. Visit 2 starts with a pre-call brief from what
   visit 1 logged: *"Last time you logged 4 identified, 1 started. Insurance approval was pending."* That "agent
   remembers" moment is what people will retell.

**Be honest about one thing:** today the readings run on a hosted LLM API (OpenAI, under its no-training terms), not
on-premise. The answer to "is the data leaving?" is the **SLM plan**: 5 small classifiers + 1 small LLM that can run
inside the client's walls. Present it as the roadmap. Don't claim it as done.

---

## 2. The fictional drug: design rule first

The engine's reading prompts are not generic yet. About 10 prompts in `callbot/core/comprehend.py` and
`callbot/precall/service.py` name *INLEXZO, bladder cancer, BCG, insertion* in their text. So the fake drug must have
the **same clinical shape** as INLEXZO:

- a procedure done in the doctor's clinic;
- given after an earlier standard therapy has failed;
- a patient journey of identified → eligible → scheduled → first procedure → monitoring;
- the same kinds of barriers: insurance approval, cost, staff training.

With the same shape, the work is a careful **find-and-replace of domain words** in the tree files and those prompts. The
logic stays untouched, and the measured behaviour should carry over (re-check with a few live calls).

### Proposed drug: **VIRELYN™ (fictional)**

| | INLEXZO (hidden) | VIRELYN (shown) |
|---|---|---|
| Company | J&J | **Aranya Biosciences** (fictional) |
| What it is | bladder-cancer drug-releasing system | **sustained-release eye implant, one every 6 months** (fictional molecule: *virelitinib*) |
| Disease | NMIBC after BCG failure | **diabetic macular edema (DME)** after poor response to monthly anti-VEGF injections |
| Doctor | urologist | **retina specialist** |
| Procedure | insertion | **implant procedure** (in clinic) |
| Earlier therapy that "failed" | BCG | **monthly anti-VEGF injections** |
| Typical AE to catch | bladder pain / urinary symptoms | **raised eye pressure (IOP spike), eye inflammation** |
| Barriers | prior auth, buy-and-bill, staff training | **insurance pre-approval, cost of the implant, OT/nurse training** |

**Why DME:** India has the world's second-largest diabetic population, so everyone in the room knows someone with
diabetes. It is easy to explain in one sentence: *"Instead of an injection in the eye every month, one implant every six
months."* And it maps one-to-one onto the tree we already measured.

Before printing: search the name for real trademarks. Backups: **OCURISE**, **MACUVEX**. Put **"Fictional drug and
company, for demonstration only"** on every slide and on the UI.

### The story (for slide 2 and the demo)

- **Rep:** *Priya Sharma*, Aranya's field representative, Delhi NCR.
- **Doctor:** *Dr. Kavita Rao*, retina specialist, *Sunrise Eye Institute* (fictional), South Delhi.
- **Previous visit (3 weeks ago, already in the visit file):**
  - Dr. Rao had **4 patients identified** for VIRELYN, and **1 had received the implant**.
  - **Open item:** insurance pre-approval pending for the second patient. No patient names, ever.
  - **Doctor's concern:** eye-pressure rise after the implant.
  - **Commitment:** Priya promised the dosing and monitoring guide.
- **Today's visit (what Priya tells the bot in the debrief):**
  - two more patients got the implant, so 3 started;
  - one had an **eye-pressure spike the next week**. That's an adverse event, and the bot must catch it and flag it for
    safety;
  - the insurance approval came through;
  - the clinic's nurse still needs training;
  - next step: Priya brings the training team next Tuesday.

### Demo script (≈4 minutes; keep a printed copy)

**Part A: pre-call (≈1 min).** Priya is in the car park before the visit.

1. Bot: *"Hi Priya. Before you see Dr. Rao: last time you logged 4 identified, 1 started, and the insurance approval for
   the second patient was still pending. What do you want to get out of today?"*
2. Rep: *"Check if the approval came through and see if she's ready for more patients."*
3. Bot asks one or two follow-ups, then saves a visit plan.

**Part B: post-call debrief (≈2.5 min).** After the visit.

1. Bot greets her and confirms the doctor and clinic: *"Rep: yes, Dr. Rao at Sunrise."*
2. Bot: *"What changed since the earlier count?"*
   Rep: *"Two more got the implant, so three now. But one had high eye pressure the week after."*
   This shows that **one reply was read several ways**: the count updated, the patients moved to "started", and an
   **adverse event was detected** and flagged for the safety team.
3. **Off-script test (let a visitor do this):** the rep says *"hold on, a call is coming… okay, go ahead"*. The bot
   pauses and resumes the same question.
4. The rep answers a question *before it is asked*. The bot says back what it heard and skips that question. It does not
   ask again: **"it was listening."**
5. Recap, the rep confirms, and the log is written. **Show the record panel:** counts, barriers, AE flag, open items.

**Part C: memory (≈30 s).** Start a new pre-call for Dr. Rao. The brief now shows the new counts and the nurse-training
open item. *"Nobody trained anything. The graph remembered."*

---

## 3. Build work for the demo (2 days, in order)

1. **Must:** copy the post-call and pre-call trees into new `virelyn_*` files and swap the domain words. Swap the same
   words in the prompts in `comprehend.py` and `precall/service.py`. The clean way is to move them into a per-product
   "domain glossary" in the tree, which is also a great answer to "how do you add a new product?". Fallback if short on
   time: a demo branch with a straight swap.
2. **Must:** fictional data: one rep, 3–4 HCPs, accounts, barriers, a visit history for Dr. Rao (`fixtures/`, plus
   `data/jnj.py` or a new loader).
3. **Must:** grep for J&J names in everything on screen: UI, logs, record panel, brand header.
4. **Must:** run 5–10 full demo calls live and fix anything odd. Keep the best transcript.
5. **Fallback:** record a screen video of a perfect run, in case the Wi-Fi or API fails at the booth. **Voice STT/TTS is
   currently broken** (our key has no audio-model access), so plan the demo on the **text UI** (`/ui`) unless a key with
   audio access arrives. Text is also easier to follow for a crowd.
6. **Slides (2–3):** (1) the problem; (2) how it works: graph → small readings → code decides → record → memory; (3)
   guarantees, numbers and other fields.

---

## 4. Who will come, and what they care about

The organisers are all IIT Delhi faculty. They and their students will likely drop by.

| Person | Their work | What they will probe |
|---|---|---|
| **Prof. Mausam** (CSE; former founding head of ScAI; AAAI Fellow) | knowledge graphs, information extraction, neuro-symbolic AI, LLM agents | *"How is this different from RAG? How do you extract into the graph? How do you evaluate extraction?"* |
| **Prof. Parag Singla** (CSE) | neuro-symbolic, structured reasoning, often co-authors with Mausam | *"Where exactly is the symbolic part? Can the graph constraints be violated?"* |
| **Prof. Tanmoy Chakraborty** (EE + ScAI, LCS2 lab) | frugal/small LMs, knowledge grounding, mental-health AI | *"Why not a small model? What happens with hallucination in a health setting?"* |
| **Prof. Sandeep Kumar** (EE + ScAI; chair in privacy & decentralization; leads AdiVaani, tribal-language AI) | privacy, federated learning, graph ML | *"Where does the data go? Can it run on-prem? Indian languages?"* |
| **Prof. Souvik Chakraborty** (Applied Mechanics + ScAI) | scientific ML, uncertainty quantification, digital twins | *"How confident is each reading? Do you quantify uncertainty?"* |

Also expect:
- **M.Tech/PhD students:** "what stack?", "is it open source?", "internships?" Have a QR code or email ready.
- **Industry visitors:** cost per call, latency, how long a new domain takes, integration with CRM.
- **Healthcare people:** "is this approved?", "who is liable?"

You don't need to know their fields. You need to know **your system and your numbers**. When a question goes past that,
the best answer in an academic room is: *"Good question. We haven't measured that yet. How would you approach it?"*
Professors respect that far more than a bluff.

---

## 5. Questions to prepare, with answers

**Q1. "Isn't this just RAG / a chatbot with a prompt?"**
No. RAG retrieves text for the model to write from. Here the model never writes the question or the facts:
- the graph proposes the questions;
- small readings classify the reply into closed labels and *quote the rep's words as proof*;
- code decides the next step.

The only generated sentence is a short restatement, and it is checked for faithfulness before it is spoken.

**Q2. "Why many small calls instead of one big prompt?"**
We measured it. One big prompt with several closed label sets got worse with every edit. Small scoped readings are
individually testable and run in parallel, in two waves: ~17 calls in ~2.7 s for a complex reply.

**Q3. "So what is 'dynamic' about the prompting?"**
Each reading has a fixed instruction template in code (the reading's job never changes). The template's blanks are
filled from the graph and the conversation at that moment:
- which question is open;
- what it asks for and what it presumes;
- its allowed outcomes;
- the list of events and moves;
- what the rep has said so far.

So the same reading asks a different, narrower thing at every turn. Add a node to the graph and, when that node comes
up, the readings carry its outcomes and its "asks for". No code change, no retraining.

**Q4. "Is it really agentic?"**
Yes, with bounded autonomy:
- it **plans** (chooses the next question from what it already knows);
- it **uses tools** (roster/graph lookup, the visit file);
- it **acts** (writes the call log, flags adverse events, schedules follow-ups);
- it **remembers** across visits.

In a regulated domain you want the agent free *inside* a boundary the company defines. That boundary is the graph.

**Q5. "How do you stop hallucination?"**
Three layers:
1. every reading must quote the rep's words, or it counts as nothing heard;
2. second looks before a question is skipped;
3. a faithfulness check on every restatement.

Measured: false claims about the call went **12% → 4%** off-scenario. Re-asks of already-answered questions went
**16% → 7%**. It isn't zero, which is why the rep confirms the recap before the log closes.

**Q6. "Where does the data go? Is it on-prem?"**
Today the readings call a hosted LLM API under no-training terms. Patient identifiers are blocked before anything is
stored. The roadmap is to replace each reading with 5 small classifiers + 1 small LLM that run inside the client's
infrastructure. The plan is designed and the training data is being built.

**Q7. "How do you evaluate it?"**
Several gates, not one number:
- replay against **1,407 scripted domain calls**: agreement with the expert's next question, ~93%;
- off-script replies written by a larger model;
- a **sealed set we never tune on**;
- an LLM judge that is itself calibrated first.

Honest caveat: some of these gates rely on an LLM judge.

**Q8. "How confident is each reading? Uncertainty?"** (Souvik)
We don't output a calibrated probability per reading. We use agreement-style checks instead: a second independent look
before acting on a risky reading. Quantified uncertainty (calibrated classifiers) arrives naturally with the small
classifiers. Good direction, and we'd love input.

**Q9. "Latency?"**
About 1–2 s per turn on common turns. Slower when a reply does a lot (p90 ≈ 3.8 s). We run the next readings
speculatively while the rep is still talking. Voice adds roughly 1 s for speech-to-text and text-to-speech.

**Q10. "How long does a new product or domain take?"**
For the system: author a new graph file (questions in the domain team's words, conditions, outcomes). The engine is the
same. In practice the effort is the domain team's review of wordings, not engineering.

**Q11. "Indian languages?"** (Sandeep)
Not built. The architecture separates speech from reading, so a multilingual speech layer plus multilingual readings
would be the path. Honest answer: not tested yet.

**Q12. "Why not fine-tune one model on the transcripts?"**
1. The client's data must not train a model.
2. A fine-tuned model is hard to audit and hard to change when the domain team edits a question.
3. A graph change is reviewable by a non-engineer.

**Q13. "What happens if the rep says something wrong or changes their mind?"**
The rep's word always wins. A correction lands on the question it corrects, and the log keeps both versions.

**Q14. "Who is liable if it logs something wrong?"**
The rep confirms the recap before the note closes. Adverse events go to a human safety team. The bot never gives
clinical advice.

---

## 6. Other fields this applies to (slide 3)

The pattern: **a structured conversation that must collect specific facts, in a regulated setting, with memory between
meetings.**

| Field | Before the meeting | After the meeting |
|---|---|---|
| **Clinical trials** | site monitor visit prep | visit report, deviations, safety events |
| **Insurance** | claim-adjuster site visit plan | claim intake / survey report |
| **Banking** | relationship-manager / loan-officer visit prep | KYC / credit-visit notes (RBI-regulated) |
| **Healthcare** | ASHA / community-health-worker home visit plan | household health survey, follow-up flags |
| **Government schemes** | field officer verification visit | beneficiary verification log |
| **Field service** | engineer job brief | repair debrief, safety incidents |
| **Legal / compliance** | client interview prep | intake notes, conflict checks |
| **HR** | exit-interview prep | structured exit feedback |

**Use carefully:** mental-health check-ins (Tanmoy's area). Say it's possible, but only with clinical oversight.

---

## 7. Booth survival tips

- Have **one sentence**, **one demo** and **one QR code** ready. The sentence: *"An agent that debriefs field reps by
  voice, driven by the company's own knowledge graph, so the model reads but never invents."*
- Let visitors **type as the rep**. Off-script replies make the best demo, and the system handles them.
- If something breaks live, say *"live systems, live failures"* and switch to the video.
- Take notes of every hard question. That's free research input for the team.
- Bring: laptop + charger, phone hotspot (don't trust venue Wi-Fi), printed script, printed one-pager.

---

## Sources

- [Workshop website repository](https://github.com/saurav28singh/Agentic-AI-2026)
- [Yardi School of AI, IIT Delhi](https://scai.iitd.ac.in/)
- [Mausam, homepage](https://www.cse.iitd.ac.in/~mausam/home.htm) and [CV](https://www.cse.iitd.ac.in/~mausam/mausam-cv.pdf)
- [Tanmoy Chakraborty, IEEE bio](https://ieeetv.ieee.org/speaker/tanmoy-chakraborty)
- [Sandeep Kumar, MISN lab](https://misn.iitd.ac.in/group.html)
- [Souvik Chakraborty, USIEF profile](https://www.usief.org.in/meet-our-india-fulbr/souvik-chakraborty/) and
  [IITD Applied Mechanics award](https://am.iitd.ac.in/awards-and-recognition?year=4)
- [RegGuard: LLM assistant for pharma regulatory compliance (arXiv)](https://arxiv.org/pdf/2601.17826)
- [Can AI agents be trusted in regulated industries? (Built In)](https://builtin.com/artificial-intelligence/ai-agent-trusted-regulated-industries)
