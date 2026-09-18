"""The next best question: a pure function of (visit record, playbook, environment).

No model is called here and nothing is remembered between turns. Order of precedence:
the ready-check, an interrupt for something the rep JUST said, confirming who was visited,
the broad opener, then the first agenda item - across every funnel situation the rep has
described - that has not been asked and is not already covered, then the close.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from callbot.debrief.record import VisitRecord

DEFAULT_PATH = "fixtures/jnj/debrief/inlexzo_os_playbook.json"

# A reply to one of these is really a reply to the question that was pending before it.
RE_ASKS_PENDING = ("presence_repeat", "truncated_clarify", "no_identifiers")
_FRAME = ("greet_ready", "pause", "close", "id_lookup") + RE_ASKS_PENDING


@dataclass
class Env:
    """What the world says, as opposed to what the rep says: the roster lookup."""
    roster_match: Optional[bool] = None


@dataclass
class Playbook:
    interrupts: list[dict]
    needs: dict[str, list[str]]
    situations: list[dict]
    skip_when_volunteered: list[str] = field(default_factory=list)
    default_agenda: list[dict] = field(default_factory=lambda: [
        {"intent": "profile_criteria"}, {"intent": "profile_post_bcg"}])

    @classmethod
    def load(cls, path: str | Path = DEFAULT_PATH) -> "Playbook":
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(interrupts=d["interrupts"], needs=d["needs"], situations=d["situations"],
                   skip_when_volunteered=list(d.get("skip_when_volunteered") or []))


def pending_question(record: VisitRecord) -> str:
    """The last real question asked - what a presence check or a cut-off reply left hanging."""
    return next((i for i in reversed(record.asked) if i not in RE_ASKS_PENDING and i != "id_lookup"), "")


def _holds(record: VisitRecord, names: list[str]) -> bool:
    return any(n in record.situations or n in record.facts for n in names)


def _identity(record: VisitRecord, env: Env) -> Optional[str]:
    asked, ident = record.asked, record.identity
    if "id_who" not in asked:
        return "id_who"
    if ident.confirmed:
        return None
    if not ident.has_first_and_last_name and "id_name" not in asked:
        return "id_name"
    if "id_lookup" not in asked:
        return "id_lookup"
    if env.roster_match is False:
        for step in ("id_spell_last", "id_city_state", "id_confirm_as_provided"):
            if step not in asked:
                return step
        return None
    return "id_confirm_match" if "id_confirm_match" not in asked else None


def next_intent(record: VisitRecord, playbook: Playbook, env: Optional[Env] = None) -> Optional[str]:
    env = env or Env()
    asked = record.asked
    if not asked:
        return "greet_ready"
    if "pause" in asked or record.closed:
        return None

    # 1. something the rep JUST said
    for rule in playbook.interrupts:
        if rule["event"] not in record.events_open:
            continue
        if not rule.get("repeatable") and rule["intent"] in asked:
            continue
        needs = playbook.needs.get(rule["intent"])
        if rule.get("skip_if_covered") and needs and all(t in record.covered for t in needs):
            continue                  # "...and I will report it after this note" - already said
        return rule["intent"]
    if record.ready is False:
        return "pause"

    # 2. who was visited
    step = _identity(record, env)
    if step:
        return step

    # 3. the broad opener
    if "opener_broad" not in asked:
        return "opener_broad"

    # 4. the agendas of every situation the rep has described, in playbook order
    agendas = [s["agenda"] for s in playbook.situations if s["id"] in record.situations]
    for agenda in agendas or [playbook.default_agenda]:
        for item in agenda:
            intent = item["intent"]
            if item.get("when") and not _holds(record, item["when"]):
                continue
            if item.get("unless") and _holds(record, item["unless"]):
                continue
            if item.get("again"):
                if asked.count(intent) >= 2:
                    continue
            elif intent in asked or intent in record.passed:
                continue
            needs = playbook.needs.get(intent)
            if (needs and intent in playbook.skip_when_volunteered
                    and all(t in record.covered for t in needs)):
                continue                                   # the rep already told us
            if intent == "challenge_sweep" and "challenge_sweep_besides" in asked:
                continue
            if intent == "challenge_sweep" and "access_blocker" in asked and "support" in record.covered:
                return "challenge_sweep_besides"           # name what is covered, ask the rest
            return intent

    # 5. close
    return "close" if "close" not in asked else None
