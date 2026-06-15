# web/ — Callbot "Mission Control" demo UI

A React + Vite cockpit that visualizes the callbot two-speed architecture live:
**Conversation** (streaming product UX) · **GraphRAG** (the hot in-memory account graph,
nodes light up as the bot retrieves) · **Engine Room** (latency timeline — fast path vs
background lanes) · **Wire** (live backend transaction feed).

## Decoupled by design

This UI is **colocated but completely decoupled** from the Python service:

- It is a self-contained npm app. It talks to the backend **only over HTTP** (the existing
  `callbot.apps.api` endpoints + two additive read-only ones: `GET /calls/{id}/graph`,
  `GET /trace`). It imports no Python and shares no process.
- **To strip it out entirely, delete this `web/` folder.** The backend is unaffected.
- The backend's live-tracing support is isolated and opt-in: it lives in one module
  (`callbot/apps/trace.py`) and is injected via `build_system(..., llm_wrapper=...)`, which
  **defaults to `None`** (no tracing). Removing the UI and the two endpoints leaves the
  pipeline byte-for-byte unchanged; the 224 offline tests never touch any of it.

## Run

```bash
# 1. start the backend (from the repo root)
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.api      # http://127.0.0.1:8000

# 2. start the UI (from web/)
npm install
npm run dev                                                      # http://localhost:5173
```

The Vite dev server proxies `/health`, `/reps`, `/calls`, `/trace` to `127.0.0.1:8000`
(see `vite.config.js`) — no CORS config, and SSE streams straight through.

## Branding / white-labeling

All colors, the logo, and org identity are driven from **`src/theme.js`** (a design-token
"skin" written onto `:root` as CSS custom properties). Edit that one file — or load it from
an API — to re-skin the whole cockpit for a different brand or organization. Components never
hard-code colors.
```
