"""The review record of one call, kept by the SERVER - so every client stays thin.

A validation call used to be recorded by the client: the `nbq` CLI kept the events, the reviewer's notes and the export
(a readable .md plus a .json with every raw response). A second client - the web page served at `/ui` - would have had to
re-implement all of it, and the two would drift. So the record lives here, next to the call, and both clients read the
same thing over HTTP:

    POST /calls/{sid}/note      a reviewer's comment at this point of the call
    GET  /calls/{sid}/export    the call so far - ?fmt=md (readable) or ?fmt=json (engineering), at any moment
    GET  /targets               which rep and HCP a validation call for a brand x role is made as

The export format is `nbq-export/1`, the one the domain team already sends back to engineering.
"""

from __future__ import annotations

import os
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Optional

EXPORT_FORMAT = "nbq-export/1"
REPO_ROOT = Path(__file__).resolve().parents[2]
_BUILD: Optional[str] = None


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def build_id() -> str:
    """Which code answered the call, so a report can be traced back to a commit. In a container there is no git: the
    image is expected to carry BUILD_ID (see the Dockerfile)."""
    global _BUILD
    if _BUILD is not None:
        return _BUILD
    env = os.environ.get("BUILD_ID", "").strip()
    if env:
        _BUILD = env
        return _BUILD
    try:
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=REPO_ROOT, capture_output=True,
                             text=True, timeout=3).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=REPO_ROOT,
                               capture_output=True, text=True, timeout=3).stdout.strip()
        _BUILD = (sha + ("+dirty" if dirty else "")) or "unknown"
    except Exception:
        _BUILD = "unknown"
    return _BUILD


def targets(dataset, product_id: str, brand: str, roles: list[str]) -> list[dict]:
    """Every (rep, HCP) a validation call for this product can be made as: a rep with that role who carries the product,
    and one of their HCPs in the product's disease group - the same rule the `nbq` CLI uses."""
    product = next((b for b in dataset.brands if b.id == product_id), None)
    if product is None:
        return []
    hcps = {h.id: h for h in dataset.hcps}
    out = []
    for rep in dataset.reps:
        if (roles and rep.role not in roles) or product_id not in (rep.product_ids or []):
            continue
        for hid in rep.hcp_ids or []:
            h = hcps.get(hid)
            if h and product.disease_group in (h.disease_groups or []):
                out.append({"brand": brand, "product_id": product_id, "role": rep.role, "rep_id": rep.id,
                            "rep_name": getattr(rep, "name", rep.id), "hcp_id": h.id,
                            "hcp_name": getattr(h, "name", h.id)})
    return out


class ReviewLog:
    """Everything that happened on one call, in order: greeting | turn | error | note | end."""

    def __init__(self, meta: dict) -> None:
        self.meta = dict(meta)
        self.events: list[dict] = []

    # ---- recording ----
    def greeting(self, text: str) -> None:
        self.events.append({"type": "greeting", "bot": text, "at": now()})

    def turn(self, rep: str, response: dict, client_ms: Optional[int] = None) -> None:
        d = response.get("debrief") or {}
        self.events.append({"type": "turn", "rep": rep, "bot": response.get("reply", ""),
                            "notes": list(d.get("notes") or []), "client_ms": client_ms,
                            "at": now(), "raw": response})

    def error(self, rep: str, status: int, body: str) -> None:
        self.events.append({"type": "error", "rep": rep, "status": status, "body": (body or "")[:2000], "at": now()})

    def note(self, text: str) -> dict:
        ev = {"type": "note", "text": text.strip(), "after_turn": self.turns, "at": now()}
        self.events.append(ev)
        return ev

    def end(self, result: dict) -> None:
        self.events.append({"type": "end", "logged": dict(result.get("interaction") or {}),
                            "written": result.get("written"), "stage": result.get("stage"),
                            "stage_label": result.get("stage_label"), "at": now()})

    @property
    def turns(self) -> int:
        return sum(1 for e in self.events if e["type"] in ("turn", "error"))

    @property
    def closed(self) -> bool:
        return any(e["type"] == "end" for e in self.events)

    # ---- the export ----
    def to_json(self) -> dict:
        logged = next((e["logged"] for e in reversed(self.events) if e["type"] == "end"), None)
        return {"format": EXPORT_FORMAT, "exported": now(), "meta": self.meta, "events": self.events,
                "logged": logged, "checks": None}

    @staticmethod
    def logged_rows(i: dict) -> list[tuple[str, str]]:
        rows = []
        for label, key in (("Products", "products_discussed"), ("Barriers / objections", "objections"),
                           ("Commitments", "commitments"), ("Key points", "key_points")):
            v = i.get(key)
            if isinstance(v, list):
                v = "; ".join(str(x) for x in v)
            rows.append((label, str(v) if v else "-"))
        rows.append(("Adverse event", "YES - routed to safety" if i.get("adverse_event_flag") else "no"))
        return rows

    def to_markdown(self) -> str:
        m = self.meta
        models = " · ".join(f"{k} `{v}`" for k, v in (m.get("models") or {}).items())
        out = [f"# NBQ validation - {m.get('brand')} / {m.get('role')}", "",
               f"- **Exported:** {now()}" + (f"   **Reviewer:** {m['reviewer']}" if m.get("reviewer") else ""),
               f"- **Rep / HCP:** {m.get('rep_id')} ({m.get('role')}) with {m.get('hcp_name')}",
               f"- **Tree:** {m.get('tree')}",
               f"- **Session:** `{m.get('session_id')}`   **Bot build:** `{m.get('bot_build')}`   **Client:** {m.get('client')}",
               f"- **Models:** {models or 'unknown'}", "", "## Conversation", ""]
        n = 0
        for e in self.events:
            if e["type"] == "greeting":
                out += [f"**BOT** {e['bot']}", ""]
            elif e["type"] == "turn":
                n += 1
                raw = e.get("raw") or {}
                d = raw.get("debrief") or {}
                out += [f"**{n}. REP** {e['rep']}", "", f"**BOT** {e['bot']}", ""]
                out += [f"> {note}" for note in e.get("notes", [])]
                diag = (f"kind `{raw.get('kind', '?')}` · {raw.get('wall_ms', e.get('client_ms'))} ms"
                        f" · asking `{d.get('node') or '-'}` · stage `{d.get('stage') or '-'}`")
                out += ([""] if e.get("notes") else []) + [f"<sub>{diag}</sub>", ""]
            elif e["type"] == "error":
                n += 1
                out += [f"**{n}. REP** {e['rep']}", "", f"> **ERROR {e['status']}** - {e['body'][:300]}", ""]
            elif e["type"] == "note":
                out += [f"> **REVIEWER NOTE (after turn {e['after_turn']}):** {e['text']}", ""]
            elif e["type"] == "end":
                out += ["## What would be logged", ""]
                out += [f"- **{label}:** {value}" for label, value in self.logged_rows(e["logged"])]
                if e.get("stage_label"):
                    out += [f"- **Stage for the next visit:** {e['stage_label']}"]
                out += [f"- **Note:** {x}" for x in (e["logged"].get("notes") or [])]
                out += [""]
        notes = [e for e in self.events if e["type"] == "note"]
        if notes:
            out += ["## Reviewer notes", ""]
            out += [f"- after turn {e['after_turn']}: {e['text']}" for e in notes]
        return "\n".join(out) + "\n"
