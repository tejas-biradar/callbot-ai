"""Behavioural checks on a call — what a person READING the transcript would object to.

Shared by `legacy/tools/stress` (generated calls) and `apps/nbq run` (scripted scenarios).

Why this module exists: the stress harness scored what the bot RECORDED (action kinds,
recorded answers, stages) and never what it SAID or ASKED. A live nbq run read as a
conversation exposed six defects the counters could not see:

  A  an interruption (off-topic remark, a question to the bot, confusion) dropped the pending
     tree question, so the rep's answer right after it was lost
  B  an unanswered yes/no question was skipped by following its most LIKELY answer — the bot
     asked "what's stopping him from prescribing?" straight after "he wants to go ahead"
  C  a correction ("wait no, he hasn't decided") was scored against the wrong question and
     never revised the earlier answer
  D  declines / recaps / clarifications restarted the debrief with a menu instead of returning
     to the pending question
  E  declined off-topic chatter showed up in the recap as if it had been logged
  F  a side-effect report that ANSWERED "anything notable?" was never recorded (the adverse-
     event route bypassed the tree), and the question was asked again

Found later, by new scenarios (the generated calls could not produce it):

  G  a question asked AGAIN although its answer was already recorded
  H  the rep answered a question before being asked ("there's a patient AND he's going
     ahead") and the bot asked it anyway

Every check here takes plain data — turn rows and the tree — so it runs on a live export as
readily as on an in-process call. Each returns (ok, detail).

A turn row needs: `rep` (what the rep said), `bot` (the reply), `kind`, `asked` (tree node
pending AFTER the reply, '' if none), `node` (tree node the reply asked, '' if none),
`path` (recorded answers after the turn), and optionally `interruption` (True when the rep
line was not visit content).
"""

from __future__ import annotations

import re
from typing import Iterable, Optional

from callbot.legacy.query_graph import QueryGraph

INTERRUPTION_KINDS = {"DECLINE", "RECAP"}

# A reply to an interruption must return to the visit where it left off — not restart it.
_RESTART_RE = re.compile(
    r"who did you see|what did you (cover|discuss)|what would you like to (capture|log)"
    r"|what .{0,20}like to capture next|products,? samples|samples,? access",
    re.IGNORECASE)

_STOP = {"about", "there", "their", "these", "those", "which", "would", "could", "should",
         "really", "actually", "anyway", "sorry", "thanks", "going", "doing", "where", "while",
         "after", "before", "again", "still", "since", "that's", "what's", "don't", "can't"}


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z][a-z']{4,}", (text or "").lower()) if w not in _STOP}


# ---- tree reachability --------------------------------------------------------------

def reachable(qg: QueryGraph, start: str) -> set[str]:
    """Every non-terminal node reachable from `start` (inclusive) by answers, `next` or jumps."""
    seen: set[str] = set()
    stack = [start]
    while stack:
        nid = stack.pop()
        n = qg.node(nid)
        if not n or nid in seen or qg.is_terminal(nid):
            continue
        seen.add(nid)
        stack += [(e or {}).get("to") for e in (n.get("on") or {}).values()]
        stack += [n["next"]] if n.get("next") else []
        stack += [t.get("to") for t in (n.get("transitions") or [])]
    return seen


def excluded_by_answers(qg: QueryGraph, answers: dict[str, str]) -> set[str]:
    """Nodes that can ONLY be reached through an answer the rep did not give.

    For each gate the rep answered, the nodes behind its OTHER outcomes, minus anything also
    reachable through the answer they gave (branches that rejoin are not contradictions)."""
    out: set[str] = set()
    for gate, given in answers.items():
        n = qg.node(gate) or {}
        on = n.get("on") or {}
        if n.get("kind") != "gate" or given not in on:
            continue
        via_given = reachable(qg, on[given]["to"])
        for ans, edge in on.items():
            if ans != given:
                out |= reachable(qg, edge["to"]) - via_given
    return out


# ---- the checks -----------------------------------------------------------------------

def check_no_contradicted_branch(rows: list[dict], qg: QueryGraph,
                                 answers: dict[str, str]) -> tuple[bool, str]:
    """B: the bot never asks a question from a branch the rep's own answers ruled out.

    If rows carry `answers_so_far` (what the rep had said UP TO that turn — the stress
    simulator knows), each question is judged against those, so asking the "yes" branch before
    the rep corrected themselves to "no" is not held against the bot. Otherwise the final
    answers are used for every turn."""
    banned_final = excluded_by_answers(qg, answers)
    bad = []
    for i, r in enumerate(rows, 1):
        node = r.get("node")
        if not node:
            continue
        so_far = r.get("answers_so_far")
        banned = excluded_by_answers(qg, so_far) if so_far is not None else banned_final
        if node in banned:
            bad.append(f"turn {i} asked {node}")
    return (not bad, "; ".join(bad))


def check_pending_survives_interruptions(rows: list[dict]) -> tuple[bool, str]:
    """A: after an interruption the tree question that was pending is STILL pending — so the
    rep's answer when they come back is scored against it."""
    bad = []
    for i in range(1, len(rows)):
        r, prev = rows[i], rows[i - 1]
        if not _is_interruption(r):
            continue
        pending = prev.get("asked") or ""
        if pending and r.get("asked") != pending:
            bad.append(f"turn {i + 1} ({r.get('kind')}) dropped pending {pending}")
    return (not bad, "; ".join(bad))


def check_no_restart_after_interruption(rows: list[dict]) -> tuple[bool, str]:
    """D: an interruption is handled, then the debrief carries on — no 'what did you cover?'."""
    bad = [f"turn {i}: \"{r.get('bot', '')[:90]}\""
           for i, r in enumerate(rows, 1)
           if _is_interruption(r) and _RESTART_RE.search(r.get("bot", ""))]
    return (not bad, "; ".join(bad))


def check_declined_content_not_logged(rows: list[dict],
                                      logged: Optional[dict] = None) -> tuple[bool, str]:
    """E: what the bot declined never reappears as captured content — in a recap or the
    write-up."""
    declined = [r.get("rep", "") for r in rows if r.get("kind") == "DECLINE"]
    if not declined:
        return True, ""
    content = set().union(*(_words(r.get("rep", "")) for r in rows
                            if r.get("kind") != "DECLINE")) if rows else set()
    tokens = set().union(*(_words(d) for d in declined)) - content
    if not tokens:
        return True, ""
    bad = []
    for i, r in enumerate(rows, 1):
        if r.get("kind") == "RECAP":
            hit = tokens & _words(r.get("bot", ""))
            if hit:
                bad.append(f"recap at turn {i} repeats declined {sorted(hit)}")
    if logged:
        text = " ".join(str(logged.get(k) or "") for k in ("key_points", "objections",
                                                          "commitments"))
        hit = tokens & _words(text)
        if hit:
            bad.append(f"write-up contains declined {sorted(hit)}")
    return (not bad, "; ".join(bad))


def check_expected_answers(final_path: Iterable[str],
                           answers: dict[str, str]) -> tuple[bool, str]:
    """C, F: every answer the rep gave is recorded, with the answer they FINALLY gave (after
    any correction) — not missing, not the pre-correction value."""
    recorded: dict[str, str] = {}
    for entry in final_path:
        node, _, ans = entry.partition(":")
        recorded[node] = ans                     # the latest recording of a node wins
    bad = []
    for node, want in answers.items():
        got = recorded.get(node)
        if got is None:
            bad.append(f"{node} never recorded (wanted {want})")
        elif want != "answered" and got != want:
            bad.append(f"{node} recorded {got}, wanted {want}")
    return (not bad, "; ".join(bad))


def check_no_reask_of_recorded(rows: list[dict], qg: QueryGraph) -> tuple[bool, str]:
    """G: the bot never asks a question whose answer is already recorded. (A node on a cycle
    in the tree may legitimately come round again, so it is exempt.)"""
    bad = []
    for i, r in enumerate(rows, 1):
        node = r.get("node") or ""
        if not node or qg.on_cycle(node):
            continue
        if node in {p.partition(":")[0] for p in (r.get("path") or [])}:
            bad.append(f"turn {i} asked {node}, already recorded")
    return (not bad, "; ".join(bad))


def check_volunteered_not_reasked(rows: list[dict]) -> tuple[bool, str]:
    """H: a question the rep answered BEFORE being asked is not asked afterwards - unless the
    rep corrected that answer in between. Rows mark `volunteered` nodes (the simulator knows
    them) and `corrected` nodes."""
    said: dict[str, int] = {}
    bad = []
    for i, r in enumerate(rows, 1):
        for n in r.get("corrected") or []:
            said.pop(n, None)
        for n in r.get("volunteered") or []:
            said.setdefault(n, i)
        node = r.get("node") or ""
        if node in said:
            bad.append(f"turn {i} asked {node}, which the rep answered unasked at turn "
                       f"{said.pop(node)}")
    return (not bad, "; ".join(bad))


def phrasing_flags(kind: str, text: str) -> list[str]:
    """Soft signals worth a human look: stacked questions, long replies, invented option lists."""
    low = (text or "").lower()
    f = []
    if text.count("?") > 1:
        f.append("stacked questions")
    if len(text.split()) > 30 and kind != "RECAP":
        f.append(f"long ({len(text.split())} words)")
    if "e.g." in low or "i.e." in low:
        f.append("e.g. list")
    if re.search(r"\([^)]*[,/][^)]*\)", text):
        f.append("parenthetical list")
    if re.search(r": [^?]{3,60}, [^?]{3,60},? or (something else|anything else)", low):
        f.append("offers invented options")
    return f


def run_all(rows: list[dict], qg: QueryGraph, answers: dict[str, str],
            logged: Optional[dict] = None) -> dict[str, tuple[bool, str]]:
    final_path = rows[-1].get("path", []) if rows else []
    return {
        "no_contradicted_branch": check_no_contradicted_branch(rows, qg, answers),
        "pending_survives_interruptions": check_pending_survives_interruptions(rows),
        "no_restart_after_interruption": check_no_restart_after_interruption(rows),
        "declined_content_not_logged": check_declined_content_not_logged(rows, logged),
        "expected_answers_recorded": check_expected_answers(final_path, answers),
        "no_reask_of_recorded": check_no_reask_of_recorded(rows, qg),
        "volunteered_not_reasked": check_volunteered_not_reasked(rows),
    }


def _is_interruption(r: dict) -> bool:
    if "interruption" in r:
        return bool(r["interruption"])
    return r.get("kind") in INTERRUPTION_KINDS or bool(r.get("clarify"))
