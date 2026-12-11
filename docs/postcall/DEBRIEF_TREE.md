# How the tree decides the next question: one example

This continues the example in `DEBRIEF_ARCHITECTURE.md`. It is taken from a real run on the live models.

- **Visit:** Carlos saw Dr. Victor Almeida at Riverbend Surgery Center.
- **On the account's file:** another rep logged in August that there is *no buy-and-bill set up*.
- **The open question:** *"What did you learn about this HCP's treatment approach, any barriers, and any INLEXZO
  patient opportunities?"*
- **The rep said:** *"hold on - okay, he's on INLEXZO, but he had some bladder pain after the last insertion"*

## Before and after this reply

```mermaid
flowchart LR
    subgraph BEFORE["Questions BEFORE the reply"]
        direction TB
        b1["✓ Who you saw"]
        b2["✓ Confirm the doctor"]
        b3["▶ The visit (open question)"]
        b4["Patients?"]
        b5["Which patients fit"]
        b6["What after BCG fails"]
        b7["Update on buy-and-bill<br/><i>account file</i>"]
        b8["Route instead of buy-and-bill<br/><i>account file</i>"]
        b9["Recap"]
    end

    R(["hold on - okay, he's on INLEXZO,<br/>but he had some bladder pain<br/>after the last insertion"])

    subgraph KNOWN["What the bot now knows"]
        direction TB
        k1["Side effect reported by the rep"]
        k2["1 patient, on treatment"]
        k3["The visit question is answered"]
    end

    subgraph AFTER["Questions AFTER the reply"]
        direction TB
        a1["▶ Has the side effect been reported?<br/><b>NEW, asked now</b>"]
        a2["Is the patient continuing? <b>NEW</b>"]
        a3["Is the next insertion scheduled? <b>NEW</b>"]
        a4["Any other possible patients? <b>NEW</b>"]
        a5["Where, and who helps? <b>NEW</b>"]
        a6["Any other challenge? <b>NEW</b>"]
        a7["Which patients fit"]
        a8["Update on buy-and-bill"]
        a9["Route instead of buy-and-bill"]
        a10["Recap"]
        x1["✗ Patients? <i>no longer needed</i>"]
        x2["✗ What after BCG fails <i>dropped</i>"]
    end

    BEFORE --> R --> KNOWN --> AFTER
```

## The four rules that made this decision

```mermaid
flowchart TB
    K[("What the bot now knows<br/>side effect · 1 patient on treatment")]

    K --> R1{"1. Is there an urgent event?"}
    R1 -->|"yes: side effect"| D1["'Has it been reported?' jumps to the front<br/>and the safety team is told now"]

    K --> R2{"2. Where do the patients stand?"}
    R2 -->|"1 on treatment, nobody else"| D2["The on-treatment branch opens:<br/>continuing? · scheduled? ·<br/>other patients? · where and who helps? · other challenge?"]
    R2 -->|"patients are now known"| D3["'Patients?' is no longer needed"]

    K --> R3{"3. Has the rep already answered<br/>any of these? (look ahead)"}
    R3 -->|"not yet"| D4["They stay in the queue.<br/>Each is checked again before it is asked."]

    K --> R4{"4. Anything open on the account file?"}
    R4 -->|"buy-and-bill, not raised by the rep"| D5["Kept for the end of the call,<br/>just before the recap"]

    D1 --> N(["Next line:<br/>'Since an AE came up, has it been<br/>reported through the company process?'"])
```

**What to notice**

- **Nobody chose the branch.** One sentence about a patient on treatment opened five new questions. A rep who said
  "no patients right now" would have opened a different branch with different questions.
- **Safety comes first.** The side-effect question is asked before the branch questions. The report goes to the safety
  team on this turn, not at the end of the call.
- **Nothing is skipped silently.** Questions are only skipped when the rep has already answered them, and the bot then
  says back what it heard. Here nothing was answered yet, so everything stays queued.
- **The account file waits.** The rep didn't mention buy-and-bill, so the bot raises it at the end. Had the rep
  mentioned it, it would have been matched to the file straight away, as in Example 1 of
  `client_debrief_examples.md`.
