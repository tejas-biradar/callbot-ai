"""The debrief engine: fold a reply into the record, ask the policy, say it in approved words.

`DebriefEngine` runs a live call. `ReplaySystem` drives the same record + policy over the domain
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
from callbot.debrief.inventory import Inventory
from callbot.debrief.policy import RE_ASKS_PENDING, Env, Playbook, next_intent, pending_question
from callbot.debrief.record import ReplyReading, VisitRecord

# Replies to these carry nothing to read ("Okay." while the roster is checked).
_NO_CONTENT = ("id_lookup", "pause")


def fold(record: VisitRecord, playbook: Playbook, comprehender: Comprehender,
         asked: str, question: str, reply: str) -> ReplyReading:
    """One exchange into the record: the question that was asked, then what the rep said."""
    record.asked.append(asked)
    record.events_open.clear()            # an interrupt answers the reply just heard, not an old one
    if asked == "no_identifiers" and "identifier_case" not in record.facts:
        record.facts.append("identifier_case")
    if asked in _NO_CONTENT or not (reply or "").strip():
        return ReplyReading()
    effective = pending_question(record) if asked in RE_ASKS_PENDING else asked
    reading = comprehender.read(effective, question, reply, record)
    record.apply(effective, reply, reading, playbook.needs)
    return reading


class DebriefEngine:
    def __init__(self, inventory: Inventory, playbook: Playbook, comprehender: Comprehender,
                 rep_name: str, env: Optional[Env] = None, seed: Optional[int] = None) -> None:
        self.inv, self.playbook, self.comprehender = inventory, playbook, comprehender
        self.env = env or Env()
        self.record = VisitRecord(rep_name=rep_name)
        self._rng = random.Random(seed)
        self._last: tuple[str, str] = ("", "")

    def _say(self, intent: str) -> str:
        r, ident = self.record, self.record.identity
        surname = ident.hcp_name.replace("Dr.", "").replace("Doctor", "").split()[-1] if ident.hcp_name.strip() else ""
        slots = {"rep": r.rep_name.split()[0] if r.rep_name else "",
                 "dr": f"Doctor {surname}" if surname else "",
                 "dr_full": ident.hcp_name if ident.hcp_name.lower().startswith(("dr", "doctor")) else (f"Dr. {ident.hcp_name}" if ident.hcp_name else ""),
                 "account": ", ".join(x for x in (ident.account, ident.location) if x) and
                            (f"{ident.account} in {ident.location}" if ident.account and ident.location else ident.account or ident.location),
                 "he": "they", "his": "their",
                 "pending_question": self._last[1] if intent == "presence_repeat" else ""}
        ack = None if intent in ("greet_ready", "presence_repeat", "pause") else self._rng.choice(self.inv.acks + [None, None])
        return self.inv.render(intent, slots, ack=ack, rng=self._rng)

    def open(self) -> str:
        intent = next_intent(self.record, self.playbook, self.env)
        line = self._say(intent)
        self._last = (intent, line)
        return line

    def turn(self, reply: str) -> Optional[str]:
        asked, question = self._last
        fold(self.record, self.playbook, self.comprehender, asked, question, reply)
        intent = next_intent(self.record, self.playbook, self.env)
        if intent is None:
            return None
        line = self._say(intent)
        if intent not in RE_ASKS_PENDING:
            self._last = (intent, line)
        else:
            self._last = (intent, self._last[1])
        return line


class ReplaySystem:
    """The gate's view of the core: next-question intent at every scripted turn."""

    def __init__(self, inventory: Inventory, workers: int = 16) -> None:
        from callbot.config import Settings
        from callbot.llm.factory import build_llm_from_settings
        self.inv = inventory
        self.playbook = Playbook.load()
        self.comprehender = Comprehender(build_llm_from_settings(Settings(), "classifier"))
        self.workers = workers
        self.preds: dict[str, list[str]] = {}
        self.records: dict[str, VisitRecord] = {}

    def _run(self, script: Script, seq: list[str]) -> None:
        record = VisitRecord(rep_name=script.rep)
        env = Env(roster_match="id_spell_last" not in seq)
        preds = []
        for i, t in enumerate(script.turns):
            pred = next_intent(record, self.playbook, env) or "<end>"
            preds.append(pred)
            if pred != seq[i] and pred in self.playbook.needs and pred not in seq[i:]:
                # The script never asks this. Live, it would have been asked and answered and
                # the call would go on; teacher forcing must not let it block every later turn.
                # (Bookkeeping for the gate only - the miss itself is still counted.)
                record.passed.append(pred)
            fold(record, self.playbook, self.comprehender, seq[i], t.ai, t.user)
        self.preds[script.id], self.records[script.id] = preds, record

    def prepare(self, scripts: list[Script], labels: dict[str, list[str]]) -> None:
        with ThreadPoolExecutor(self.workers) as ex:
            list(ex.map(lambda s: self._run(s, labels[s.id]), scripts))
        print(f"comprehension: {self.comprehender.calls} model calls, {self.comprehender.hits} cache hits")

    def next_intent(self, script: Script, upto: int, history) -> str:
        return self.preds[script.id][upto]
