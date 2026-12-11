"""The domain team's question inventory: what the bot may ask, in their words.

The policy chooses an INTENT from the visit record; the wording is one of that intent's approved
variants with its slots filled. No question is ever written by a model - wording drift
("support needed from you", "Dr. (name)", "any sample requests?") is impossible by
construction, and the text is available instantly.
"""

from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

DEFAULT_PATH = "fixtures/jnj/postcall/inlexzo_os_tree.json"

# An acknowledgement the scripts put in front of a question ("Got it.", "Thanks -"). It is
# chosen when the line is rendered and is not part of the intent.
_ACK = re.compile(r"^(?:(?:Got it|Okay|Thanks|Understood|Thank you)\s*[.,!]?\s*[-–—]?\s*)+", re.I)

_NAME = r"[A-Z][\w'\-]+"
_SLOT_PATTERNS = {
    "rep": _NAME,
    "dr": rf"(?:Doctor|Dr\.)\s+{_NAME}(?:\s+{_NAME})?",
    "dr_full": rf"(?:Doctor|Dr\.)\s+{_NAME}(?:\s+{_NAME})?",
    "account": r".+?",
    "nth": r"\d+(?:st|nd|rd|th)",
    "nth2": r"\d+(?:st|nd|rd|th)",
    "when": r".+?",
    "he": r"(?:he|she|they)",
    "his": r"(?:his|her|their)",
    "pending_question": r".+",
    "barrier_1": r".+?",            # a documented account barrier's spoken form (account_barriers.py `say`)
    "barrier_2": r".+?",
    "barrier_1_when": r".+?",
    "barrier_2_when": r".+?",
}


def strip_ack(line: str) -> str:
    """The question without its leading acknowledgement, first letter restored."""
    body = _ACK.sub("", (line or "").strip(), count=1).strip()
    return body[:1].upper() + body[1:] if body else body


def _pattern(variant: str) -> re.Pattern:
    out, pos = [], 0
    for m in re.finditer(r"\{(\w+)\}", variant):
        out.append(re.escape(variant[pos:m.start()]))
        out.append(f"(?P<{m.group(1)}>{_SLOT_PATTERNS[m.group(1)]})")
        pos = m.end()
    out.append(re.escape(variant[pos:]))
    return re.compile("^" + "".join(out) + "$", re.I | re.S)


@dataclass
class Intent:
    id: str
    group: str
    asks: str
    fills: list[str]
    variants: list[str]
    tree_nodes: list[str] = field(default_factory=list)   # nodes of the domain tree an answer informs
    patterns: list[re.Pattern] = field(default_factory=list, repr=False)


class Inventory:
    def __init__(self, data: dict) -> None:
        self.acks: list[str] = list(data.get("acks") or [])
        self.intents: dict[str, Intent] = {}
        for raw in data["intents"]:
            it = Intent(id=raw["id"], group=raw["group"], asks=raw.get("asks", ""),
                        fills=list(raw.get("fills") or []), variants=list(raw["variants"]),
                        tree_nodes=list(raw.get("tree_nodes") or []))
            it.patterns = [_pattern(v) for v in it.variants]
            if it.id in self.intents:
                raise ValueError(f"duplicate intent id: {it.id}")
            self.intents[it.id] = it
        # A fully literal variant must win over a slotted one that could swallow it
        # ("Yes, I'm here. {pending_question}" matches anything that starts that way).
        self._order = sorted(((it.id, i) for it in self.intents.values()
                              for i in range(len(it.variants))),
                             key=lambda k: self.intents[k[0]].variants[k[1]].count("{"))

    @classmethod
    def load(cls, path: str | Path = DEFAULT_PATH) -> "Inventory":
        """The wordings live ON the tree's nodes; the inventory is just the index over them."""
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if "branches" not in data:
            return cls(data)
        intents: dict[str, dict] = {}

        def add(n: dict, group: str) -> None:
            it = intents.setdefault(n["id"], {"id": n["id"], "group": group, "asks": n.get("topic", ""),
                                              "fills": [], "variants": [], "tree_nodes": n.get("informs", [])})
            # a question asked in several branches carries branch-specific wordings: index them ALL
            it["variants"] += [v for v in n["ask"] if v not in it["variants"]]
            alt = n.get("besides")
            if alt:
                intents.setdefault(alt["id"], {"id": alt["id"], "group": group, "asks": n.get("topic", ""),
                                               "fills": [], "variants": alt["ask"], "tree_nodes": n.get("informs", [])})
            for c in n.get("children") or []:
                add(c, group)

        for n in data["frame"]:
            add(n, "frame")
        for b in data["branches"]:
            for n in b["nodes"]:
                add(n, b["id"])
        # a two-part question's PART wordings ('Do you know where the insertion will take place?') are tree wordings too:
        # indexed under their question, so a spoken part is matched back to it. They are never picked as a wording of the
        # whole question - the engine renders from the tree's tiers (`only=`), which hold the node's own `ask`.
        for qid, q in (data.get("questions") or {}).items():
            if isinstance(q, dict) and qid in intents:
                for part in (q.get("parts") or {}).values():
                    intents[qid]["variants"] += [v for v in part.get("ask") or [] if v not in intents[qid]["variants"]]
                heard = [v.get("say", "") if isinstance(v, dict) else v for v in q.get("after_heard") or []]
                intents[qid]["variants"] += [v for v in heard if v and v not in intents[qid]["variants"]]
        inv = cls({"acks": data.get("acks") or [], "intents": list(intents.values())})
        inv.drafts = {w for ws in (data.get("draft_wordings") or {}).values() if isinstance(ws, list) for w in ws}
        return inv

    def match(self, line: str) -> Optional[tuple[str, int, dict]]:
        """(intent id, variant index, slot values) for a spoken line, or None."""
        body = strip_ack(line)
        for iid, i in self._order:
            m = self.intents[iid].patterns[i].match(body)
            if m:
                return iid, i, m.groupdict()
        return None

    def render(self, intent_id: str, slots: Optional[dict] = None, *, variant: Optional[int] = None,
               ack: Optional[str] = None, rng: Optional[random.Random] = None,
               only: Optional[list[str]] = None) -> str:
        """One approved wording of the intent. A variant whose slots cannot all be filled is
        never chosen - a question with a hole in it is worse than a plainer one."""
        it = self.intents[intent_id]
        slots = {k: v for k, v in (slots or {}).items() if v}
        usable = [i for i, v in enumerate(it.variants)
                  if all(s in slots for s in re.findall(r"\{(\w+)\}", v))]
        if only is not None:                      # STRICT: only what the record licenses (tree.wordings) - falling
            usable = [i for i in usable if it.variants[i] in only]      # back to 'any wording' is how a false claim got said
        approved = [i for i in usable if it.variants[i] not in getattr(self, "drafts", set())]
        usable = approved or usable               # an engineering draft is only ever a fallback
        if not usable:
            raise KeyError(f"{intent_id}: no variant can be filled from slots {sorted(slots)}")
        if variant is None or variant not in usable:
            variant = (rng or random).choice(usable)
        text = it.variants[variant].format(**slots)
        if ack:
            text = f"{ack} {text}"
        return text
