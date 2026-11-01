"""The question flow as a UI shows it: which questions are queued, which one is being asked, which were answered, skipped
or dropped, and which were added because of what the rep said - plus what came from the account's file.

Shared by the debrief (`postcall/service.py`) and the pre-call prep (`precall/service.py`); each builds the inputs from its
own record and walk, this keeps the status of every question across turns so a change can be shown as it happens. It only
REPORTS: nothing here decides what is asked."""

from __future__ import annotations

from typing import Callable

VERSION = 1

# status values, in the order a question normally moves through them
QUEUED, CURRENT, ANSWERED, NO_ANSWER, SKIPPED, LEFT_OUT, DROPPED = (
    "queued", "current", "answered", "no_answer", "skipped", "left_out", "dropped")
OPEN = (QUEUED, CURRENT)

# who logged an item on file, as a UI says it (the reimbursement team's records never reach this point)
WHO = {"field reimbursement manager": "the field reimbursement manager", "account manager": "the account manager",
       "another rep": "another rep", "rep call note": "another rep", "msl": "the MSL"}


def who_logged(b: dict) -> str:
    """'you', 'another rep', 'the account manager', 'detected from notes' or "the account's file"."""
    if b.get("mine"):
        return "you"
    if b.get("detected"):
        return "detected from notes"
    return WHO.get(b.get("source") or "", "the account's file")


def tree_labels(tree, nid: str, fill: dict[str, str]) -> tuple[str, str]:
    """(label, sentence) of a question for the panel: the tree's `flow_labels` (drafts for domain approval), else its recap
    name, else its topic. `fill` supplies {barrier} / {contact}, always with a plain fallback."""
    n = tree.node(nid)
    entry = tree.flow_labels.get(nid) or {}
    label = entry.get("label") or (tree.recap.get("nodes") or {}).get(nid) or (n.topic if n else nid)
    sentence = entry.get("sentence") or label
    label, sentence = (t.format_map(fill) for t in (label, sentence))
    return label[:1].upper() + label[1:], sentence[:1].upper() + sentence[1:]


class FlowView:
    """The status of every question shown so far in one call, kept across turns."""

    def __init__(self, core: str) -> None:
        self.core = core
        self.items: dict[str, dict] = {}
        self.turn = 0                    # 0 = the call's opening line
        self._done = 0
        self._files: dict[str, int] = {}   # account-file entry id -> the turn it was first spoken
        self._open_order: list[str] = []    # the open questions (current + queued) in order, as last shown

    def update(self, *, resolved: dict[str, tuple[str, str, str]], current: str, upcoming: list[str],
               info: Callable[[str], tuple[str, str, str]], because: Callable[[str], str],
               asks: dict[str, int], lines: dict[str, str], account_file: list[dict]) -> dict:
        """Fold this turn's state in and return the `flow` block of the response.

        resolved: id -> (status, reason, the rep's words) for every question no longer open.
        current: the question this turn's line asks ('' when none). upcoming: the walk's projection, in order.
        info(id) -> (label, sentence, topic, section). because(id) -> why a question was added after the opening line.
        asks: id -> times asked. lines: id -> the last line that asked it. account_file: entries with a stable `id`."""
        changes: list[dict] = []
        for nid in list(resolved) + ([current] if current else []) + list(upcoming):
            if nid in self.items:
                continue
            label, sentence, topic, section = info(nid)
            added = self.turn > 0
            self.items[nid] = {"id": nid, "label": label, "sentence": sentence, "topic": topic, "section": section, "status": "",
                               "reason": "", "words": "", "new": added, "because": because(nid) if added else "",
                               "added_turn": self.turn, "changed_turn": self.turn, "asks": 0, "line": "", "before": ""}
        for nid, it in self.items.items():
            if nid in resolved:
                status, reason, words = resolved[nid]
            elif nid == current:
                status, reason, words = CURRENT, "", ""
            elif nid in upcoming:
                status, reason, words = QUEUED, "", ""
            elif it["status"] in OPEN or not it["status"]:
                status, reason, words = DROPPED, "no_longer_needed", ""
            else:
                status, reason, words = it["status"], it["reason"], it["words"]
            again = status == CURRENT and it["status"] == CURRENT and asks.get(nid, 0) > it["asks"]
            it["asks"] = asks.get(nid, 0)
            it["line"] = lines.get(nid, it["line"])
            if again:
                reason = "asked_again"
            if (status, reason) != (it["status"], it["reason"]) or again:
                if status != it["status"] or again:
                    changes.append({"id": nid, "from": it["status"] or None, "to": status, "reason": reason})
                it["changed_turn"] = self.turn
                if status not in OPEN and it["status"] in OPEN + ("",):
                    it["order"] = self._done
                    self._done += 1
            it.update(status=status, reason=reason, words=words or it["words"])
        order = {nid: i for i, nid in enumerate(upcoming)}
        done = sorted((it for it in self.items.values() if it["status"] not in OPEN), key=lambda x: x.get("order", 0))
        cur = [it for it in self.items.values() if it["status"] == CURRENT]
        queued = sorted((it for it in self.items.values() if it["status"] == QUEUED), key=lambda x: order.get(x["id"], 99))
        # where a question added this turn slots in (the open question it comes before), and which queued questions MOVED
        # UP: one now ahead of a question it was behind last turn (a new branch placed it earlier). Reported, never decided.
        now_open = [it["id"] for it in cur + queued]
        for i, nid in enumerate(now_open):
            it = self.items[nid]
            if it["new"] and it["added_turn"] == self.turn:
                it["before"] = now_open[i + 1] if i + 1 < len(now_open) else ""
        kept = [nid for nid in now_open if nid in self._open_order]
        before = {nid: i for i, nid in enumerate(nid for nid in self._open_order if nid in kept)}
        for i, nid in enumerate(kept):
            if i < before[nid] and self.items[nid]["status"] == QUEUED:
                changes.append({"id": nid, "from": QUEUED, "to": QUEUED, "reason": "moved_up",
                                "past": [o for o in kept[i + 1:] if before[o] < before[nid]]})
        self._open_order = now_open
        files = []
        for e in account_file:
            if e.get("spoken") and e["id"] not in self._files:
                self._files[e["id"]] = self.turn
            spoken_turn = self._files.get(e["id"])
            files.append({**e, "spoken_turn": spoken_turn, "this_turn": spoken_turn == self.turn and bool(e.get("spoken"))})
        out = {"version": VERSION, "core": self.core, "turn": self.turn, "current": current,
               "questions": [{k: v for k, v in it.items() if k != "order"} for it in done + cur + queued],
               "changes": changes, "account_file": files,
               "counts": {s: sum(1 for it in self.items.values() if it["status"] == s)
                          for s in (QUEUED, CURRENT, ANSWERED, NO_ANSWER, SKIPPED, LEFT_OUT, DROPPED)}}
        self.turn += 1
        return out
