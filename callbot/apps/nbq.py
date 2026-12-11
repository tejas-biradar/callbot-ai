"""NBQ flow checker — for the DOMAIN TEAM to validate the conversation tree, no UI needed.

    python -m callbot.apps.nbq trees                                  which brand x role trees exist
    python -m callbot.apps.nbq chat --brand INLEXZO --role OS         talk to the bot as that rep
    python -m callbot.apps.nbq tree --brand INLEXZO --role OS         print that tree as an outline
    python -m callbot.apps.nbq validate [FILE]                        check a tree file for mistakes
    python -m callbot.apps.nbq run SCRIPT.txt --brand INLEXZO --role OS   replay a scripted call

Trees are per BRAND and ROLE. --brand / --role pick one; when only one tree exists they can be
left out. The rep and HCP for the call are chosen for you: a rep with that role who carries the
brand, and one of their HCPs in the brand's therapy area.

Everything is shown in the wording from YOUR flow document ("Is access/order complete?"),
not internal ids. `chat` and `run` talk to the real backend over HTTP and start it for you
if it is not already running. `tree` and `validate` work offline.

Inside `chat`, type as the rep would. Commands start with a slash:
    /where      where the bot is in the tree, and what it is waiting to hear
    /captured   the answers recorded against your questions so far
    /tree       the tree outline with the current position marked
    /stage X    start this HCP at a stage (to test one branch directly)   e.g. /stage exec_access
    /stages     list the stages you can jump to
    /note TEXT  attach a comment at this point, e.g. /note expected it to ask about scheduling
    /save       export the call SO FAR — at any moment — to share with engineering
    /end        finish the call and show what would be logged
    /restart    start a fresh call
    /help       this list
    /quit       leave

Exports go to nbq_exports/ as a readable .md and a .json with every raw bot response. Anything
not yet exported is saved automatically when you quit, restart or jump to another stage.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

REPO_ROOT = Path(__file__).resolve().parents[2]
TREE_DIR = REPO_ROOT / "fixtures" / "jnj" / "query_graphs"
DEFAULT_TREE = TREE_DIR / "inlexzo_os.json"
DEFAULT_URL = "http://127.0.0.1:8000"
EXPORT_DIR = REPO_ROOT / "nbq_exports"


# ---------------------------------------------------------------------------------------
# presentation — plain ASCII so it renders in any Windows console; colour only on a terminal
# ---------------------------------------------------------------------------------------

class Style:
    on = False

    @classmethod
    def enable(cls, want: bool) -> None:
        cls.on = bool(want and sys.stdout.isatty())
        if cls.on and os.name == "nt":
            os.system("")  # switch the Windows console into ANSI mode

    @classmethod
    def _c(cls, code: str, s: str) -> str:
        return f"\033[{code}m{s}\033[0m" if cls.on else s

    bold = classmethod(lambda c, s: c._c("1", s))
    dim = classmethod(lambda c, s: c._c("2", s))
    green = classmethod(lambda c, s: c._c("32", s))
    yellow = classmethod(lambda c, s: c._c("33", s))
    red = classmethod(lambda c, s: c._c("31", s))
    cyan = classmethod(lambda c, s: c._c("36", s))


S = Style


def say(line: str = "") -> None:
    print(line, flush=True)


# ---------------------------------------------------------------------------------------
# the tree, in the domain team's words
# ---------------------------------------------------------------------------------------

class Tree:
    """Read-only view of a tree file that speaks in the flow document's wording."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.d = json.loads(path.read_text(encoding="utf-8"))
        self.nodes: dict = self.d.get("nodes", {})
        self.stages: dict = self.d.get("stages", {})

    @property
    def product(self) -> str:
        return self.d.get("product") or self.d.get("product_id", "?")

    @property
    def roles(self) -> str:
        return ", ".join(self.d.get("roles") or ["any"])

    def said(self, nid: str) -> str:
        """The question as the domain team wrote it. Nodes marked `derived` were inferred from
        the document's structure (the top-level splits have no question wording of their own),
        so for those we show what the bot is finding out instead of a structural note."""
        n = self.nodes.get(nid) or {}
        if n.get("derived") and n.get("topic"):
            return n["topic"][0].upper() + n["topic"][1:].strip()
        return (n.get("source_text") or n.get("topic") or nid).strip()

    def stage_label(self, sid: str) -> str:
        return (self.stages.get(sid) or {}).get("label") or sid or "first contact"

    def answer_label(self, nid: str, answer: str) -> str:
        n = self.nodes.get(nid) or {}
        meaning = (n.get("answers") or {}).get(answer, "")
        return f"{answer.upper()}" + (f" ({meaning})" if meaning else "")

    def kind(self, nid: str) -> str:
        return (self.nodes.get(nid) or {}).get("kind", "")

    def likely_next(self, nid: str) -> list[str]:
        """Up to three questions that would most likely follow, for /where."""
        out, cur, seen = [], nid, set()
        for _ in range(4):
            n = self.nodes.get(cur) or {}
            nxt = n.get("next")
            if not nxt and n.get("on"):
                lk = n.get("likely")
                nxt = (n["on"].get(lk) or next(iter(n["on"].values()))).get("to")
            if not nxt or nxt in seen or self.kind(nxt) in ("", "terminal"):
                break
            seen.add(nxt)
            out.append(nxt)
            cur = nxt
        return out[1:] if out and out[0] == nid else out


# ---------------------------------------------------------------------------------------
# which tree, rep and HCP  (offline)
# ---------------------------------------------------------------------------------------

class Target:
    """One brand x role tree plus the rep and HCP a validation call is made as."""

    def __init__(self, path: Path, product_id: str, brand: str, role: str, rep_id: str = "",
                 hcp_id: str = "", hcp_name: str = "", brand_names: Optional[dict] = None):
        self.path, self.product_id, self.brand, self.role = path, product_id, brand, role
        self.rep_id, self.hcp_id, self.hcp_name = rep_id, hcp_id, hcp_name
        self.brand_names = brand_names or {}

    @property
    def label(self) -> str:
        return f"{self.brand} / {self.role}"


def list_trees() -> list[tuple[Path, str, str, str]]:
    """[(file, product_id, brand, role)] for every tree in the folder (one row per role)."""
    rows: list[tuple[Path, str, str, str]] = []
    for f in sorted(TREE_DIR.glob("*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        pid = d.get("product_id")
        if not pid or not d.get("nodes"):
            continue
        for role in (d.get("roles") or ["*"]):
            rows.append((f, pid, d.get("product") or pid, str(role)))
    return rows


def _dataset():
    from callbot.data.jnj import build_jnj_dataset
    return build_jnj_dataset()


def resolve_target(brand: str = "", role: str = "", tree_file: str = "",
                   interactive: bool = False) -> tuple[Optional[Target], str]:
    """Pick the tree for (brand, role) and a rep + HCP to call as. -> (target, error)."""
    if tree_file:
        path = Path(tree_file)
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
        except Exception as e:
            return None, f"Could not read {path}: {e}"
        rows = [(path, d.get("product_id", ""), d.get("product") or d.get("product_id", ""),
                 str(r)) for r in (d.get("roles") or ["*"])]
    else:
        rows = list_trees()
    if not rows:
        return None, f"No tree files found in {TREE_DIR}."

    b, r = brand.strip().lower(), role.strip().lower()
    matches = [x for x in rows
               if (not b or b in (x[1].lower(), x[2].lower(), x[1].lower().replace("brand_", "")))
               and (not r or r == x[3].lower() or x[3] == "*")]
    if not matches:
        return None, ("No tree for " + " / ".join(v for v in (brand, role) if v)
                      + ". Available: " + ", ".join(f"{x[2]} / {x[3]}" for x in rows))
    if len(matches) > 1:
        if not interactive:
            return None, ("More than one tree matches — pass --brand and --role. Available: "
                          + ", ".join(f"{x[2]} / {x[3]}" for x in matches))
        say(S.bold("Which tree do you want to check?"))
        for i, x in enumerate(matches, 1):
            say(f"  {i}. {x[2]} / {x[3]}   ({x[0].name})")
        pick = input("Number: ").strip()
        if not pick.isdigit() or not 1 <= int(pick) <= len(matches):
            return None, "No tree chosen."
        matches = [matches[int(pick) - 1]]
    path, pid, name, role_found = matches[0]
    if role_found == "*":
        role_found = role.upper() if role else "OS"

    ds = _dataset()
    brands = {x.id: x for x in ds.brands}
    product = brands.get(pid)
    if product is None:
        return None, f"The tree is for '{pid}', which is not a brand in the dataset."
    reps = [x for x in ds.reps if x.role == role_found and pid in (x.product_ids or [])]
    if not reps:
        return None, (f"No {role_found} rep carries {name} in the dataset, so there is nobody to "
                      f"make the call as.")
    hcps = {h.id: h for h in ds.hcps}
    for rep_ in reps:
        for hid in rep_.hcp_ids or []:
            h = hcps.get(hid)
            if h and product.disease_group in (h.disease_groups or []):
                return Target(path, pid, name, role_found, rep_.id, h.id,
                              getattr(h, "name", h.id),
                              {k: v.name for k, v in brands.items()}), ""
    return None, (f"No {role_found} rep carrying {name} has an HCP in {product.disease_group}, "
                  f"so the call would not reach this tree.")


def cmd_trees(args) -> int:
    rows = list_trees()
    if not rows:
        say(S.red(f"No tree files in {TREE_DIR}."))
        return 1
    say(S.bold("Conversation trees available:"))
    say(f"  {'brand':14s} {'role':6s} {'file':26s} call made as")
    for path, pid, name, role in rows:
        t, err = resolve_target(name, role)
        who = f"{t.rep_id} -> {t.hcp_name}" if t else S.yellow(err)
        say(f"  {name:14s} {role:6s} {path.name:26s} {who}")
    say(S.dim("Add a tree by dropping a JSON file into that folder (run `nbq validate FILE` "
              "first), then restart the bot."))
    return 0


# ---------------------------------------------------------------------------------------
# validate  (offline)
# ---------------------------------------------------------------------------------------

def validate_tree(path: Path) -> tuple[list[str], list[str]]:
    """(problems, warnings) in plain English. Problems stop the tree working; warnings are
    things worth a second look."""
    problems: list[str] = []
    warnings: list[str] = []
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return [f"File not found: {path}"], []
    except json.JSONDecodeError as e:
        return [f"The file is not valid JSON — line {e.lineno}, column {e.colno}: {e.msg}. "
                f"Check for a missing or extra comma, bracket or quote around that point."], []

    for key in ("product_id", "roles", "stages", "nodes"):
        if not d.get(key):
            problems.append(f"Missing '{key}' at the top of the file.")
    if problems:
        return problems, warnings

    nodes, stages = d["nodes"], d["stages"]
    cats = d.get("categories") or {}
    signals = d.get("signals") or {}
    cap = int((d.get("speculation") or {}).get("max_outcomes", 3) or 3)

    def name(nid: str) -> str:
        n = nodes.get(nid) or {}
        return f"'{n.get('source_text') or n.get('topic') or nid}' ({nid})"

    for sid, st in stages.items():
        if st.get("entry") not in nodes:
            problems.append(f"Stage '{st.get('label') or sid}' starts at '{st.get('entry')}', "
                            f"which is not a question in this tree.")

    for nid, n in nodes.items():
        kind = n.get("kind")
        if kind not in ("gate", "capture", "topic", "terminal"):
            problems.append(f"{name(nid)} has kind '{kind}' — must be gate, capture, topic "
                            f"or terminal.")
            continue
        if kind == "terminal":
            continue
        if n.get("stage") not in stages:
            problems.append(f"{name(nid)} belongs to stage '{n.get('stage')}', which is not "
                            f"defined under 'stages'.")
        if not (n.get("topic") or "").strip():
            problems.append(f"{nid} has no 'topic' — the bot would have nothing to ask.")
        elif (n.get("topic") or "").strip().endswith("?"):
            warnings.append(f"{name(nid)}: the 'topic' reads as a question. Write it as what "
                            f"to find out (e.g. 'whether access is sorted'); the bot phrases "
                            f"the actual question itself.")
        if kind == "gate":
            on = n.get("on") or {}
            if len(on) < 2:
                problems.append(f"{name(nid)} is a yes/no-style question but has fewer than "
                                f"two answers under 'on'.")
            if len(on) > cap:
                warnings.append(f"{name(nid)} has {len(on)} answers; only the first {cap} "
                                f"are prepared in advance, so the others will be slower.")
            missing_say = [a for a in on if not ((n.get("say") or {}).get(a))]
            if missing_say:
                warnings.append(f"{name(nid)}: no 'say' (spoken form) for answer(s) "
                                f"{', '.join(missing_say)} — when the rep gives that answer "
                                "before being asked, the model words the say-back itself, "
                                "more slowly.")
            if n.get("likely") not in on:
                problems.append(f"{name(nid)}: 'likely' is '{n.get('likely')}' but the answers "
                                f"are {sorted(on)}.")
            meanings = n.get("answers") or {}
            for ans, edge in on.items():
                to = (edge or {}).get("to")
                if to not in nodes:
                    problems.append(f"{name(nid)} → answer '{ans}' goes to '{to}', which does "
                                    f"not exist.")
                    continue
                set_stage = (edge or {}).get("set_stage")
                if set_stage and set_stage not in stages:
                    problems.append(f"{name(nid)} → answer '{ans}' moves to stage "
                                    f"'{set_stage}', which is not defined.")
                tgt = nodes[to]
                if tgt.get("kind") != "terminal" and tgt.get("stage") != n.get("stage") \
                        and set_stage != tgt.get("stage"):
                    problems.append(
                        f"{name(nid)} → answer '{ans}' leads into stage "
                        f"'{tgt.get('stage')}' but does not record it (set_stage). If the call "
                        f"ended there, the next visit would start from the wrong place.")
                if ans not in meanings:
                    warnings.append(f"{name(nid)}: answer '{ans}' has no plain-English meaning "
                                    f"under 'answers'. Add one — it is what stops a cheerful "
                                    f"'all squared away' being read as the wrong answer.")
        else:
            if "next" in n and n["next"] not in nodes:
                problems.append(f"{name(nid)} → next is '{n['next']}', which does not exist.")
        if "categories" in n and n["categories"] not in cats:
            problems.append(f"{name(nid)} uses category list '{n['categories']}', which is not "
                            f"defined under 'categories'.")
        for t in n.get("transitions", []) or []:
            if t.get("to") not in nodes:
                problems.append(f"{name(nid)} has a jump to '{t.get('to')}', which does not exist.")
            if t.get("when") not in signals:
                problems.append(f"{name(nid)} has a jump on '{t.get('when')}', which is not "
                                f"listed under 'signals'.")

    seen, stack = set(), [st.get("entry") for st in stages.values() if st.get("entry") in nodes]
    while stack:
        cur = stack.pop()
        if cur in seen or cur not in nodes:
            continue
        seen.add(cur)
        n = nodes[cur]
        stack += [(e or {}).get("to") for e in (n.get("on") or {}).values()]
        stack += [n["next"]] if n.get("next") else []
        stack += [t.get("to") for t in n.get("transitions", []) or []]
    for nid in sorted(set(nodes) - seen):
        if nodes[nid].get("kind") != "terminal":
            warnings.append(f"{name(nid)} can never be reached — no stage starts there and no "
                            f"answer leads to it.")
    return problems, warnings


def cmd_validate(args) -> int:
    path = Path(args.file) if args.file else DEFAULT_TREE
    say(S.bold(f"Checking {path.name} ..."))
    problems, warnings = validate_tree(path)
    say()
    if problems:
        say(S.red(f"{len(problems)} problem(s) — the tree will not work correctly until "
                  f"these are fixed:"))
        for i, p in enumerate(problems, 1):
            say(f"  {i}. {p}")
        say()
    if warnings:
        say(S.yellow(f"{len(warnings)} thing(s) worth a second look:"))
        for i, w in enumerate(warnings, 1):
            say(f"  {i}. {w}")
        say()
    if not problems:
        t = Tree(path)
        gates = sum(1 for n in t.nodes.values() if n.get("kind") == "gate")
        asks = sum(1 for n in t.nodes.values() if n.get("kind") != "terminal")
        say(S.green(f"OK — {t.product} for {t.roles}: {len(t.stages)} stages, {asks} questions "
                    f"({gates} with fixed answers)."))
        if path.resolve() != DEFAULT_TREE.resolve():
            say(S.dim("This file is not the one the bot loads. Copy it into "
                      "fixtures/jnj/query_graphs/ to use it."))
        say(S.dim("Restart the bot to pick up changes to a tree file."))
    return 1 if problems else 0


# ---------------------------------------------------------------------------------------
# tree outline  (offline)
# ---------------------------------------------------------------------------------------

def outline(tree: Tree, mark: str = "", answered: Optional[dict] = None) -> list[str]:
    answered = answered or {}
    lines = [S.bold(f"{tree.product}  —  {tree.roles}")]
    for sid, st in tree.stages.items():
        lines.append("")
        lines.append(S.cyan(f"[{st.get('label') or sid}]") + S.dim(f"  stage: {sid}"))
        entry = st.get("entry")
        cur, seen = entry, set()
        for _ in range(12):
            n = tree.nodes.get(cur) or {}
            if not n or cur in seen or n.get("kind") == "terminal" or n.get("stage") != sid:
                break
            seen.add(cur)
            here = ">>" if cur == mark else "  "
            got = answered.get(cur)
            done = S.green(f"  [answered: {got.upper()}]") if got else ""
            q = tree.said(cur)
            ident = S.dim(f"   [{cur}]")
            lines.append(f"  {here} {q}{done}{ident}" if cur != mark
                         else S.bold(f"  {here} {q}") + done + ident)
            if n.get("on"):
                for ans, e in n["on"].items():
                    tgt = (e or {}).get("to", "")
                    dest = "end of visit" if tree.kind(tgt) == "terminal" else tree.said(tgt)
                    stg = (e or {}).get("set_stage")
                    arrow = (f"moves to  [{tree.stage_label(stg)}]" if stg
                             else f"then asks  \"{dest}\"" if dest != "end of visit"
                             else "end of visit")
                    lines.append(S.dim(f"        if {ans:12s} {arrow}"))
                break
            cur = n.get("next")
    return lines


def cmd_tree(args) -> int:
    if args.file:
        path = Path(args.file)
    else:
        target, err = resolve_target(args.brand, args.role, interactive=True)
        if target is None:
            say(S.red(err))
            return 2
        path = target.path
    for line in outline(Tree(path)):
        say(line)
    return 0


# ---------------------------------------------------------------------------------------
# talking to the backend
# ---------------------------------------------------------------------------------------

class Backend:
    """The real API over HTTP. Starts a local server if none is running."""

    def __init__(self, url: str, autostart: bool = True) -> None:
        import httpx
        self.url = url
        self.proc = None
        self.http = httpx.Client(base_url=url, timeout=240.0)
        self._autostart = autostart

    def ensure_up(self) -> bool:
        if self._healthy():
            return True
        if not self._autostart:
            return False
        from callbot.apps.api_check import _wait_healthy, spawn_server
        from urllib.parse import urlparse
        port = urlparse(self.url).port or 8000
        say(S.dim(f"Starting the bot on {self.url} — the first start takes a minute ..."))
        log = REPO_ROOT / "nbq_server.log"
        self.proc = spawn_server(port, log)
        if _wait_healthy(self.url, 240.0, self.proc):
            return True
        say(S.red(f"The bot did not start. The reason is usually in {log.name} — most often "
                  f"a missing or invalid API key in the .env file."))
        return False

    def _healthy(self) -> bool:
        try:
            return self.http.get("/health", timeout=3.0).status_code == 200
        except Exception:
            return False

    def post(self, path: str, body: Optional[dict] = None):
        return self.http.post(path, json=body or {})

    def get(self, path: str):
        return self.http.get(path)

    def close(self) -> None:
        from callbot.apps.api_check import stop_server
        if self.proc is not None:
            stop_server(self.proc)
        self.http.close()


# ---------------------------------------------------------------------------------------
# a call session, annotated with the tree
# ---------------------------------------------------------------------------------------

class Session:
    """One validation call.

    Keeps a STRUCTURED record of everything that happened — every turn's raw API response,
    errors, reviewer notes, the write-up — so it can be exported at ANY moment (`export`) as a
    readable transcript for the domain team plus a JSON file engineering can dig into."""

    def __init__(self, be: Backend, tree: Tree, target: Target, reviewer: str = "") -> None:
        self.be, self.tree, self.target, self.reviewer = be, tree, target, reviewer
        self.sid = ""
        self.path: list[str] = []          # "node:answer" entries recorded so far
        self.known: dict[str, str] = {}    # answers given ahead, not reached yet
        self.last_jump: dict = {}
        self.stage = ""
        self.asked = ""
        self.events: list[dict] = []       # greeting | turn | error | note | end
        self.meta: dict = {}
        self.saved_upto = 0                # len(events) at the last export
        self.verdict: Optional[dict] = None   # set by `nbq run` when a script has checks
        self.core = ""                     # "debrief": the SERVER keeps the record, the notes and the export
        self.record_sid = ""               # the call whose server-side record to export (kept after /end)

    @property
    def unsaved(self) -> bool:
        return len(self.events) > self.saved_upto

    @property
    def turns(self) -> int:
        return sum(1 for e in self.events if e["type"] in ("turn", "error"))

    # ---- lifecycle ----

    def start(self, stage: str = "") -> bool:
        if self.unsaved and self.turns:
            self.export(auto=True)         # never lose a call by starting another
        # ALWAYS reset, to the requested stage or to first contact. Without this, "from the
        # beginning" inherited wherever the previous call on this HCP left the tree, so a second
        # scenario against the same running bot silently started in the wrong place.
        r = self.be.post("/test/reset", {"rep_id": self.target.rep_id,
                                        "hcp_id": self.target.hcp_id,
                                        "product": self.tree.product,
                                        "stage": stage or "unknown"})
        if r.status_code == 404:
            if stage:
                say(S.yellow("Jumping to a stage needs TEST_ENDPOINTS_ENABLED=true in the .env "
                             "file (then restart the bot). Starting from the beginning instead."))
            else:
                say(S.dim("(Tip: set TEST_ENDPOINTS_ENABLED=true in .env so every call starts "
                          "from a clean slate.)"))
            stage = ""
        elif r.status_code != 200:
            say(S.yellow(f"Could not reset the call state ({r.status_code}). Starting normally."))
            stage = ""
        say(S.dim("Preparing the account — the very first call can take up to a minute ..."))
        r = self.be.post("/calls", {"rep_id": self.target.rep_id, "hcp_id": self.target.hcp_id,
                                    "reviewer": self.reviewer, "client": "nbq"})
        if r.status_code != 200:
            say(S.red(f"Could not start a call ({r.status_code}): {r.text[:200]}"))
            return False
        body = r.json()
        self.sid = body["session_id"]
        self.core = body.get("core", "")
        self.record_sid = self.sid if self.core == "debrief" else ""
        self.path, self.stage, self.asked = [], "", ""
        self.meta = self._meta(stage)
        greeting = body.get("greeting", "")
        self.events = [{"type": "greeting", "bot": greeting, "at": _now()}]
        self.saved_upto = 0
        say()
        say(S.bold("BOT  ") + greeting)
        return True

    def _meta(self, stage: str) -> dict:
        models: dict = {}
        try:
            models = (self.be.get("/health").json() or {}).get("models") or {}
        except Exception:
            pass
        return {
            "started": _now(), "reviewer": self.reviewer, "session_id": self.sid,
            "bot_build": _build_id(), "bot_url": self.be.url, "models": models,
            "brand": self.target.brand, "role": self.target.role,
            "rep_id": self.target.rep_id, "hcp_id": self.target.hcp_id,
            "hcp_name": self.target.hcp_name, "starting_stage": stage or "(from the beginning)",
            "tree_file": self.tree.path.name,
            "tree_schema": self.tree.d.get("schema_version", ""),
        }

    def turn(self, text: str) -> None:
        t0 = time.perf_counter()
        r = self.be.post(f"/calls/{self.sid}/turn", {"utterance": text})
        client_ms = round((time.perf_counter() - t0) * 1000.0)
        if r.status_code != 200:
            self.events.append({"type": "error", "rep": text, "status": r.status_code,
                                "body": r.text[:2000], "client_ms": client_ms, "at": _now()})
            if r.status_code == 404:
                say(S.yellow("That call has ended. Type /restart to begin another."))
            else:
                say(S.red(f"The bot returned an error ({r.status_code}): {r.text[:200]}"))
            return
        t = r.json()
        reply = t.get("reply", "")
        say(S.bold("BOT  ") + reply)
        notes = self._annotate(t)
        self.events.append({"type": "turn", "rep": text, "bot": reply, "notes": notes,
                            "client_ms": client_ms, "at": _now(), "raw": t})

    def _annotate(self, t: dict) -> list[str]:
        """What changed in the tree on this turn, in the domain team's words. Prints it and
        returns the plain-text lines for the export."""
        if t.get("core") == "debrief":
            # the tree-walk core explains each turn itself: what it heard, where it filed the rep's words
            # (with the Flow NBQ node they inform), which patients it placed, and what it asks next
            d = t.get("debrief") or {}
            self.debrief = d
            self.core_tree = d.get("tree") or getattr(self, "core_tree", "")
            self.stage = d.get("stage") or self.stage
            self.asked = d.get("node") or ""
            shown = []
            for n in d.get("notes") or []:
                paint = (S.green if n.startswith(("recorded", "filed")) else S.yellow if n.startswith(("event", "heard", "kept"))
                         else S.cyan if n.startswith(("patients", "stage", "the record")) else S.dim)
                shown.append(paint(n))
            shown.append(S.dim(f"{t.get('wall_ms', 0)} ms"))
            for n in shown:
                say("     " + n)
            say()
            return [_strip_ansi(n) for n in shown]
        notes: list[str] = []
        new = [p for p in (t.get("qg_path") or []) if p not in self.path]
        volunteered = set(t.get("qg_volunteered") or [])
        for entry in new:
            nid, _, ans = entry.partition(":")
            unasked = "   (not asked - the rep already said it)" if nid in volunteered else ""
            notes.append(S.green(f"recorded: \"{self.tree.said(nid)}\" -> "
                                 f"{self.tree.answer_label(nid, ans)}{unasked}"))
        for nid, ans in (t.get("qg_known") or {}).items():
            if self.known.get(nid) != ans:
                notes.append(S.dim(f"noted for later: \"{self.tree.said(nid)}\" -> "
                                   f"{self.tree.answer_label(nid, ans)}"))
        self.known = dict(t.get("qg_known") or {})
        jump = t.get("qg_jump") or {}
        if jump and jump != self.last_jump:
            self.last_jump = dict(jump)
            notes.append(S.cyan(f"jumped: the rep said '{jump.get('signal')}' -> now at "
                                f"\"{self.tree.said(jump.get('to', ''))}\""))
        stage = t.get("qg_stage") or ""
        if stage and stage != self.stage:
            if self.stage:
                notes.append(S.cyan(f"stage now: {self.tree.stage_label(stage)}"))
            self.stage = stage
        self.path = list(t.get("qg_path") or [])

        kind = t.get("kind", "")
        special = {"DECLINE": "politely declined — outside what the bot logs",
                   "AE_ACK": "adverse event — flagged to the safety team",
                   "RECAP": "recapped what has been logged",
                   "WRAP_UP": "offered to wrap up the call"}
        if kind in special:
            notes.append(S.yellow(special[kind]))
        if t.get("context_fact"):
            notes.append(S.dim(f"brought up from the account: {t['context_fact']}"))

        asked = t.get("qg_asked") or ""
        if asked:
            node_stage = self.tree.nodes.get(asked, {}).get("stage", "")
            notes.append(S.dim(f"now asking: \"{self.tree.said(asked)}\"   "
                               f"[{self.tree.stage_label(node_stage)}]"))
        elif kind == "ASK":
            notes.append(S.dim("now asking: a follow-up from the last visit (not a tree question)"))
        self.asked = asked
        for n in notes:
            say("     " + n)
        say()
        return [_strip_ansi(n) for n in notes]

    # ---- slash commands ----

    def note(self, text: str) -> None:
        if not text:
            say(S.yellow("Type the note after the command, e.g. /note expected it to ask "
                         "about scheduling here"))
            return
        self.events.append({"type": "note", "text": text, "after_turn": self.turns,
                            "at": _now()})
        if self.record_sid:                # the server keeps the record: the web page and this CLI see the same notes
            r = self.be.post(f"/calls/{self.record_sid}/note", {"text": text})
            if r.status_code != 200:
                say(S.yellow(f"The note was kept here, but the server did not take it ({r.status_code})."))
        say(S.green(f"Note added after turn {self.turns}. It will be in the export."))

    def where(self) -> None:
        say(S.cyan(f"Stage: {self.tree.stage_label(self.stage)}"))
        if self.asked:
            n = self.tree.nodes.get(self.asked, {})
            say(f"Waiting to hear: \"{self.tree.said(self.asked)}\"")
            if n.get("answers"):
                for a, m in n["answers"].items():
                    say(S.dim(f"   {a:13s} = {m}"))
            nxt = self.tree.likely_next(self.asked)
            if nxt:
                say(S.dim("Most likely after that: " + "  ->  ".join(
                    f"\"{self.tree.said(x)}\"" for x in nxt)))
        else:
            say(S.dim("No tree question is pending right now."))

    def recorded_lines(self) -> list[str]:
        if getattr(self, "debrief", None):            # the visit record projected onto Flow NBQ
            return [f"\"{label}\"  ->  {' / '.join(words)}" for label, words in (self.debrief.get("flow_nbq") or {}).items()]
        out = []
        for entry in self.path:
            nid, _, ans = entry.partition(":")
            out.append(f"\"{self.tree.said(nid)}\"  ->  {self.tree.answer_label(nid, ans)}")
        return out

    def captured(self) -> None:
        lines = self.recorded_lines()
        if not lines:
            say(S.dim("Nothing recorded against the tree yet."))
            return
        say(S.bold("Recorded so far:"))
        for i, line in enumerate(lines, 1):
            say(f"  {i}. {line}")

    def show_tree(self) -> None:
        answered = {p.partition(":")[0]: p.partition(":")[2] for p in self.path}
        for line in outline(self.tree, mark=self.asked, answered=answered):
            say(line)
        say(S.dim("  >> marks the question the bot is waiting on"))

    def end(self) -> None:
        say(S.dim("Finishing the call — writing up the log takes a few seconds ..."))
        r = self.be.post(f"/calls/{self.sid}/end")
        if r.status_code != 200:
            say(S.red(f"Could not end the call ({r.status_code})."))
            self.events.append({"type": "error", "rep": "/end", "status": r.status_code,
                                "body": r.text[:2000], "at": _now()})
            return
        i = (r.json() or {}).get("interaction") or {}
        say(S.bold("What would be logged:"))
        for label, value in self._logged_rows(i):
            say(f"  {label:22s} {value}")
        self.captured()
        self.events.append({"type": "end", "logged": i, "at": _now()})
        self.sid = ""

    def _logged_rows(self, i: dict) -> list[tuple[str, str]]:
        rows = []
        for label, key in (("Products", "products_discussed"),
                           ("Barriers / objections", "objections"),
                           ("Commitments", "commitments"), ("Key points", "key_points"),
                           ("Sentiment", "sentiment")):
            v = i.get(key)
            if key == "products_discussed" and isinstance(v, list):
                v = [self.target.brand_names.get(x, x) for x in v]
            if isinstance(v, list):
                v = "; ".join(str(x) for x in v)
            rows.append((label, str(v) if v else "-"))
        rows.append(("Adverse event",
                     "YES — routed to safety" if i.get("adverse_event_flag") else "no"))
        return rows

    # ---- export ----

    def export(self, target: str = "", auto: bool = False) -> Optional[tuple[Path, Path]]:
        """Write the call so far as <name>.md (readable) and <name>.json (for engineering).
        Works at any moment — mid-call, after /end, or automatically on quit."""
        if not self.events:
            say(S.yellow("Nothing to export yet."))
            return None
        if target:
            base = Path(target)
            base = base.with_suffix("") if base.suffix.lower() in (".md", ".json") else base
        else:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            name = f"{self.target.brand}_{self.target.role}_{stamp}_{(self.meta.get('session_id') or 'x')[:6]}"
            base = EXPORT_DIR / name.replace(" ", "_").replace("/", "-")
        base.parent.mkdir(parents=True, exist_ok=True)
        md, js = base.with_suffix(".md"), base.with_suffix(".json")
        md_text, js_body = self._server_export() if self.record_sid else (None, None)
        md.write_text(md_text if md_text is not None else self._render_markdown(), encoding="utf-8")
        js.write_text(json.dumps(js_body if js_body is not None else self._render_json(), indent=2, default=str),
                      encoding="utf-8")
        self.saved_upto = len(self.events)
        say(S.green(f"{'Auto-saved' if auto else 'Exported'}: {md}"))
        say(S.dim(f"            {js}   (attach both when you share)"))
        return md, js

    def _server_export(self) -> tuple[Optional[str], Optional[dict]]:
        """The debrief core's record is the SERVER's - the same export the web page downloads. A script's checks
        (`nbq run`) are the CLI's own, so they are added to what the server returns."""
        try:
            md = self.be.get(f"/calls/{self.record_sid}/export?fmt=md")
            js = self.be.get(f"/calls/{self.record_sid}/export?fmt=json")
            if md.status_code != 200 or js.status_code != 200:
                return None, None
            body = js.json()
            text = md.text
            if self.verdict:
                body["checks"] = self.verdict
                v = self.verdict
                text += "\n" + "\n".join([f"## Checks - {v['passed']}/{v['total']} passed", ""] + [
                    f"- {'PASS' if c['ok'] else '**FAIL**'} - {c['name']}" + (f": {c['detail']}" if c["detail"] and not c["ok"] else "")
                    for c in v["results"]]) + "\n"
            return text, body
        except Exception:
            return None, None              # the local record still exports: nothing is ever lost

    def _render_json(self) -> dict:
        logged = next((e["logged"] for e in reversed(self.events) if e["type"] == "end"), None)
        if getattr(self, "core_tree", ""):
            self.meta["tree_file"], self.meta["tree_schema"] = self.core_tree, ""
        return {"format": "nbq-export/1", "exported": _now(), "meta": self.meta,
                "recorded_against_tree": self.path, "events": self.events, "logged": logged,
                "checks": self.verdict}

    def _render_markdown(self) -> str:
        m = self.meta
        models = " · ".join(f"{k} `{v}`" for k, v in (m.get("models") or {}).items())
        out = [f"# NBQ validation — {m.get('brand')} / {m.get('role')}", "",
               f"- **Exported:** {_now()}" + (f"   **Reviewer:** {m['reviewer']}"
                                               if m.get("reviewer") else ""),
               f"- **Rep / HCP:** {m.get('rep_id')} ({m.get('role')}) with {m.get('hcp_name')}",
               f"- **Started at stage:** {m.get('starting_stage')}",
               # the debrief core answers from ITS tree: naming the legacy file sent a reviewer to the wrong one
               (f"- **Tree:** {self.core_tree}" if getattr(self, "core_tree", "") else
                f"- **Tree:** {m.get('tree_file')} (schema {m.get('tree_schema') or '?'})"),
               f"- **Session:** `{m.get('session_id')}`   **Bot build:** `{m.get('bot_build')}`",
               f"- **Models:** {models or 'unknown'}", "", "## Conversation", ""]
        n = 0
        for e in self.events:
            if e["type"] == "greeting":
                out += [f"**BOT** {e['bot']}", ""]
            elif e["type"] == "turn":
                n += 1
                raw = e.get("raw") or {}
                out += [f"**{n}. REP** {e['rep']}", "", f"**BOT** {e['bot']}", ""]
                out += [f"> {note}" for note in e.get("notes", [])]
                diag = (f"kind `{raw.get('kind', '?')}` · {raw.get('wall_ms', e.get('client_ms'))}"
                        f" ms · pre-phrased {'yes' if raw.get('spec_reused') else 'no'}"
                        f" · asking `{raw.get('qg_asked') or '-'}`"
                        f" · stage `{raw.get('qg_stage') or '-'}`")
                out += ([""] if e.get("notes") else []) + [f"<sub>{diag}</sub>", ""]
            elif e["type"] == "error":
                n += 1
                out += [f"**{n}. REP** {e['rep']}", "",
                        f"> **ERROR {e['status']}** — {e['body'][:300]}", ""]
            elif e["type"] == "note":
                out += [f"> **REVIEWER NOTE (after turn {e['after_turn']}):** {e['text']}", ""]
            elif e["type"] == "end":
                out += ["## What would be logged", ""]
                out += [f"- **{label}:** {value}" for label, value in
                        self._logged_rows(e["logged"])]
                out += [""]
        lines = self.recorded_lines()
        out += ["## Recorded against the tree", ""]
        out += [f"{i}. {line}" for i, line in enumerate(lines, 1)] or ["_nothing recorded_"]
        notes = [e for e in self.events if e["type"] == "note"]
        if notes:
            out += ["", "## Reviewer notes", ""]
            out += [f"- after turn {e['after_turn']}: {e['text']}" for e in notes]
        if self.verdict:
            v = self.verdict
            out += ["", f"## Checks — {v['passed']}/{v['total']} passed", ""]
            out += [f"- {'PASS' if c['ok'] else '**FAIL**'} — {c['name']}"
                    + (f": {c['detail']}" if c["detail"] and not c["ok"] else "")
                    for c in v["results"]]
        return "\n".join(out) + "\n"


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _build_id() -> str:
    """Short git commit of the running code (+dirty), so engineering knows what was tested."""
    import subprocess
    try:
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=REPO_ROOT,
                             capture_output=True, text=True, timeout=3).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"],
                               cwd=REPO_ROOT, capture_output=True, text=True,
                               timeout=3).stdout.strip()
        return (sha + ("+dirty" if dirty else "")) or "unknown"
    except Exception:
        return "unknown"


def _strip_ansi(s: str) -> str:
    import re
    return re.sub(r"\033\[[0-9;]*m", "", s)


def _stages_help(tree: Tree) -> None:
    say(S.bold("Stages you can start at (use /stage NAME):"))
    for sid, st in tree.stages.items():
        say(f"  {sid:28s} {st.get('label', '')}")


# ---------------------------------------------------------------------------------------
# scenario checks — a script says what SHOULD happen, and `run` verifies it
# ---------------------------------------------------------------------------------------

BEHAVIOUR_LABELS = {
    "no_contradicted_branch": "never asks a question the rep's answers ruled out",
    "pending_survives_interruptions": "an interruption does not drop the question on the table",
    "no_restart_after_interruption": "after an interruption the debrief carries on (no restart)",
    "declined_content_not_logged": "declined off-topic content is never recapped or logged",
    "expected_answers_recorded": "every expected answer is recorded as expected",
    "no_reask_of_recorded": "never asks again what is already recorded",
}


def parse_directives(lines: list[str]) -> tuple[str, list[str], set[str]]:
    """-> (starting stage, @expect clauses, checks to skip). Directive lines are removed.
    `@xfail REASON` is returned through `parse_xfail`."""
    stage, expects, skips = "", [], set()
    for raw in lines:
        line = raw.strip()
        if line.startswith("@stage"):
            parts = line.split(None, 1)
            stage = parts[1].strip() if len(parts) > 1 else ""
        elif line.startswith("@expect"):
            parts = line.split(None, 1)
            if len(parts) > 1:
                expects.append(parts[1].strip())
        elif line.startswith("@skip-check"):
            skips |= set(line.split()[1:])
    return stage, expects, skips


def parse_xfail(lines: list[str]) -> str:
    """The reason a script is EXPECTED to fail (a documented limit), or ''. Such a script is
    still run and scored every round - the limit stays visible - but does not fail the run;
    when it starts passing the verdict says so, so the directive gets removed."""
    for raw in lines:
        line = raw.strip()
        if line.startswith("@xfail"):
            parts = line.split(None, 1)
            return parts[1].strip() if len(parts) > 1 else "known limit"
    return ""


def evaluate(sess: "Session", stage: str, expects: list[str], skips: set[str]) -> dict:
    """Score a finished scripted call. Two kinds of check:
      * the script's own @expect clauses (what the domain team says should happen)
      * behaviour checks that apply to EVERY call (apps/flow_checks) — the ones a person
        reading the transcript would object to, which the older harness never looked at."""
    from callbot.apps import flow_checks
    from callbot.legacy.query_graph import QueryGraph

    qg = QueryGraph(sess.tree.d)
    turns = [e for e in sess.events if e["type"] == "turn"]

    def _node(raw: dict) -> str:
        # the debrief core reports the question it asks next as `debrief.node` (and the stage as `debrief.stage`); the
        # legacy core as `qg_node` / `qg_asked`. Read both: with only the legacy fields, `stage=` always failed and
        # `never-asks=` always passed on the debrief core (found on the domain team's review scripts, 2026-09-22).
        return raw.get("qg_node") or raw.get("qg_asked") or (raw.get("debrief") or {}).get("node") or ""

    rows = [{"rep": e["rep"], "bot": e["bot"], "kind": e["raw"].get("kind", ""),
             "asked": e["raw"].get("qg_asked") or _node(e["raw"]), "node": _node(e["raw"]),
             "path": e["raw"].get("qg_path") or [], "clarify": bool(e["raw"].get("clarify"))}
            for e in turns]
    logged = next((e["logged"] for e in reversed(sess.events) if e["type"] == "end"), None)
    final_path = rows[-1]["path"] if rows else []
    asked = {r["node"] for r in rows if r["node"]}

    answers: dict[str, str] = {}
    results: list[dict] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        results.append({"name": name, "ok": bool(ok), "detail": detail})

    # the stages the HCP passed through, as the bot REPORTED them each turn (a signal-driven
    # jump changes the stage without recording an answer, so the path alone misses it)
    stages = [stage or "unknown"]
    for e in turns:
        st = e["raw"].get("qg_stage") or (e["raw"].get("debrief") or {}).get("stage") or ""
        if st and st != stages[-1]:
            stages.append(st)
    commits = [str(c).lower() for c in ((logged or {}).get("commitments") or [])]

    for clause in expects:
        c = clause.strip()
        low = c.lower()
        if low.startswith("stage="):
            want = c.split("=", 1)[1].strip()
            add(f"reaches stage {sess.tree.stage_label(want)}", want in stages,
                f"stages were {' -> '.join(stages)}")
        elif low.startswith("never-asks="):
            node = c.split("=", 1)[1].strip()
            add(f"never asks \"{sess.tree.said(node)}\"", node not in asked,
                "it was asked")
        elif low.startswith("asks="):
            # the bot must ASK this rather than take the answer from what the rep said - the
            # "interested but..." replies, where a decision was inferred and never asked
            node = c.split("=", 1)[1].strip()
            add(f"asks \"{sess.tree.said(node)}\" rather than inferring it", node in asked,
                "it was never asked")
        elif low.startswith("commitment~"):
            kw = c.split("~", 1)[1].strip().lower()
            if logged is None:
                add(f"logs a commitment about '{kw}'", False, "the script has no @end")
            else:
                add(f"logs a commitment about '{kw}'", any(kw in x for x in commits),
                    f"commitments: {(logged or {}).get('commitments')}")
        elif low == "no-commitments":
            if logged is None:
                add("logs no commitments", False, "the script has no @end")
            else:
                add("logs no commitments", not commits,
                    f"commitments: {(logged or {}).get('commitments')}")
        elif low in ("adverse-event", "no-adverse-event"):
            want = low == "adverse-event"
            label = "flags an adverse event" if want else "does not flag an adverse event"
            if logged is None:
                add(label, False, "the script has no @end")
            else:
                add(label, bool(logged.get("adverse_event_flag")) == want,
                    f"adverse_event_flag={logged.get('adverse_event_flag')}")
        elif "=" in c:
            node, want = (x.strip() for x in c.split("=", 1))
            answers[node] = want          # checked below, as one behaviour check with detail
        else:
            add(f"@expect {c}", False, "not understood — see docs/postcall/nbq/README.md")

    behaviour = flow_checks.run_all(rows, qg, answers, logged)
    if not answers:
        behaviour.pop("expected_answers_recorded", None)
    # needs to know which answers the rep gave unasked - a script does not say, so the check
    # could never fail here; @expect NODE=ANSWER covers those answers instead
    behaviour.pop("volunteered_not_reasked", None)
    for name, (ok, detail) in behaviour.items():
        if name in skips:
            continue
        add(BEHAVIOUR_LABELS.get(name, name), ok, detail)

    passed = sum(1 for r in results if r["ok"])
    return {"passed": passed, "total": len(results), "results": results,
            "expected_answers": answers, "skipped_checks": sorted(skips)}


def print_verdict(v: dict) -> None:
    say()
    colour = S.green if v["passed"] == v["total"] else S.red
    say(colour(S.bold(f"Checks: {v['passed']}/{v['total']} passed")))
    if v.get("xfail"):
        if v["passed"] == v["total"]:
            say(S.yellow(S.bold("XPASS — this script was expected to fail (" + v["xfail"] +
                                ") and now passes: remove its @xfail line.")))
        else:
            say(S.yellow(f"XFAIL — known limit, not counted as a failure: {v['xfail']}"))
    for r in v["results"]:
        mark = S.green("PASS") if r["ok"] else S.red("FAIL")
        say(f"  {mark}  {r['name']}")
        if not r["ok"] and r["detail"]:
            say(S.dim(f"        {r['detail']}"))


# ---------------------------------------------------------------------------------------
# chat / run
# ---------------------------------------------------------------------------------------

def _open(args, interactive: bool) -> tuple[Optional[Backend], Optional[Tree],
                                           Optional[Target]]:
    target, err = resolve_target(args.brand, args.role, args.tree, interactive=interactive)
    if target is None:
        say(S.red(err))
        return None, None, None
    problems, _ = validate_tree(target.path)
    if problems:
        say(S.red(f"{target.path.name} has {len(problems)} problem(s). "
                  f"Run `nbq validate {target.path}` first."))
        return None, None, None
    tree = Tree(target.path)
    be = Backend(args.url, autostart=not args.no_start)
    if not be.ensure_up():
        say(S.red(f"No bot is running at {args.url}."))
        be.close()
        return None, None, None
    return be, tree, target


def cmd_chat(args) -> int:
    be, tree, target = _open(args, interactive=True)
    if be is None:
        return 2
    say(S.bold(f"NBQ flow check — {target.label}"))
    say(S.dim(f"You are {target.role} rep {target.rep_id}, just back from seeing "
              f"{target.hcp_name}. Type naturally. /help for commands."))
    sess = Session(be, tree, target, reviewer=args.reviewer)
    try:
        if not sess.start(args.stage or ""):
            return 2
        while True:
            try:
                line = input(S.bold("REP  ")).strip()
            except (EOFError, KeyboardInterrupt):
                say()
                break
            if not line:
                continue
            if not line.startswith("/"):
                if not sess.sid:
                    say(S.yellow("No call in progress. Type /restart to begin one."))
                    continue
                sess.turn(line)
                continue
            cmd, _, arg = line[1:].partition(" ")
            cmd, arg = cmd.lower(), arg.strip()
            if cmd in ("quit", "exit", "q"):
                break
            elif cmd == "help":
                say(__doc__.split("Inside `chat`")[1].split("\n", 1)[1])
            elif cmd == "where":
                sess.where()
            elif cmd == "captured":
                sess.captured()
            elif cmd == "tree":
                sess.show_tree()
            elif cmd == "stages":
                _stages_help(tree)
            elif cmd == "stage":
                if arg not in tree.stages:
                    _stages_help(tree)
                else:
                    sess.start(arg)
            elif cmd in ("save", "export"):
                sess.export(arg)
            elif cmd == "note":
                sess.note(arg)
            elif cmd == "end":
                if sess.sid:
                    sess.end()
            elif cmd == "restart":
                sess.start("")
            else:
                say(S.yellow(f"Unknown command /{cmd}. Type /help."))
    finally:
        if sess.unsaved and sess.turns:
            sess.export(auto=True)     # quitting never loses a call
        be.close()
    return 0


def cmd_precall(args) -> int:
    """The PRE-CALL prep over HTTP (`/precalls`): a thin client like `chat`. Type as the rep; /note, /plan, /export,
    /end, /quit. With --script FILE, the file's lines (one rep line each, # comments) are said in order."""
    be = Backend(args.url, autostart=not args.no_start)
    if not be.ensure_up():
        say(S.red(f"No bot is running at {args.url}."))
        be.close()
        return 2
    r = be.post("/precalls", {"rep_id": args.rep, "reviewer": args.reviewer, "client": "nbq"})
    if r.status_code != 200:
        say(S.red(f"Could not start a prep ({r.status_code}): {r.text[:300]}"))
        be.close()
        return 2
    sid = r.json()["session_id"]
    say(S.bold(f"Pre-call prep — rep {args.rep}") + S.dim(f"   session {sid}"))
    say(S.dim("Type as the rep about to visit an HCP. /note TEXT, /plan, /export, /end, /quit."))
    say(f"{S.bold('BOT')}  {r.json()['greeting']}")
    script = []
    if args.script:
        script = [x.strip() for x in Path(args.script).read_text(encoding="utf-8").splitlines()
                  if x.strip() and not x.strip().startswith("#")]
    closed, ended = False, False

    def export(path: str = "") -> None:
        base = Path(path) if path else REPO_ROOT / "nbq_exports" / f"PRECALL_{datetime.now():%Y%m%dT%H%M%S}_{sid[:6]}"
        base.parent.mkdir(parents=True, exist_ok=True)
        md = be.get(f"/precalls/{sid}/export?fmt=md")
        js = be.get(f"/precalls/{sid}/export?fmt=json")
        if md.status_code == 200:
            base.with_suffix(".md").write_text(md.text, encoding="utf-8")
            base.with_suffix(".json").write_text(json.dumps(js.json(), indent=1, ensure_ascii=False), encoding="utf-8")
            say(S.dim(f"saved {base.with_suffix('.md')}  (+ .json)"))

    def end() -> None:
        res = be.post(f"/precalls/{sid}/end").json()
        say(S.dim(f"plan saved on the HCP's file: {res.get('written')}"))
        for p in res.get("plan") or []:
            say(S.dim(f"  - ({p['kind']}) {p['text']}"))

    try:
        while True:
            if script:
                line = script.pop(0)
                say(f"{S.bold('REP')}  {line}")
            elif args.script:
                break
            else:
                try:
                    line = input(S.bold("REP  ")).strip()
                except (EOFError, KeyboardInterrupt):
                    say()
                    break
            if not line:
                continue
            if line.startswith("/"):
                cmd, _, arg = line[1:].partition(" ")
                cmd = cmd.lower()
                if cmd in ("quit", "exit", "q"):
                    break
                if cmd == "note":
                    be.post(f"/precalls/{sid}/note", {"text": arg})
                    say(S.dim("note added"))
                elif cmd == "plan":
                    st = be.get(f"/precalls/{sid}").json()
                    for p in st.get("plan") or []:
                        say(S.dim(f"  - ({p['kind']}) {p['text']}"))
                elif cmd in ("export", "save"):
                    export(arg)
                elif cmd == "end":
                    end()
                    ended = True
                    break
                else:
                    say(S.yellow(f"Unknown command /{cmd}."))
                continue
            if closed:
                say(S.yellow("The prep is finished. /end to save the plan, /quit to leave."))
                continue
            r = be.post(f"/precalls/{sid}/turn", {"utterance": line})
            if r.status_code != 200:
                say(S.red(f"ERROR {r.status_code}: {r.text[:300]}"))
                continue
            out = r.json()
            say(f"{S.bold('BOT')}  {out['reply']}")
            for n in (out.get("debrief") or {}).get("notes", []):
                say(S.dim(f"     > {n}"))
            say(S.dim(f"     {out.get('wall_ms')} ms"))
            closed = bool(out.get("closed"))
            if closed and args.script:
                break
        if not ended:
            end()
        export(getattr(args, "save", "") or "")
    finally:
        be.close()
    return 0


def cmd_run(args) -> int:
    """Script format — one rep line per line. Blank lines and lines starting with # are
    ignored. Directives:
      @stage NAME             start the HCP at that stage
      @expect NODE=ANSWER     that question is recorded with that answer (yes/no/... or
                              'answered' for an open question) — ids are shown by `nbq tree`
      @expect stage=NAME      the call reaches that stage
      @expect never-asks=NODE that question is never asked (a branch the rep ruled out)
      @expect commitment~WORD the write-up logs a commitment mentioning WORD (needs @end)
      @expect no-commitments  the write-up logs none (needs @end)
      @expect adverse-event / no-adverse-event                      (needs @end)
      @expect asks=NODE       that question is ASKED (not answered from an inference)
      @skip-check NAME        switch off one of the always-on behaviour checks
      @xfail REASON           the script documents a known limit: it runs and is scored
                              every time but does not fail the run; when it passes, the
                              verdict says to remove the line
      @end                    finish the call and write it up
    Exits 1 if any check fails, so a folder of scripts works as a regression suite."""
    script = Path(args.script)
    if not script.exists():
        say(S.red(f"Script not found: {script}"))
        return 2
    lines = [l.rstrip() for l in script.read_text(encoding="utf-8").splitlines()]
    xfail = parse_xfail(lines)
    stage, expects, skips = parse_directives(lines)
    be, tree, target = _open(args, interactive=False)
    if be is None:
        return 2
    say(S.bold(f"NBQ scripted check — {target.label}  ({script.name})"))
    sess = Session(be, tree, target, reviewer=args.reviewer)
    try:
        if not sess.start(stage):
            return 2
        ended = False
        for raw in lines:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith(("@stage", "@expect", "@skip-check", "@xfail")):
                continue
            if line == "@end":
                sess.end()          # prints what was logged AND what was recorded
                ended = True
                break
            say(S.bold("REP  ") + line)
            sess.turn(line)
            time.sleep(args.pause)
        if not ended:
            say()
            sess.captured()
        sess.verdict = evaluate(sess, stage, expects, skips)
        sess.verdict["xfail"] = xfail
        print_verdict(sess.verdict)
        sess.export(args.save or "")
    finally:
        be.close()
    v = sess.verdict
    if v is not None and v.get("xfail"):
        return 0                    # a documented limit: scored and shown, never a failure
    return 0 if (v is None or v["passed"] == v["total"]) else 1


# ---------------------------------------------------------------------------------------

def main(argv: Optional[list[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(prog="nbq", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-color", action="store_true")
    sub = ap.add_subparsers(dest="cmd")

    def pick_opts(p):
        p.add_argument("--brand", default="", help="e.g. INLEXZO (omit if only one tree)")
        p.add_argument("--role", default="", help="e.g. OS (omit if only one tree)")

    def server_opts(p):
        pick_opts(p)
        p.add_argument("--reviewer", default="", help="your name, recorded in exports")
        p.add_argument("--url", default=DEFAULT_URL, help="where the bot runs")
        p.add_argument("--no-start", action="store_true",
                       help="do not start the bot automatically")
        p.add_argument("--tree", default="", help="a specific tree file instead of --brand/--role")

    p = sub.add_parser("chat", help="talk to the bot as the rep")
    server_opts(p)
    p.add_argument("--stage", default="", help="start this HCP at a stage")
    p = sub.add_parser("run", help="replay a scripted conversation")
    server_opts(p)
    p.add_argument("script")
    p.add_argument("--save", default="",
                   help="export path without extension (default: nbq_exports/<timestamp>)")
    p.add_argument("--pause", type=float, default=0.0,
                   help="seconds between lines, like a real rep pausing")
    p = sub.add_parser("precall", help="the PRE-CALL prep: get ready for a visit (/precalls)")
    p.add_argument("--rep", default="os_001", help="the rep id (os_001, os_002, os_003)")
    p.add_argument("--reviewer", default="", help="your name, recorded in exports")
    p.add_argument("--url", default=DEFAULT_URL, help="where the bot runs")
    p.add_argument("--no-start", action="store_true", help="do not start the bot automatically")
    p.add_argument("--script", default="", help="a file of rep lines to say in order (# comments)")
    p.add_argument("--save", default="", help="export path without extension (default: nbq_exports/PRECALL_<time>)")
    p = sub.add_parser("trees", help="list the brand x role trees available")
    p = sub.add_parser("tree", help="print a tree outline")
    pick_opts(p)
    p.add_argument("file", nargs="?", default="", help="a tree file instead of --brand/--role")
    p = sub.add_parser("validate", help="check a tree file")
    p.add_argument("file", nargs="?", default="")

    args = ap.parse_args(argv)
    Style.enable(not args.no_color)
    if not args.cmd:
        ap.print_help()
        return 0
    return {"chat": cmd_chat, "run": cmd_run, "precall": cmd_precall, "tree": cmd_tree, "trees": cmd_trees,
            "validate": cmd_validate}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
