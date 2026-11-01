"""The debrief tree: ONE domain-authored file the whole conversation is a walk of.

Skeleton = the funnel phases of Flow NBQ; nodes and wordings = the domain team's scripted calls.
Breadth is a sibling, depth is a child with a `when`, richness is a node's `level`. Everything
the engine needs about a node - how to ask it, what its answers can be, what it opens next - is
on the node, so extending the tree extends the behaviour with no code or prompt work.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, Optional

DEFAULT_PATH = "fixtures/jnj/postcall/inlexzo_os_tree.json"


@dataclass
class Node:
    id: str
    level: int
    topic: str
    ask: list[str]
    informs: list[str] = field(default_factory=list)          # Flow NBQ nodes an answer tells us about
    outcomes: dict[str, str] = field(default_factory=dict)    # the node's own closed answer set
    children: list["Node"] = field(default_factory=list)
    when: list[str] = field(default_factory=list)             # parent outcomes that open this child
    when_flags: list[str] = field(default_factory=list)
    unless_flags: list[str] = field(default_factory=list)
    again: bool = False                                       # may be asked a second time (roster check)
    ask_always: bool = False                                  # a catch-all: never counted as already volunteered
    needs: list[str] = field(default_factory=list)            # conditions (conditions.py): without them the QUESTION has no basis
    builds_on: dict = field(default_factory=dict)             # wording -> {assumes, needs[] | guaranteed_by}: what it takes for granted
    tells: dict[str, str] = field(default_factory=dict)       # what an OPEN question's answer also tells us (read, never asked)
    describes_patients: bool = False                          # its replies describe patients already on record
    besides: Optional[dict] = None                            # alternative wording once other nodes were asked

    @classmethod
    def parse(cls, raw: dict) -> "Node":
        return cls(id=raw["id"], level=int(raw.get("level", 2)), topic=raw.get("topic", ""),
                   ask=list(raw["ask"]), informs=list(raw.get("informs") or []),
                   outcomes=dict(raw.get("outcomes") or {}),
                   children=[cls.parse(c) for c in raw.get("children") or []],
                   when=list(raw.get("when") or []), when_flags=list(raw.get("when_flags") or []),
                   unless_flags=list(raw.get("unless_flags") or []), again=bool(raw.get("again")),
                   ask_always=bool(raw.get("ask_always")), needs=list(raw.get("needs") or []),
                   builds_on=dict(raw.get("builds_on") or {}), tells=dict(raw.get("tells") or {}), describes_patients=bool(raw.get("describes_patients")),
                   besides=raw.get("besides"))

    def walk(self) -> Iterator["Node"]:
        yield self
        for c in self.children:
            yield from c.walk()


@dataclass
class Branch:
    id: str
    title: str
    applies: dict
    nodes: list[Node]


@dataclass
class Event:
    id: str
    means: str
    node: str
    repeatable: bool = False
    control: bool = False            # the reply did not answer the pending question
    not_during: str = ""
    unless_stated: str = ""
    only_after: list[str] = field(default_factory=list)   # the questions this follow-up belongs to
    read_by: str = "events"                               # which reading raises it (`waits` has its own)


@dataclass
class DebriefTree:
    phases: dict[str, str]
    flags: dict[str, str]
    placement_at: list[str]
    events: dict[str, Event]
    frame: dict[str, Node]
    branches: list[Branch]
    acks: list[str]
    richness: int
    moves: dict[str, str] = field(default_factory=dict)       # what a reply can DO, conversationally
    facts: dict[str, str] = field(default_factory=dict)       # what the rep may have SAID that a question builds on
    fact_opposites: dict[str, str] = field(default_factory=dict)  # the negated forms, offered to the reading, never built on
    persist: dict = field(default_factory=dict)               # record -> the Flow NBQ stage written back
    recap: dict = field(default_factory=dict)                 # what is read back before closing
    bridges: dict[str, dict] = field(default_factory=dict)    # the glue said around a tree question
    questions: dict[str, dict] = field(default_factory=dict)  # question id -> {asks_for, premise}: what the question IS
    budget: dict = field(default_factory=dict)                # {max_followups}: how many follow-up questions a call asks
    flow_labels: dict[str, dict] = field(default_factory=dict)  # question id -> {label, sentence}: what a UI shows, never spoken

    @classmethod
    def load(cls, path: str | Path = DEFAULT_PATH) -> "DebriefTree":
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        events = {k: Event(id=k, means=v["means"], node=v["node"], repeatable=bool(v.get("repeatable")),
                           control=bool(v.get("control")), not_during=v.get("not_during", ""),
                           unless_stated=v.get("unless_stated", ""), only_after=list(v.get("only_after") or []),
                           read_by=v.get("read_by", "events"))
                  for k, v in d["events"].items()}
        return cls(phases=dict(d["phases"]), flags=dict(d["placement"]["flags"]),
                   placement_at=list(d["placement"]["asked_at"]), events=events,
                   frame={n["id"]: Node.parse(n) for n in d["frame"]},
                   branches=[Branch(id=b["id"], title=b.get("title", ""), applies=b.get("applies") or {},
                                    nodes=[Node.parse(n) for n in b["nodes"]]) for b in d["branches"]],
                   acks=list(d.get("acks") or []), richness=int((d.get("richness") or {}).get("default", 3)),
                   moves=dict(d.get("moves") or {}), bridges=dict(d.get("bridges") or {}),
                   facts=dict((d.get("facts") or {}).get("said") or {}),
                   fact_opposites=dict(((d.get("facts") or {}).get("opposites") or {}).get("said") or {}),
                   persist=dict(d.get("persist") or {}), recap=dict(d.get("recap") or {}),
                   questions={k: dict(v) for k, v in (d.get("questions") or {}).items() if not k.startswith("_")},
                   budget=dict(d.get("budget") or {}),
                   flow_labels={k: dict(v) for k, v in (d.get("flow_labels") or {}).items() if not k.startswith("_")})

    def nodes(self) -> Iterator[Node]:
        for n in self.frame.values():
            yield from n.walk()                       # a frame node may have children (a documented barrier's follow-up)
        for b in self.branches:
            for n in b.nodes:
                yield from n.walk()

    def asks_for(self, nid: str) -> str:
        """What this question asks for, in plain words ('' for a line that asks for nothing: a pause, a lookup)."""
        base = next((n.id for n in self.nodes() if (n.besides or {}).get("id") == nid), nid)     # an alternative wording IS its question
        return (self.questions.get(base) or {}).get("asks_for", "")

    def opening_question(self) -> str:
        """The first question about the visit itself - where continuity belongs ('Last time you logged ...')."""
        return "opener_broad" if self.node("opener_broad") is not None else ""

    def after_heard(self, nid: str, record=None) -> list[str]:
        """The wording(s) to use right after saying back what the rep already raised on this question. An entry may be
        {"say", "needs"}: with a record, only the wordings whose conditions it confirms ('Did any patients come up as
        well?' never after the rep spoke of patients)."""
        from callbot.core.conditions import all_hold
        out = []
        for e in (self.questions.get(nid) or {}).get("after_heard") or []:
            if isinstance(e, dict):
                if record is not None and not all_hold(e.get("needs") or [], record, record.present()):
                    continue
                e = e.get("say", "")
            if e:
                out.append(e)
        return out

    def clarify(self, nid: str) -> list[str]:
        """What the bot says when the rep asks what THIS question means or refers to ('the new patient or the old one?'):
        the domain's wording from the tree, [] when none is authored (a plain 'I mean <topic>.' is said instead)."""
        c = (self.questions.get(nid) or {}).get("clarify") or {}
        return list(c.get("say") or []) if isinstance(c, dict) else list(c)

    def parts(self, nid: str) -> dict[str, dict]:
        """The separate things a question asks for, each with its own wording - {} for a question that asks for one thing."""
        return dict((self.questions.get(nid) or {}).get("parts") or {})

    def canonical(self, nid: str) -> str:
        """The question in a plain form a READING can be shown: its first wording that needs no slot beyond the doctor.
        (Replacing every slot with 'the doctor' once produced 'for the the doctor or the doctor patient'.)"""
        node = self.node(nid)
        asks = list(node.ask) if node is not None else []
        if node is not None and (node.besides or {}).get("id") == nid:
            asks = list(node.besides.get("ask") or asks)
        for wording in asks:
            try:
                return wording.format(dr="the doctor", he="the doctor", his="the doctor's", rep="")
            except (KeyError, IndexError):
                continue
        return node.topic if node is not None else ""

    def premise(self, nid: str) -> str:
        """What this question takes to be the case about the visit ('' when it presumes nothing)."""
        base = next((n.id for n in self.nodes() if (n.besides or {}).get("id") == nid), nid)
        return (self.questions.get(base) or {}).get("premise", "")

    def node(self, nid: str) -> Optional[Node]:
        """By id - or by the id of its alternative wording ('challenge_sweep_besides')."""
        return next((n for n in self.nodes() if n.id == nid or (n.besides or {}).get("id") == nid), None)

    def _source(self, nid: str, present: set[str]):
        """(ask, builds_on) of this question as it stands in the first applicable branch that holds it (a question asked
        in several branches carries branch-specific wordings), else wherever it is defined."""
        for b in self.branches:
            if applies(b.applies, present):
                for top in b.nodes:
                    for n in top.walk():
                        if n.id == nid:
                            return n.ask, n.builds_on
                        if (n.besides or {}).get("id") == nid:
                            return n.besides.get("ask") or [], n.besides.get("builds_on") or {}
        n = self.frame.get(nid) or self.node(nid)
        if n is None:
            return None
        if (n.besides or {}).get("id") == nid:
            return n.besides.get("ask") or [], n.besides.get("builds_on") or {}
        return n.ask, n.builds_on

    def wordings(self, nid: str, present: set[str], record=None) -> list[str]:
        """The wordings of this question that may be SAID now: those of the first applicable branch that holds it,
        minus every wording whose `builds_on` the record cannot vouch for - and of what is left, the most specific
        (the one building on the most that WAS said). With no record (tools, tests) every wording is returned.
        [] means the question cannot be worded honestly right now; the walk then passes over it."""
        source = self._source(nid, present)
        if source is None:
            return []
        ask, builds_on = source
        if record is None:
            return list(ask)
        tiers = self._eligible(ask, builds_on, record, present)
        return list(tiers[0][1]) if tiers else []

    @staticmethod
    def _eligible(ask, builds_on, record, present) -> list[tuple[int, list[str]]]:
        """[(specificity, wordings)] most specific first. Only what the rep SAID makes a wording more specific
        (`said:`, `outcome:`, `answered:`); a position condition (`phase:`, `flag:`, `event:`, `known:`) licenses a wording
        without ranking it above a plain one - else every loaded wording would always beat the plain ones."""
        from callbot.core.conditions import all_hold, specificity
        tiers: dict[int, list[str]] = {}
        for w in ask:
            needs = (builds_on.get(w) or {}).get("needs") or []
            if all_hold(needs, record, present):
                tiers.setdefault(specificity(needs), []).append(w)
        return sorted(tiers.items(), reverse=True)

    def tiers(self, nid: str, present: set[str], record) -> list[list[str]]:
        """The wordings that may be said now, as tiers from most to least specific: a tier whose wordings cannot be
        filled (an unknown pronoun) must not lose the QUESTION - the next tier is tried."""
        src = self._source(nid, present)
        return [ws for _k, ws in self._eligible(src[0], src[1], record, present)] if src else []

    def branch_node_ids(self) -> set[str]:
        return {n.id for b in self.branches for top in b.nodes for n in top.walk()}

    def case_phases(self) -> dict[str, str]:
        """The phases a PATIENT can be in (no-patient is a state of the HCP, not of a case)."""
        return {k: v for k, v in self.phases.items() if k != "A"}

    def identity_nodes(self) -> tuple[str, ...]:
        return ("greet_ready", "id_who", "id_name", "id_lookup", "id_what_differs", "id_spell_last", "id_city_state",
                "id_confirm_match", "id_confirm_as_provided", "other_hcps_names", "other_hcps_confirm")

    def open_topics(self, asked: list[str], present: set[str], still_open: tuple[str, ...] = ()) -> dict[str, str]:
        """Nodes not asked yet IN THE BRANCHES THAT APPLY -> their topic: where volunteered content may
        be filed. Offering the whole tree made the model file one tangent under ten topics."""
        out: dict[str, str] = {}
        for b in self.branches:
            if not applies(b.applies, present):
                continue
            for top in b.nodes:
                for n in top.walk():
                    unasked = n.id not in asked and not n.ask_always
                    if (unasked or n.id in still_open) and n.id not in out and n.topic:   # asked but never answered counts
                        out[n.id] = n.topic
        return out

def applies(rule: dict, present: set[str]) -> bool:
    return (all(t in present for t in rule.get("has", []))
            and (not rule.get("any") or any(t in present for t in rule["any"]))
            and not any(t in present for t in rule.get("lacks", [])))
