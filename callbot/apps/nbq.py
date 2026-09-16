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
    /save       save the transcript to a file you can share
    /end        finish the call and show what would be logged
    /restart    start a fresh call
    /help       this list
    /quit       leave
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
            lines.append(f"  {here} {q}{done}" if cur != mark else S.bold(f"  {here} {q}") + done)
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
    def __init__(self, be: Backend, tree: Tree, target: Target) -> None:
        self.be, self.tree, self.target = be, tree, target
        self.sid = ""
        self.path: list[str] = []          # "node:answer" entries recorded so far
        self.stage = ""
        self.asked = ""
        self.log: list[str] = []           # transcript lines for /save

    def note(self, line: str) -> None:
        self.log.append(line)

    def start(self, stage: str = "") -> bool:
        if stage:
            r = self.be.post("/test/reset", {"rep_id": self.target.rep_id,
                                            "hcp_id": self.target.hcp_id,
                                            "product": self.tree.product, "stage": stage})
            if r.status_code == 404:
                say(S.yellow("Jumping to a stage needs TEST_ENDPOINTS_ENABLED=true in the .env "
                             "file (then restart the bot). Starting from the beginning instead."))
            elif r.status_code != 200:
                say(S.yellow(f"Could not set the stage ({r.status_code}). Starting normally."))
        say(S.dim("Preparing the account — the very first call can take up to a minute ..."))
        r = self.be.post("/calls", {"rep_id": self.target.rep_id,
                                    "hcp_id": self.target.hcp_id})
        if r.status_code != 200:
            say(S.red(f"Could not start a call ({r.status_code}): {r.text[:200]}"))
            return False
        body = r.json()
        self.sid = body["session_id"]
        self.path, self.stage, self.asked = [], "", ""
        self.log = [f"# NBQ validation transcript — {datetime.now():%Y-%m-%d %H:%M}",
                    f"Tree: {self.tree.path.name} ({self.tree.product}, {self.tree.roles})",
                    f"Rep: {self.target.rep_id} ({self.target.role})   "
                    f"HCP: {self.target.hcp_name}   "
                    f"Starting stage: {stage or 'from the beginning'}", ""]
        greeting = body.get("greeting", "")
        say()
        say(S.bold("BOT  ") + greeting)
        self.note(f"BOT: {greeting}")
        return True

    def turn(self, text: str) -> None:
        self.note(f"REP: {text}")
        r = self.be.post(f"/calls/{self.sid}/turn", {"utterance": text})
        if r.status_code == 404:
            say(S.yellow("That call has ended. Type /restart to begin another."))
            return
        if r.status_code != 200:
            say(S.red(f"The bot returned an error ({r.status_code}): {r.text[:200]}"))
            return
        t = r.json()
        reply = t.get("reply", "")
        say(S.bold("BOT  ") + reply)
        self.note(f"BOT: {reply}")
        self._annotate(t)

    def _annotate(self, t: dict) -> None:
        """What changed in the tree on this turn, in the domain team's words."""
        notes: list[str] = []
        new = [p for p in (t.get("qg_path") or []) if p not in self.path]
        for entry in new:
            nid, _, ans = entry.partition(":")
            notes.append(S.green(f"recorded: \"{self.tree.said(nid)}\" -> "
                                 f"{self.tree.answer_label(nid, ans)}"))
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
            notes.append(S.dim(f"now asking: \"{self.tree.said(asked)}\"   "
                               f"[{self.tree.stage_label(self.tree.nodes.get(asked, {}).get('stage', ''))}]"))
        elif kind == "ASK":
            notes.append(S.dim("now asking: a follow-up from the last visit (not a tree question)"))
        self.asked = asked
        for n in notes:
            say("     " + n)
            self.note(f"     [{_strip_ansi(n)}]")
        say()

    # ---- slash commands ----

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

    def captured(self) -> None:
        if not self.path:
            say(S.dim("Nothing recorded against the tree yet."))
            return
        say(S.bold("Recorded so far:"))
        for i, entry in enumerate(self.path, 1):
            nid, _, ans = entry.partition(":")
            say(f"  {i}. \"{self.tree.said(nid)}\"  ->  {self.tree.answer_label(nid, ans)}")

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
            return
        i = (r.json() or {}).get("interaction") or {}
        say(S.bold("What would be logged:"))
        for label, key in (("Products", "products_discussed"), ("Barriers / objections",
                           "objections"), ("Commitments", "commitments"),
                           ("Key points", "key_points"), ("Sentiment", "sentiment")):
            v = i.get(key)
            if key == "products_discussed" and isinstance(v, list):
                v = [self.target.brand_names.get(x, x) for x in v]
            if isinstance(v, list):
                v = "; ".join(str(x) for x in v) or "-"
            say(f"  {label:22s} {v or '-'}")
        say(f"  {'Adverse event':22s} {'YES — routed to safety' if i.get('adverse_event_flag') else 'no'}")
        self.captured()
        self.note("")
        self.note("## Logged")
        self.note(json.dumps(i, indent=2))
        self.sid = ""

    def save(self, target: str = "") -> None:
        out = Path(target) if target else REPO_ROOT / (
            f"nbq_transcript_{datetime.now():%Y%m%d_%H%M%S}.md")
        body = list(self.log) + ["", "## Recorded against the tree"] + [
            f"- \"{self.tree.said(p.partition(':')[0])}\" -> "
            f"{self.tree.answer_label(p.partition(':')[0], p.partition(':')[2])}"
            for p in self.path]
        out.write_text("\n".join(body) + "\n", encoding="utf-8")
        say(S.green(f"Saved: {out}"))


def _strip_ansi(s: str) -> str:
    import re
    return re.sub(r"\033\[[0-9;]*m", "", s)


def _stages_help(tree: Tree) -> None:
    say(S.bold("Stages you can start at (use /stage NAME):"))
    for sid, st in tree.stages.items():
        say(f"  {sid:28s} {st.get('label', '')}")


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
    sess = Session(be, tree, target)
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
            elif cmd == "save":
                sess.save(arg)
            elif cmd == "end":
                if sess.sid:
                    sess.end()
            elif cmd == "restart":
                sess.start("")
            else:
                say(S.yellow(f"Unknown command /{cmd}. Type /help."))
    finally:
        be.close()
    return 0


def cmd_run(args) -> int:
    """Script format — one rep line per line. Blank lines and lines starting with # are
    ignored. `@stage NAME` (first line) starts the HCP at that stage. `@end` finishes the
    call and shows what would be logged."""
    script = Path(args.script)
    if not script.exists():
        say(S.red(f"Script not found: {script}"))
        return 2
    lines = [l.rstrip() for l in script.read_text(encoding="utf-8").splitlines()]
    stage = ""
    if lines and lines[0].strip().startswith("@stage"):
        stage = lines.pop(0).split(None, 1)[1].strip() if len(lines[0].split()) > 1 else ""
    be, tree, target = _open(args, interactive=False)
    if be is None:
        return 2
    say(S.bold(f"NBQ scripted check — {target.label}  ({script.name})"))
    sess = Session(be, tree, target)
    try:
        if not sess.start(stage):
            return 2
        ended = False
        for raw in lines:
            line = raw.strip()
            if not line or line.startswith("#"):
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
        sess.save(args.save or "")
    finally:
        be.close()
    return 0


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
    p.add_argument("--save", default="", help="transcript file (default: timestamped)")
    p.add_argument("--pause", type=float, default=0.0,
                   help="seconds between lines, like a real rep pausing")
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
    return {"chat": cmd_chat, "run": cmd_run, "tree": cmd_tree, "trees": cmd_trees,
            "validate": cmd_validate}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
