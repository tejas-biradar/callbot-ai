# Call-Logging Voice Assistant — Simple Overview

**What it is:** A voice assistant that lets sales reps log their doctor visits by just talking, instead of filling in forms.

---

## The problem we are solving

After a rep visits a doctor, they need to record what happened. Typing it into a form is slow and boring, so it often gets done badly or skipped.

A talking assistant can fix this — but only if it is two things at once:

- **Fast.** If it is slow or talks over the rep, they stop using it quickly.
- **Interesting.** If it asks the same boring questions every time, reps get bored and quit after a while.

So the whole design is about being **fast** *and* **interesting** at the same time.

---

## The big idea

Use **two helpers** instead of one, with a **shared memory** in the middle that both of them use:

- A **slow, smart helper** that thinks hard — but does its thinking *before* the call, when no one is waiting.
- A **fast, simple helper** that does the live talking *during* the call.

---

## The picture

```mermaid
flowchart TB
  subgraph SLOW["Slow helper — runs after the visit, off the call"]
    LLM["Bigger model<br/>thinks about the doctor's history"]
    EXT["Tidy-up step<br/>turns the chat into clean notes"]
  end

  STORE[("Shared memory = in-memory GraphRAG<br/>what we know + ready-made questions")]

  subgraph FAST["Fast helper — the live conversation"]
    ASR["Rep speaks<br/>speech to text"]
    DM["Conversation guide<br/>picks the next question"]
    SLM["Small model<br/>says it out loud"]
  end

  LLM -- "writes ready-made questions" --> STORE
  EXT -- "adds the new notes" --> STORE
  STORE -- "gives context + questions" --> DM
  ASR --> DM
  DM --> SLM
  SLM -- "next question" --> ASR
```

_The **middle box is the in-memory GraphRAG** — the fast shared memory that both helpers read from and write to._

---

## How it works, in plain words

There are three parts.

**1. The shared memory (the middle box) — this is the in-memory GraphRAG.**
This holds everything we know about each doctor: past visits, promises that are still open, which products have been talked about, and a ready-made list of good questions to ask next time. It is kept in fast memory so it can be read instantly.

**2. The slow, smart helper (the top).**
Right after a visit ends, it looks back over that doctor's history and writes down the best questions to ask *next* time. It saves that list into the shared memory. Because this happens after the call, it does not matter that it is slow — no one is waiting.

**3. The fast, simple helper (the bottom).**
During the live call it only does easy things, over and over:

- listens to the rep and turns speech into text,
- picks the next good question from the ready-made list,
- says it out loud in a natural way,
- then listens again.

Because it never has to think hard, it stays fast.

---

## Why it is fast

The hard thinking is already finished and saved *before* the call even starts. During the call, the assistant only has to **pick** a question and **say** it — and that takes only a moment. So the conversation feels instant.

---

## Why it stays interesting

The questions come from each doctor's own history, not from a fixed script.

Instead of always asking *"Did you discuss any products?"*, it can ask something like *"Last time Dr. Sharma wanted the comparison data before deciding — did you get to share it?"*

No two doctors have the same history, so the questions are naturally different every time. And every new visit makes the next set of questions a little smarter.

---

## What we watch

We pay attention to two simple things:

- Did the rep give us all the details we need?
- Are reps still using it over time?

We do **not** measure "did the rep follow our exact questions." Reps can answer in their own order and their own words — that is fine, as long as the important details get captured.

---

## Staying safe

- If a rep mentions a possible side effect, the assistant flags it so it reaches the right team.
- The assistant only reflects back what was said. It never gives medical advice or makes claims about products.

---

## How we will build it

1. **First:** the live talking assistant with basic questions, plus the shared memory.
2. **Next:** add the smart helper that creates clever, history-based questions.
3. **Then:** add reports and tuning to make it even faster and sharper.

---

*Still to decide: where the finished visit records are kept for the long term, since the shared memory above is fast but temporary.*
