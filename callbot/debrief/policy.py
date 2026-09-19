"""The next best question = a walk of the debrief tree over what the record already knows.

Pure function, no model, nothing remembered between turns. Precedence: the ready-check; the rep
wants to stop; an event the rep JUST raised; a question that was asked but not answered (once
more, then the walk moves on); confirming who was visited; the broad opener; then the branches
whose `applies` holds, in the tree's own order - each node once, skipping what the rep already
volunteered, then the children its answer opens (depth), then its next sibling (breadth); then
the close. `richness` prunes by node level.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from callbot.debrief.conditions import all_hold
from callbot.debrief.record import VisitRecord
from callbot.debrief.tree import DebriefTree, Node

# A reply to one of these is really a reply to the question that was pending before it.
RE_ASKS_PENDING = ("presence_repeat", "truncated_clarify", "no_identifiers")


@dataclass
class Env:
    """What the world says, as opposed to what the rep says: the roster lookup."""
    roster_match: Optional[bool] = None
    # live: callable(identity) -> {name, account, location, hcp_id} or None
    lookup: Optional[object] = None
    # live: callable(name) -> bool, for OTHER physicians the rep names; replay: what the script says happened
    lookup_name: Optional[object] = None
    others_matched: Optional[bool] = None


def pending_question(record: VisitRecord) -> str:
    """The last real question asked - what a presence check or a cut-off reply left hanging."""
    return next((i for i in reversed(record.asked) if i not in RE_ASKS_PENDING and i not in ("id_lookup", "pause")), "")


def applies(rule: dict, present: set[str]) -> bool:
    return (all(t in present for t in rule.get("has", []))
            and (not rule.get("any") or any(t in present for t in rule["any"]))
            and not any(t in present for t in rule.get("lacks", [])))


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
    if ident.match_rejected:
        # THE REP'S WORD WINS: what they gave is captured 'as provided' - the domain's own path for a doctor the
        # roster does not have. Never the same confirmation twice, never the roster's account against their word.
        steps = [] if ident.gave_detail else ["id_what_differs"]
        steps += (["id_spell_last"] if ident.doctor_changed and not ident.has_first_and_last_name else [])
        steps += ([] if ident.location else ["id_city_state"]) + ["id_confirm_as_provided"]
        return next((s for s in steps if s not in asked), None)
    if env.roster_match is False:
        return next((s for s in ("id_spell_last", "id_city_state", "id_confirm_as_provided") if s not in asked), None)
    # a confirmation that was not given is asked for once more - an unconfirmed identity is not waved through
    return "id_confirm_match" if asked.count("id_confirm_match") < 2 else None


def _walk(nodes: list[Node], record: VisitRecord, present: set[str], richness: int,
          parent_outcome: Optional[str] = None, tree: Optional[DebriefTree] = None) -> Optional[str]:
    asked = record.asked
    for n in nodes:
        if n.level > richness:
            continue
        # `unread`: the parent was answered but none of its outcomes could be read from the reply
        if n.when and "*" not in n.when and (parent_outcome or "unread") not in n.when:
            continue
        if n.needs and not all_hold(n.needs, record, present):
            continue                                 # the question has no basis in what was said (yet)
        if n.when_flags and not all(f in present for f in n.when_flags):
            continue
        if n.unless_flags and any(f in present for f in n.unless_flags):
            continue
        alt = (n.besides or {}).get("id")
        done = (((asked.count(n.id) >= 2) if n.again else (n.id in asked)) or n.id in record.passed
                or alt in asked or (n.id in record.volunteered and not n.ask_always))   # the rep already told us
        if not done:
            if (alt and all(a in asked for a in n.besides.get("after", []))
                    and all_hold(n.besides.get("needs"), record, present)
                    and (tree is None or tree.wordings(alt, present, record))):
                return alt                           # same question, naming what the rep REALLY covered
            if tree is not None and not tree.wordings(n.id, present, record):
                continue                             # no wording of it can be said honestly right now
            return n.id
        if n.children:                               # DEPTH: what this node's answer opens
            nxt = _walk(n.children, record, present, richness, record.outcomes.get(n.id, ""), tree)
            if nxt:
                return nxt
    return None


def next_node(record: VisitRecord, tree: DebriefTree, env: Optional[Env] = None,
              richness: Optional[int] = None) -> Optional[str]:
    env = env or Env()
    richness = tree.richness if richness is None else richness
    asked = record.asked
    if not asked:
        return "greet_ready"
    if record.closed or (record.ready is False and "pause" in asked):
        return None                                  # not ready: the pause line ends the call, as in the scripts

    for ev in tree.events.values():                  # file order is the priority
        if ev.id in record.events_open and (ev.repeatable or ev.node not in asked):
            return ev.node
    if record.ready is False:
        return "pause"
    if record.wants_to_stop:
        return "close" if "close" not in asked else None
    if record.reask:
        return record.reask                          # asked, not answered: once more

    step = _identity(record, env)
    if step:
        return step
    if "opener_broad" not in asked:
        return "opener_broad"

    present = record.present()
    for branch in tree.branches:
        if applies(branch.applies, present):
            nxt = _walk(branch.nodes, record, present, richness, None, tree)
            if nxt:
                return nxt
    if "close" not in asked or (record.reopen and asked.count("close") < 3):
        return "close"                               # offered again after the rep corrected the recap
    return None
