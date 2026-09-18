"""The debrief engine: fold a reply into the record, walk the tree, say it in approved words.

`DebriefEngine` runs a live call. `ReplaySystem` drives the same record + walk over the domain
team's scripted calls for the gate (apps/replay_eval): the script's own question is what was
asked (teacher forcing), and the roster result is taken from the script because it is a fact
about the world, not something to predict.
"""

from __future__ import annotations

import random
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from callbot.debrief.comprehend import Comprehender
from callbot.debrief.corpus import Script
from callbot.debrief.inventory import Inventory, strip_ack
from callbot.debrief.policy import RE_ASKS_PENDING, Env, next_node, pending_question
from callbot.debrief.record import TurnReading, VisitRecord
from callbot.debrief.tree import DebriefTree

# Replies to these carry nothing to read ("Okay." while the roster is checked).
_NO_CONTENT = ("id_lookup", "pause")


def fold(record: VisitRecord, tree: DebriefTree, comprehender: Comprehender,
         asked: str, question: str, reply: str) -> TurnReading:
    """One exchange into the record: the node that was asked, then what the rep said."""
    record.asked.append(asked)
    record.events_open.clear()            # an event is followed up on the reply just heard, or not at all
    if asked == "no_identifiers" and "identifier_case" not in record.flags:
        record.flags.append("identifier_case")
    if asked in _NO_CONTENT or not (reply or "").strip():
        return TurnReading()
    node_id = pending_question(record) if asked in RE_ASKS_PENDING else asked
    reading = comprehender.read(node_id, question, reply, record)

    has_content = bool(reading.outcome
                       or (reading.placement and (reading.placement.cases or reading.placement.flags))
                       or (reading.identity and (reading.identity.hcp_name or reading.identity.account)))
    events = []
    for e in reading.events:
        ev = tree.events[e]
        if ev.node == asked:                                   # this reply ANSWERS that event's follow-up
            continue
        if ev.not_during == "identity" and node_id in tree.identity_nodes():
            continue                                           # the doctor's name is not a patient identifier
        if ev.control and e != "patient_identifier" and has_content:
            continue                                           # "Yes, I can capture it now" is not a presence check
        if ev.unless_stated and e in reading.already_stated:
            continue                                           # "...and I will report it after this note"
        if e in record.events_seen and not ev.repeatable:
            continue
        events.append(e)
    record.events_open = events
    record.events_seen += [e for e in events if e not in record.events_seen]
    if any(tree.events[e].control for e in events):
        return reading                                         # the pending question was not answered

    record.said.setdefault(node_id, []).append(reply)
    if reading.outcome:
        record.outcomes[node_id] = reading.outcome
    if reading.placement is not None:
        record.place(reading.placement, tree.flags)
    if reading.identity is not None:
        ident, got = record.identity, reading.identity
        ident.hcp_name = got.hcp_name or ident.hcp_name
        ident.has_first_and_last_name = ident.has_first_and_last_name or got.has_first_and_last_name
        ident.account = got.account or ident.account
        ident.location = got.location or ident.location
    if node_id == "greet_ready" and reading.outcome:
        record.ready = reading.outcome == "yes"
    if node_id in ("id_confirm_match", "id_confirm_as_provided") and reading.outcome == "yes":
        record.identity.confirmed = True
    if node_id == "close" and reading.outcome == "yes":
        record.closed = True
    return reading


class DebriefEngine:
    def __init__(self, tree: DebriefTree, inventory: Inventory, comprehender: Comprehender, rep_name: str,
                 env: Optional[Env] = None, richness: Optional[int] = None, seed: Optional[int] = None) -> None:
        self.tree, self.inv, self.comprehender = tree, inventory, comprehender
        self.env, self.richness = env or Env(), richness
        self.record = VisitRecord(rep_name=rep_name)
        self._rng = random.Random(seed)
        self._last: tuple[str, str] = ("", "")
        self._pending_line = ""
        self.pronouns: tuple[str, str] = ("", "")      # ("she", "her") from the roster, when it has them

    def _say(self, node_id: str) -> str:
        r, ident = self.record, self.record.identity
        words = ident.hcp_name.replace("Dr.", " ").replace("Doctor", " ").split()
        surname = words[-1] if words else ""
        full = ident.hcp_name if ident.hcp_name.lower().startswith(("dr", "doctor")) else (f"Dr. {ident.hcp_name}" if ident.hcp_name else "")
        account = f"{ident.account} in {ident.location}" if ident.account and ident.location else (ident.account or ident.location)
        slots = {"rep": r.rep_name.split()[0] if r.rep_name else "", "dr": f"Doctor {surname}" if surname else "",
                 # a wording that needs the HCP's pronoun is only used when the pronoun is KNOWN
                 "dr_full": full, "account": account, "he": self.pronouns[0], "his": self.pronouns[1],
                 "pending_question": self._pending_line if node_id == "presence_repeat" else ""}
        ack = None if node_id in ("greet_ready", "presence_repeat", "pause") else self._rng.choice(self.inv.acks + [None, None])
        return self.inv.render(node_id, slots, ack=ack, rng=self._rng)

    def _next(self) -> Optional[str]:
        node_id = next_node(self.record, self.tree, self.env, self.richness)
        if node_id is None:
            return None
        line = self._say(node_id)
        if node_id not in RE_ASKS_PENDING and node_id != "id_lookup":
            self._pending_line = strip_ack(line)      # repeated as the bare question
        self._last = (node_id, line)
        return line

    def open(self) -> Optional[str]:
        return self._next()

    def turn(self, reply: str) -> Optional[str]:
        asked, question = self._last
        fold(self.record, self.tree, self.comprehender, asked, question, reply)
        return self._next()


class ReplaySystem:
    """The gate's view of the core: the next node at every scripted turn."""

    def __init__(self, inventory: Inventory, tree: Optional[DebriefTree] = None, workers: int = 16,
                 richness: Optional[int] = None) -> None:
        from callbot.config import Settings
        from callbot.llm.factory import build_llm_from_settings
        self.inv, self.tree = inventory, tree or DebriefTree.load()
        self.comprehender = Comprehender(build_llm_from_settings(Settings(), "classifier"), self.tree)
        self.workers, self.richness = workers, richness
        self.preds: dict[str, list[str]] = {}
        self.records: dict[str, VisitRecord] = {}

    def _run(self, script: Script, seq: list[str]) -> None:
        record = VisitRecord(rep_name=script.rep)
        env = Env(roster_match="id_spell_last" not in seq)
        walkable = self.tree.branch_node_ids()
        preds = []
        for i, t in enumerate(script.turns):
            pred = next_node(record, self.tree, env, self.richness) or "<end>"
            preds.append(pred)
            if pred != seq[i] and pred in walkable and pred not in seq[i:]:
                # The script never asks this. Live, it would have been asked and answered and the
                # call would go on; teacher forcing must not let it block every later turn.
                # (Bookkeeping for the gate only - the miss itself is still counted.)
                record.passed.append(pred)
            fold(record, self.tree, self.comprehender, seq[i], t.ai, t.user)
        self.preds[script.id], self.records[script.id] = preds, record

    def prepare(self, scripts: list[Script], labels: dict[str, list[str]]) -> None:
        with ThreadPoolExecutor(self.workers) as ex:
            list(ex.map(lambda s: self._run(s, labels[s.id]), scripts))
        print(f"comprehension: {self.comprehender.calls} model calls, {self.comprehender.hits} cache hits")

    def next_intent(self, script: Script, upto: int, history) -> str:
        return self.preds[script.id][upto]
