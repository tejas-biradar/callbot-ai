"""Reading one rep reply - the only place a model is used on the turn path.

Not one large prompt: a few SMALL readings, each scoped to one job and each generated from the
debrief tree. Adding or rewording a node cannot disturb how another node's reply is read,
because they never share a prompt - which is what makes "extend the tree" the same thing as
"extend the behaviour".

  events     every reply     did the rep just raise something that needs following up?
  placement  the opener      where on the tree's phases is each patient?
  outcome    a node that has outcomes      which of THIS NODE'S outcomes did the reply state?
  identity   the who-did-you-see questions  name / account / location, as said

The model never chooses the next question.
"""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from typing import Optional, Type

from pydantic import BaseModel

from callbot.debrief.record import (EventsReading, IdentityReading, OutcomeReading, PlacementReading,
                                    TurnReading, VisitRecord)
from callbot.debrief.tree import DebriefTree, Node

_CONTEXT = ("You read ONE reply from a pharmaceutical sales rep who is logging a visit to a urologist "
            "about INLEXZO (a bladder-cancer therapy used after BCG failure). ")
_IDENTITY_INTAKE = ("id_who", "id_name", "id_spell_last", "id_city_state", "other_hcps_names")


def _lines(items: dict[str, str]) -> str:
    return "\n".join(f"  {k}: {v}" for k, v in items.items())


class Comprehender:
    """Scoped readings with the CLASSIFIER-role model, cached on disk by prompt - replaying the
    domain scripts again costs nothing unless the tree text that built the prompt changed."""

    def __init__(self, llm, tree: DebriefTree, cache_path: Optional[str] = ".debrief_cache/readings.jsonl") -> None:
        self._llm, self.tree = llm, tree
        self._lock = threading.Lock()
        self._cache: dict[str, dict] = {}
        self._path = Path(cache_path) if cache_path else None
        if self._path and self._path.exists():
            for line in self._path.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                    self._cache[row["k"]] = row["v"]
                except Exception:
                    continue
        self.calls = self.hits = 0

        stated = {e.id: e.unless_stated for e in tree.events.values() if e.unless_stated}
        self._events_system = (
            _CONTEXT + "Report ONLY whether the reply does one of these things. Usually it does none.\n"
            + _lines({e.id: e.means for e in tree.events.values()})
            + "\nalready_stated: list one of these ids when, in the same reply,\n" + _lines(stated)
            + "\nUse only the ids above. Return JSON.")
        self._placement_system = (
            _CONTEXT + "The rep is describing this HCP's patients. Place them on the treatment pathway.\n"
            "cases: one entry per patient, or per group of patients in the same state - who (a few of the "
            "rep's words), count when stated, and phase:\n" + _lines(tree.case_phases())
            + "\n  Eligibility decides between U and B: a patient described as BCG-unresponsive, post BCG "
            "failure or after BCG failure IS eligible - B (or later), even when the rep calls them "
            "'possible' or says something is 'under review'. A patient 'identified' for INLEXZO is B. One "
            "being scheduled, ready to go or decided is C. One who has started, is active or on treatment "
            "is M. U is ONE SPECIFIC additional patient 'being evaluated' about whom nothing says they "
            "are BCG-unresponsive yet.\nflags - ids that hold:\n" + _lines(tree.flags)
            + "\n  Vague possible or future patients are the `prospects` flag, never a case.\n"
            "identified / started: patient counts when stated; if the rep corrects a number, the corrected one.\n"
            "Report only what the reply says. Return JSON.")
        self._identity_system = (
            _CONTEXT + "Copy who they met: hcp_name, account, location - exactly as said, \"\" when absent. "
            "has_first_and_last_name is true only when BOTH a first and a last name of a person are given "
            "(\"Dr. Lawrence Kim\", \"Michael Patel\"); an account or a city alone is not a name. Return JSON.")

    # ---- plumbing ----
    def _call(self, system: str, user: str, model: Type[BaseModel]) -> BaseModel:
        key = hashlib.sha1((model.__name__ + "\n" + system + "\n" + user).encode("utf-8")).hexdigest()
        with self._lock:
            hit = self._cache.get(key)
        if hit is not None:
            self.hits += 1
            return model(**hit)
        self.calls += 1
        try:
            out = self._llm.complete(system=system, messages=[{"role": "user", "content": user}], response_model=model)
            reading = out if isinstance(out, model) else model(**(out if isinstance(out, dict) else json.loads(out)))
        except Exception:
            return model()                     # unread: the walk simply goes on / asks again
        with self._lock:
            self._cache[key] = reading.model_dump()
            if self._path:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                with self._path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"k": key, "v": reading.model_dump()}, ensure_ascii=False) + "\n")
        return reading

    @staticmethod
    def _exchange(question: str, reply: str) -> str:
        return f"Assistant asked: {question}\nRep replied: \"{reply}\"\n\nReturn the JSON."

    # ---- the scoped readings ----
    def events(self, question: str, reply: str) -> EventsReading:
        return self._call(self._events_system, self._exchange(question, reply), EventsReading)

    def placement(self, question: str, reply: str) -> PlacementReading:
        return self._call(self._placement_system, self._exchange(question, reply), PlacementReading)

    def identity(self, question: str, reply: str) -> IdentityReading:
        return self._call(self._identity_system, self._exchange(question, reply), IdentityReading)

    def outcome(self, node: Node, question: str, reply: str) -> str:
        system = (_CONTEXT + f"The assistant's question was about: {node.topic}.\n"
                  "Which ONE of these does the reply state?\n" + _lines(node.outcomes)
                  + "\nReturn that id as `outcome`, or \"\" when the reply states none of them clearly. Never guess.")
        got = self._call(system, self._exchange(question, reply), OutcomeReading).outcome
        return got if got in node.outcomes else ""

    def read(self, node_id: str, question: str, reply: str, record: VisitRecord) -> TurnReading:
        node = self.tree.node(node_id)
        out = TurnReading()
        if node_id in self.tree.placement_at:
            out.placement = self.placement(question, reply)
        elif node is not None and node.outcomes:
            out.outcome = self.outcome(node, question, reply)
        elif node_id in _IDENTITY_INTAKE:
            out.identity = self.identity(question, reply)
        ev = self.events(question, reply)
        out.events = [e for e in ev.events if e in self.tree.events]
        out.already_stated = [e for e in ev.already_stated if e in self.tree.events]
        return out
