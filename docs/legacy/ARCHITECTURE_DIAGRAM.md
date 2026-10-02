# Callbot — Solution Architecture (all components)

A single, presentation-ready view of the core solution: the fast per-turn path, the
background reasoning lanes, the once-per-call slow path, and the in-memory GraphRAG hot
cache — with the actual modules and model roles labelled. Rendering/export instructions are
at the bottom.

```mermaid
%%{init: {'theme':'base','themeVariables':{'fontSize':'13px','fontFamily':'Segoe UI, Helvetica, Arial','lineColor':'#90A4AE'}}}%%
flowchart TB
  %% ===================== Edge / client =====================
  REP(["👤 Rep — spoken debrief<br/><i>ASR / TTS · next phase</i>"])
  EP["🌐 HTTP API · FastAPI<br/>/calls · /turn · /turn/stream (SSE) · /end"]

  %% ===================== Fast path =====================
  subgraph FAST["⚡ FAST PATH — every turn · low latency  ·  dialogue_manager.py"]
    direction TB
    C["① Comprehend<br/>turn_classifier · <b>gpt-4.1-nano</b><br/>+ compliance regex backstop"]
    subgraph DEC["② Decide — deterministic policy · NO LLM"]
      direction LR
      MATCH["matcher<br/>lexical"]
      SURF["surfacer<br/>graph-triggered"]
      POL["selection policy<br/>→ BotAction"]
    end
    P["③ Phrase<br/><b>gpt-4.1-mini</b> · streamed"]
    GD["compliance<br/>output guard"]
    C --> DEC --> P --> GD
  end

  %% ===================== Background lanes =====================
  subgraph BG["🔄 BACKGROUND LANES — off the latency path  ·  session.py"]
    direction LR
    R4A["§4a in-call reasoner<br/><b>gpt-4.1-mini</b>"]
    ROLL["rolling extractor<br/><b>gpt-4.1-mini</b>"]
  end

  %% ===================== Per-call slow =====================
  subgraph CALL["🐢 ONCE PER CALL — slow / post-call"]
    direction LR
    AG["agenda generator<br/><b>gpt-5</b> · cached"]
    WB["end-of-call write-back<br/>+ entity resolver · <b>gpt-5</b>"]
  end

  %% ===================== Graph / data =====================
  subgraph GRAPHL["🧠 In-memory GraphRAG · hot cache"]
    direction TB
    GRAPH[("account graph · store.py<br/>HCP → account → barriers / insights<br/>+ history · O&#40;1&#41; indexes")]
    WARM["GraphWarmer · warming.py<br/>LRU+TTL · affinity routing · lazy-warm"]
    LOAD["WorkingSetLoader<br/>jnj / seed"]
    SRC[("upstream data<br/>accounts · HCPs · barriers")]
    SRC --> LOAD --> GRAPH
    WARM --- GRAPH
  end

  %% ===================== Platform =====================
  LLM["🔌 provider-agnostic LLM layer · container.py / config.py (.env)<br/>openai · google · anthropic · mock — swap any role by config"]

  %% ===================== Sinks =====================
  AEQ["🚑 AE safety queue<br/>AESink · fail-open"]
  SINK[("📤 Downstream sink<br/>warehouse / EAI / CRM")]

  %% ===================== Flow =====================
  REP -->|voice / text| EP
  EP -->|utterance| C
  GD -->|reply · SSE tokens| EP
  EP -->|reply| REP

  GRAPH -. context .-> SURF
  GRAPH -. context .-> R4A
  GRAPH -. context .-> AG
  AG ==> GRAPH

  DEC -. between turns .-> R4A
  P -. transcript · every N turns .-> ROLL
  R4A -. propose · next turn .-> DEC
  ROLL -. refresh slots + agenda .-> DEC

  POL -->|AE detected| AEQ
  EP -->|end call| WB
  WB ==> SINK
  WB ==> GRAPH

  LLM -. models .-> FAST
  LLM -. models .-> BG
  LLM -. models .-> CALL

  %% ===================== Styling =====================
  classDef fast  fill:#E8F5E9,stroke:#2E7D32,color:#1B5E20;
  classDef bg    fill:#FFF3E0,stroke:#EF6C00,color:#E65100;
  classDef slow  fill:#E3F2FD,stroke:#1565C0,color:#0D47A1;
  classDef grph fill:#E0F2F1,stroke:#00695C,color:#004D40;
  classDef plat  fill:#F3E5F5,stroke:#6A1B9A,color:#4A148C;
  classDef edge  fill:#FAFAFA,stroke:#607D8B,color:#37474F;
  classDef ae    fill:#FFEBEE,stroke:#C62828,color:#B71C1C;
  classDef sink  fill:#EDE7F6,stroke:#4527A0,color:#311B92;

  class C,DEC,MATCH,SURF,POL,P,GD fast;
  class R4A,ROLL bg;
  class AG,WB slow;
  class GRAPH,WARM,LOAD,SRC grph;
  class LLM plat;
  class REP,EP edge;
  class AEQ ae;
  class SINK sink;

  style FAST   fill:#F1F8E9,stroke:#2E7D32;
  style DEC    fill:#FFFFFF,stroke:#2E7D32,stroke-dasharray:4 3;
  style BG     fill:#FFF8E1,stroke:#EF6C00;
  style CALL   fill:#E8EAF6,stroke:#1565C0;
  style GRAPHL fill:#E0F2F1,stroke:#00695C;
```

### Legend

| Colour | Band |
|---|---|
| 🟩 Green | **Fast path** — runs on every turn, low latency (comprehend → decide → phrase) |
| 🟧 Amber | **Background lanes** — §4a reasoning + rolling extraction, off the latency path |
| 🟦 Blue | **Once per call** — agenda generation (cached) + end-of-call write-back |
| 🟦 Teal | **GraphRAG** — in-memory account graph + hot cache / warming + loaders |
| 🟪 Purple | **Platform** — provider-agnostic LLM layer (swap any model via `.env`) |

- **Solid arrows** = request/data flow. **`==>`** = write/enrich. **Dotted** = reads context /
  background propose-and-consume. **Dashed box** = the no-LLM deterministic policy.

---

## How to render / export an image

Mermaid is plain text; pick whichever is easiest:

**1. Mermaid Live Editor (no install — best for a quick, crisp export):**
- Go to **https://mermaid.live**, paste the code block above.
- Export **SVG** (vector — scales perfectly in PowerPoint / Google Slides / Keynote) or **PNG**.

**2. VS Code:** install the *"Markdown Preview Mermaid Support"* extension, open this file,
open Preview (`Ctrl+Shift+V`). Right-click the diagram to copy/save the image.

**3. GitHub / GitLab:** push the repo — they render Mermaid in `.md` automatically.

**4. CLI → PNG/SVG locally (Node is installed here):**
```bash
npx -p @mermaid-js/mermaid-cli mmdc -i docs/legacy/ARCHITECTURE_DIAGRAM.md \
    -o docs/legacy/architecture.svg -b transparent -t neutral
# or PNG at 2x for slides:
npx -p @mermaid-js/mermaid-cli mmdc -i docs/legacy/ARCHITECTURE_DIAGRAM.md \
    -o docs/legacy/architecture.png -b white -t neutral -s 2
```

> Tip for client decks: export **SVG** and paste into the slide — it stays sharp at any zoom.
> If you want a fixed raster, PNG at scale `-s 2` (or `-s 3`) is high-resolution.
