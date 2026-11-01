# How the debrief understands a rep's reply

## The big picture

```mermaid
flowchart LR
    U([Rep says something]) --> C["UNDERSTAND<br/>several small AI checks<br/>run at the same time"]
    C --> R[("What the bot<br/>now knows")]
    R --> D["CHOOSE the next question<br/>from the question tree<br/>(fixed rules, no AI)"]
    D --> S["SPEAK<br/>an approved wording"]
    S --> B([Bot replies])
```

The AI only **understands** what the rep said. The question always comes from the tree that the domain team wrote.

## Understanding one reply

The rep's reply is sent to several small AI checks **at the same time**. Each check answers one simple question about
the reply. Their answers are then put together into what the bot now knows.

Example. The bot asked the open question: *"What did you learn about this HCP's treatment approach, any barriers, and any INLEXZO patient opportunities?"*
The rep said: *"hold on - okay, he's on INLEXZO, but he had some bladder pain after the last insertion"*

```mermaid
flowchart TB
    U(["hold on - okay, he's on INLEXZO,<br/>but he had some bladder pain after the last insertion"])

    U --> E["Anything urgent?<br/><b>yes: a side effect</b>"]
    U --> M["What is the rep doing?<br/><b>answering</b>"]
    U --> W["Still waiting?<br/><b>no, ready again</b>"]
    U --> P["Which patients, and where?<br/><b>1 patient, on treatment</b>"]
    U --> A["Did it answer the question?<br/><b>yes</b>"]
    U --> L["Does it answer a later question?<br/><b>no</b>"]

    E --> K[("What the bot now knows")]
    M --> K
    W --> K
    P --> K
    A --> K
    L --> K

    K --> AE["Side effect sent<br/>to the safety team now"]
    K --> NEXT["Next: 'Since an AE came up, has it<br/>been reported through the company process?'"]
    K -. while the next question is chosen .-> HA["Look ahead: has the rep<br/>already answered the<br/>questions coming up?"]
```

- The checks run **in parallel**, so the rep doesn't wait for one after another.
- **Look ahead** starts as soon as the first answers are back. It checks whether the rep has already answered the next
  questions, so those are skipped and said back instead of asked again.
- If a check finds something risky, for example a question it wants to skip, a **second check** confirms it first.

## The same turn, as the engineers see it

```mermaid
flowchart LR
    U([Rep utterance]) --> C

    subgraph C["Comprehend: several small LLM calls in parallel"]
        direction TB
        W1["Wave 1<br/>classify the reply:<br/>event (AE, hold on) · move · answer ·<br/>patients · identity"]
        W1 --> W2["Wave 2, only if needed<br/>second looks · restatement check"]
        W1 -. starts early .-> HA["Hear-ahead<br/>what the rep already said<br/>to the likely next question"]
    end

    C --> R[("Visit record<br/>what is known")]
    R --> D["Decide<br/>the tree proposes the next question,<br/>hear-ahead skips what is already answered"]
    D --> S["Say<br/>approved wording + say-back,<br/>compliance check"]
    S --> B([Bot reply])
    R -. end of call .-> W["Save the visit note,<br/>account file, AE to safety"]
```

"Wave 1" is the set of checks in the diagram above. "Wave 2" is the second checks. "Hear-ahead" is the look ahead.

## The training plan: six small models

Today each check runs on a general AI model (an LLM). The plan in `training_data/` replaces them with six small models
trained for these jobs:

| Planned model | The checks it would do |
| --- | --- |
| 1 Reply act | What is the rep doing? Still waiting? |
| 2 Question matcher | Did it answer the question? Does it answer a later one? |
| 3 Identity | Which doctor and account? Is the roster match right? |
| 4 Checker | The second checks |
| 5 Safety events | Anything urgent? (side effect, patient name, asked to wait) |
| 6 Small LLM | Look ahead, what to say back, which patients and where |

The answers each model can give come from the question tree, for example the list of urgent events or the patient
stages. Client feedback is still changing the tree, so training is paused until it settles.
