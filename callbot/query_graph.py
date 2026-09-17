"""Product query graph - the domain team's conversation tree, as a traversable object.

A product's debrief is no longer a FLAT list walked the same way for every HCP: it is a
stage-gated graph (see `fixtures/jnj/query_graphs/*.json`, built from the domain team's
network tree). Each HCP x product sits at a STAGE; the stage selects the branch, and the
branch supplies the open topics for this visit.

Two node kinds matter to the dialogue core:
  * gate    - a closed-answer question whose answer ADVANCES the stage (`on[answer]`)
  * capture/topic - an open question that logs one fact and moves on (`next`)

Why this helps LATENCY (not just domain correctness): the next question becomes ENUMERABLE
before the rep answers. `branch()` gives the deterministic picker a 1-3 node pool instead of
the whole product list, and `outcomes()` lets the API pre-phrase EVERY answer of a gate in
parallel with the classifier - so a gate turn hits the speculation fast path whichever way
the rep answers. See `speculation` in the JSON and `apps/api.py`.

Everything here is pure, side-effect-free and store-free, so it is safe on the speculative
path. Unknown ids degrade to None/[] rather than raising: a malformed graph must never break
a live call (the caller falls back to the flat `Product.followups`).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterator, Optional

# A stage walk must terminate even if a hand-edited graph contains a cycle.
_MAX_WALK = 12


class QueryGraph:
    """Read-only view over one product's query-graph JSON."""

    def __init__(self, data: dict[str, Any]) -> None:
        self._d = data or {}
        self._nodes: dict[str, dict] = self._d.get("nodes") or {}
        self._stages: dict[str, dict] = self._d.get("stages") or {}
        spec = self._d.get("speculation") or {}
        self.pool_cap: int = int(spec.get("pool_cap", 3) or 3)
        self.max_outcomes: int = int(spec.get("max_outcomes", 3) or 3)
        self.prewarm_entry: bool = bool(spec.get("prewarm_entry", False))

    # ---- construction ----

    @classmethod
    def load(cls, path: str | Path) -> Optional["QueryGraph"]:
        """Load from a JSON file; None if it is missing or unreadable (never raises - a bad
        config file degrades to the flat checklist rather than breaking calls)."""
        try:
            return cls(json.loads(Path(path).read_text(encoding="utf-8")))
        except Exception:
            return None

    def __bool__(self) -> bool:
        return bool(self._nodes)

    # ---- basic lookups ----

    @property
    def id(self) -> str:
        return str(self._d.get("id") or "")

    @property
    def stages(self) -> dict[str, dict]:
        return self._stages

    def node(self, nid: str) -> Optional[dict]:
        return self._nodes.get(nid)

    def has_stage(self, stage: str) -> bool:
        return stage in self._stages

    def entry(self, stage: str) -> Optional[str]:
        """The node an HCP at `stage` re-enters at. Falls back to the graph's 'unknown'
        first-contact entry so an unrecognised/absent stage still starts somewhere sane."""
        st = self._stages.get(stage) or self._stages.get("unknown") or {}
        nid = st.get("entry")
        return nid if nid in self._nodes else None

    def kind(self, nid: str) -> str:
        n = self._nodes.get(nid) or {}
        return str(n.get("kind") or "")

    def is_gate(self, nid: str) -> bool:
        return self.kind(nid) == "gate"

    def is_terminal(self, nid: str) -> bool:
        return self.kind(nid) == "terminal"

    def topic(self, nid: str) -> str:
        return str((self._nodes.get(nid) or {}).get("topic") or "")

    def stage_of(self, nid: str) -> str:
        return str((self._nodes.get(nid) or {}).get("stage") or "")

    def categories(self, nid: str) -> list[dict]:
        """The closed barrier/issue category set this node's capture is labelled with."""
        key = (self._nodes.get(nid) or {}).get("categories")
        if not key:
            return []
        return list((self._d.get("categories") or {}).get(key) or [])

    # ---- traversal ----

    def outcomes(self, nid: str) -> list[tuple[str, str, str]]:
        """A gate's answers as (answer, next_node_id, set_stage). Ordered with the node's
        `likely` prior FIRST, so a caller that can only afford to pre-phrase some of them
        pre-phrases the most probable. Empty for a non-gate."""
        n = self._nodes.get(nid) or {}
        on = n.get("on") or {}
        if not on:
            return []
        likely = n.get("likely")
        keys = sorted(on, key=lambda k: (k != likely, k))
        out: list[tuple[str, str, str]] = []
        for k in keys[: self.max_outcomes]:
            e = on.get(k) or {}
            to = e.get("to")
            if to in self._nodes:
                out.append((k, to, str(e.get("set_stage") or "")))
        return out

    def say(self, nid: str, answer: str) -> str:
        """The spoken form of a gate answer ("the script's in"), for saying a volunteered answer
        back before the next question. "" when the tree does not define one."""
        return str(((self._nodes.get(nid) or {}).get("say") or {}).get(answer) or "")

    def answered_gloss(self, nid: str) -> str:
        """For an OPEN question: what ALSO counts as having answered it, in the tree's words
        (`answered`), added to the generic rule ("only when the reply says WHAT it is; a
        yes/no in other words is not it"). Empty when the graph does not say. For a topic
        whose natural answer is "none" (round 18: "no new patient opportunities" did not
        close "any upcoming patients?")."""
        return str((self._nodes.get(nid) or {}).get("answered") or "")

    def answer_meanings(self, nid: str) -> dict[str, str]:
        """{answer: what it means} for a gate - the comprehension aid handed to the classifier
        alongside the closed set. Empty when the graph does not define them."""
        return dict((self._nodes.get(nid) or {}).get("answers") or {})

    def advance(self, nid: str, answer: str) -> Optional[tuple[str, str]]:
        """Follow a gate answer -> (next_node_id, set_stage). None when `nid` is not a gate
        or `answer` is not one of its outcomes (the caller then just keeps walking)."""
        if not answer:
            return None
        a = answer.strip().lower()
        for key, to, set_stage in self.outcomes(nid):
            if key.lower() == a:
                return to, set_stage
        return None

    def _step(self, nid: str) -> Optional[str]:
        """The single deterministic successor used when WALKING a branch to enumerate its
        open topics: `next` for a capture/topic, the `likely` outcome for a gate."""
        n = self._nodes.get(nid) or {}
        if "next" in n:
            nxt = n.get("next")
            return nxt if nxt in self._nodes else None
        outs = self.outcomes(nid)
        return outs[0][1] if outs else None

    def step(self, nid: str) -> Optional[str]:
        """The next node along the LIKELY path - used to move past a question we could not
        get an answer to, without inventing one."""
        return self._step(nid)

    def walk(self, start: str, *, same_stage_only: bool = True) -> Iterator[str]:
        """Yield node ids from `start` along the deterministic path. Stops at a terminal, at
        a cycle, or (by default) when the branch leaves `start`'s stage - the point of the
        pool is 'what is still open HERE', not the whole remaining funnel."""
        stage = self.stage_of(start)
        seen: set[str] = set()
        nid: Optional[str] = start
        for _ in range(_MAX_WALK):
            if not nid or nid in seen or nid not in self._nodes:
                return
            if self.is_terminal(nid):
                return
            if same_stage_only and self.stage_of(nid) != stage:
                return
            seen.add(nid)
            yield nid
            nid = self._step(nid)

    def successors(self, nid: str) -> list[str]:
        """Every node one answer away: all of a gate's outcomes, or an open question's `next`."""
        if self.is_gate(nid):
            return [to for _a, to, _st in self.outcomes(nid)]
        nxt = (self._nodes.get(nid) or {}).get("next")
        return [nxt] if nxt in self._nodes else []

    def ahead(self, start: str, depth: int = 3) -> list[str]:
        """Askable nodes up to `depth` answers beyond `start`, on EVERY branch (breadth-first,
        nearest first, `start` excluded).

        These are the questions a rep may answer before being asked ("there's a patient and
        he's going ahead" answers two). All branches, not just the likely one: which branch
        applies depends on answers not given yet, and the walk only ever applies an answer
        once it actually reaches that node - so an answer banked for a branch never taken is
        simply unused."""
        seen = {start}
        frontier = [start]
        out: list[str] = []
        for _ in range(max(0, depth)):
            nxt_frontier: list[str] = []
            for nid in frontier:
                for s in self.successors(nid):
                    if s in seen or self.is_terminal(s):
                        continue
                    seen.add(s)
                    out.append(s)
                    nxt_frontier.append(s)
            frontier = nxt_frontier
        return out

    def reachable(self, start: str) -> set[str]:
        """Every non-terminal node reachable from `start`, inclusive."""
        seen: set[str] = set()
        stack = [start]
        while stack:
            nid = stack.pop()
            if nid in seen or nid not in self._nodes or self.is_terminal(nid):
                continue
            seen.add(nid)
            stack.extend(self.successors(nid))
        return seen

    def excluded_by(self, gate: str, answer: str) -> set[str]:
        """Nodes reachable ONLY through the answers NOT given to `gate` (branches that rejoin
        the given answer's branch are not excluded)."""
        on = (self._nodes.get(gate) or {}).get("on") or {}
        if not self.is_gate(gate) or answer not in on:
            return set()
        via_given = self.reachable((on[answer] or {}).get("to", ""))
        out: set[str] = set()
        for a, edge in on.items():
            if a != answer:
                out |= self.reachable((edge or {}).get("to", "")) - via_given
        return out

    def depends_on(self, gate: str) -> set[str]:
        """Nodes that exist only behind SOME answer of `gate` - asking them presupposes how it
        was answered. Nodes every answer leads to (branches rejoin) are not included."""
        out: set[str] = set()
        for a in ((self._nodes.get(gate) or {}).get("on") or {}):
            out |= self.excluded_by(gate, a)
        return out

    def ask_always(self, nid: str) -> bool:
        """Must this question always be ASKED - never answered from something the rep said
        earlier or in passing? A domain decision per node (`"ask_always": true`)."""
        return bool((self._nodes.get(nid) or {}).get("ask_always"))

    def volunteerable(self, nid: str, answer: str) -> bool:
        """May this answer be taken from something the rep said in passing? All answers may,
        unless the node lists `volunteerable` (then only those) or is `ask_always`. On the
        prescribing decision only "yes" is: every inferred answer seen live was a "no" read
        into hesitation ("interested but...")."""
        n = self._nodes.get(nid) or {}
        if n.get("ask_always"):
            return False
        allowed = n.get("volunteerable")
        return True if allowed is None else (answer in allowed)

    def signals(self) -> dict[str, str]:
        """{signal: what it means} - the closed set of state changes a rep may volunteer."""
        return dict(self._d.get("signals") or {})

    def signal_gloss(self, signal: str) -> str:
        """Extra wording for the classifier only (`signal_hints`), kept out of the spoken form."""
        return str((self._d.get("signal_hints") or {}).get(signal) or "")

    def transitions(self, nid: str) -> list[tuple[str, str]]:
        """[(signal, target node)] the walk may jump along from `nid` when the rep states that
        signal mid-branch ("he's already got patients on it" at first contact)."""
        out: list[tuple[str, str]] = []
        for t in ((self._nodes.get(nid) or {}).get("transitions") or []):
            when, to = (t or {}).get("when"), (t or {}).get("to")
            if when in self.signals() and to in self._nodes:
                out.append((str(when), str(to)))
        return out

    def signal_target(self, nid: str, signal: str) -> Optional[str]:
        for when, to in self.transitions(nid):
            if when == signal:
                return to
        return None

    def ahead_with_topics(self, start: str, depth: int = 3) -> list[str]:
        """`ahead`, plus the REST of any discovery-topic chain it reaches. Topics have no
        branch to corrupt and reps cover several in one breath ("no new patient
        opportunities" also answers "any upcoming patients?", four steps down the chain)."""
        out = self.ahead(start, depth)
        seen = set(out) | {start}
        for nid in list(out):
            if self.kind(nid) != "topic":
                continue
            nxt = self._step(nid)
            while nxt and nxt not in seen and self.kind(nxt) == "topic":
                out.append(nxt)
                seen.add(nxt)
                nxt = self._step(nxt)
        return out

    def on_cycle(self, nid: str) -> bool:
        """Can `nid` be reached again after answering it? (A tree with a loop may legitimately
        re-ask such a node; an acyclic one never should.)"""
        stack, seen = list(self.successors(nid)), set()
        while stack:
            x = stack.pop()
            if x == nid:
                return True
            if x in seen:
                continue
            seen.add(x)
            stack.extend(self.successors(x))
        return False

    def branch(self, start: str, cap: Optional[int] = None,
               cross_stage: bool = True) -> list[tuple[str, str]]:
        """The open pool for the phraser: [(node_id, topic)] from `start` along the likely
        path, capped (pool_cap) so the on-path prompt stays small.

        It deliberately runs ACROSS stage boundaries. Most gates are their own stage, so a
        stage-local pool is a single node - pop it and the checklist is empty, `tree_open`
        goes false, and one missed answer hands the rest of the call to the generic detours
        (the stalled walks in the stress run). A few upcoming questions keep the debrief
        moving; the STAGE still only ever advances on a real answer via `advance()`."""
        lim = self.pool_cap if cap is None else cap
        out: list[tuple[str, str]] = []
        for nid in self.walk(start, same_stage_only=not cross_stage):
            t = self.topic(nid)
            if t:
                out.append((nid, t))
            if len(out) >= lim:
                break
        return out

    def branch_topics(self, start: str, cap: Optional[int] = None,
                      cross_stage: bool = True) -> list[str]:
        return [t for _nid, t in self.branch(start, cap, cross_stage)]

    def node_for_topic(self, topic: str) -> Optional[str]:
        """Reverse lookup so the core can tell WHICH node a phrased topic came from."""
        if not topic:
            return None
        t = topic.strip().lower()
        for nid, n in self._nodes.items():
            if str(n.get("topic") or "").strip().lower() == t:
                return nid
        return None
