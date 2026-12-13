# Track-b booth: slide idea (4 slides). Draft for approval before it becomes a PPT

**Audience:** IIT Delhi students, researchers and faculty walking past a booth. They know AI well, but they don't
know pharma. They will read each slide for **5–10 seconds** while you talk, or while the demo runs next to it.

**Rule for every slide:** one message, at most ~25 words of text on screen, one picture. Everything else is
what **you say**, which is written below each slide as "Say".

**The thread through all 4 slides:** *"The language model understands. The company's map decides."*

---

## Slide 1: The problem: talk is easy, the record must be right

**Title:** *After every doctor visit, a sales rep must log what happened, and in pharma the log is regulated.*

**Picture:** on the left, a rep in a car talking into a phone. On the right, the clean record it becomes:

```
 "It went well... two more got the implant...      ->   Patients on VIRELYN: 3
  one had high eye pressure after..."                   Adverse event: YES -> safety team
                                                        Open issue: OT nurse training (still open)
                                                        Next step: implant for 4th patient
```

**Three small tags under it:**
- Must **never invent** a fact
- Must **always catch** a side effect
- Must be **fast**: a conversation, not a form

**Say:** "Reps hate forms, so they log little. A plain chatbot is pleasant, but it can make up a fact or miss a side
effect, and in a regulated industry either one is a real problem. So the question we worked on: how do you get the
ease of talking and the safety of a form?"

---

## Slide 2: How it works: the LLM reads, the map decides (neuro-symbolic)

**Title:** *The language model understands. The company's map decides.*

**Picture:** one flow, left to right:

```
 Rep's reply ──► 15 small, parallel "readings"  ──►  Record (what is KNOWN)  ──►  Company's map  ──►  Next question
                 (LLM: did it answer? any side        counts, side effects,        (a tree written       (the company's own
                  effect? which patient stage?         open issues, the rep's       by domain experts)    wording, never
                  is that a correction? "wait"?)       own words as proof)                                LLM-written)
                         NEURAL                              SYMBOLIC                    SYMBOLIC
```

**Three tags:**
- Many **small questions** to the model, not one big prompt
- Every claim must **quote the rep's own words**, or it isn't stored
- The model **never writes the question**; it only phrases "Noted - …"

**Say:** "We don't ask one big model 'what should I say next?'. We ask it fifteen small, narrow questions at once,
like 'did this reply mention a side effect?', and the answers fill a record. The record plus the company's map picks
the next question. Adding a topic means adding a node to a JSON file, not retraining or rewriting a prompt."

*(Analogy if someone asks: "An office. The model is a team of clerks who each check one thing on the form. The
manager with the rulebook decides what to ask next.")*

---

## Slide 3: Why trust it: guarantees and measured numbers

**Title:** *We measure it, and we built it to be checked by a person.*

**Picture:** 4 big number tiles (the numbers are from our gates; **double-check the latest before printing**):

| Tile | Number | One line under it |
|---|---|---|
| False claims about the call | **12% → ~3–4%** | after making every assumption a checked condition |
| "Asks as if it didn't hear" | **16% → ~5–7%** | after giving it a memory of the whole conversation |
| Next question matches the experts' scripts | **~93%** (96% counting allowed skips) | replayed on 1,400 expert-written calls |
| Typical turn | **~1–2 s** | the readings run in parallel; slower ones are pre-started |

**Strip at the bottom:** *Nothing is skipped silently: everything it decides, it says back, so a person can
correct it.*

**Say:** "We don't trust our own tests. Some test sets are sealed: we only report them and never tune on them. A
bigger model plays the rep and judges every line. And when the bot decides something on its own, it says it out
loud, so the human is always the final check."

---

## Slide 4: Try it, and where else this works

**Title:** *Try it: you are the sales rep.*

**Left half:** a QR code to the demo screen or a short video, and the 3-step demo strip:

```
  Before the visit         After the visit            Before the next visit
  "Here's what's open" ──► "Tell me how it went" ──► "Last time: 3 patients on VIRELYN"
     (pre-call brief)        (debrief + safety)          (it remembered)
```

**Right half: same engine, other fields.** It works wherever a conversation must turn into a correct record:
- **Healthcare:** nurse handover, patient follow-up calls
- **Insurance:** claim intake
- **Field service:** technician visit reports
- **Banking:** compliant KYC / complaint calls
- **Education:** structured viva / interview notes

**Footer:** *VIRELYN, Aranya Biosciences and all doctors are fictional. Built by Info Origin.*

**Say:** "Here it's pharma, but the idea is general: a conversation on one side, a record you must be able to trust
on the other. Change the map, and it's a different domain. Want to try being the rep?"

---

## Optional 5th slide (only if there is a screen loop)

A looping 60-second **screen recording of Step B** with the "how it was read" panel open, and captions:
"Side effect caught" → "Matched to another rep's note" → "Didn't ask again" → "Wait… go ahead".

---

## Design notes for the PPT

- **Colours:** one calm colour (deep teal or navy) plus **one alert colour only for the side-effect tag**. White
  background; it reads better on booth screens in daylight.
- **Font:** big. Titles 36–40 pt, body ≥ 24 pt. If it doesn't fit, cut words.
- **No J&J / INLEXZO / real drug names anywhere.** Use the "fictional" footer on every slide.
- **No architecture jargon on screen** ("wave 1", "fold", "hear-ahead"). Keep those for the Q&A sheet in
  `IITD_WORKSHOP_PLAN.md`.
- Use **Info Origin + IIT Delhi Yardi School of AI** logos only if the organisers allow it.

## Decisions for you

1. 4 slides, or 3 (merge 3 into 2)?
2. Show the numbers (slide 3) or keep it qualitative? The numbers are strong with this crowd, but each needs one
   last check against the latest gate runs.
3. QR to a live demo link, or only a video? The API has no login, so a public link needs care. A video is safer.
