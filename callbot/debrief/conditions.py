"""What a question or a wording BUILDS ON - checked against the visit record, never guessed.

The scripts and the tree confine the bot to the domain; they are never followed blindly. A scripted line such as
"Outside of that access step and the staff training you mentioned, ..." was written for ONE scenario and carries
that scenario's assumptions. Replayed in a call where the rep never mentioned staff training, it is a false claim
about the call (domain review, 2026-09-19). So the tree states what each question (`needs`) and each loaded
wording (`builds_on`) takes for granted, as conditions over what the record KNOWS:

    said:<fact>              the rep said it (tree `facts`; read from the reply with the rep's words as proof)
    outcome:<node>=<a>,<b>   that question's answer was read as one of these (its `outcomes` or `tells`)
    answered:<node>          the rep's words are on record for that question (asked or volunteered)
    event:<id>               that event came up in this call
    phase:<X> / flag:<f>     a patient is placed on that funnel phase / that flag is set
    not:<condition>          the opposite
    a|b                      either
    unverifiable             nothing on the record can vouch for it: never said live (the scripts still match it)

A list of conditions holds when ALL of them hold. No model is called here: selection is deterministic.
"""

from __future__ import annotations

from typing import Iterable

KINDS = ("said", "outcome", "answered", "event", "phase", "flag")


def holds(cond: str, record, present: set[str]) -> bool:
    cond = (cond or "").strip()
    if "|" in cond:
        return any(holds(c, record, present) for c in cond.split("|"))
    if cond.startswith("not:"):
        return not holds(cond[4:], record, present)
    if cond == "unverifiable":
        return False
    kind, _, arg = cond.partition(":")
    if kind == "said":
        return arg in record.facts
    if kind == "outcome":
        node, _, values = arg.partition("=")
        return record.outcomes.get(node, "") in [v.strip() for v in values.split(",")]
    if kind == "answered":
        return bool(record.said.get(arg))
    if kind == "event":
        return arg in record.events_seen
    if kind in ("phase", "flag"):
        return arg in present
    return False                                   # an unknown condition never licenses a claim


def all_hold(conds: Iterable[str], record, present: set[str]) -> bool:
    return all(holds(c, record, present) for c in conds or [])


def problems(cond: str, tree) -> list[str]:
    """Why a condition is malformed or names something the tree does not have (for the validator)."""
    out: list[str] = []
    for part in (cond or "").split("|"):
        part = part.strip()
        while part.startswith("not:"):
            part = part[4:]
        if part == "unverifiable":
            continue
        kind, _, arg = part.partition(":")
        if kind not in KINDS or not arg:
            out.append(f"'{cond}': unknown condition")
        elif kind == "said" and arg not in tree.facts:
            out.append(f"'{cond}': no fact '{arg}' in the tree's `facts`")
        elif kind == "event" and arg not in tree.events:
            out.append(f"'{cond}': no event '{arg}'")
        elif kind in ("outcome", "answered"):
            node = tree.node(arg.partition("=")[0])
            if node is None:
                out.append(f"'{cond}': no node '{arg.partition('=')[0]}'")
            elif kind == "outcome":
                known = set(node.outcomes) | set(node.tells)
                out += [f"'{cond}': '{v.strip()}' is not an outcome of {node.id}" for v in arg.partition("=")[2].split(",")
                        if v.strip() not in known]
        elif kind == "phase" and arg not in tree.phases:
            out.append(f"'{cond}': no phase '{arg}'")
        elif kind == "flag" and arg not in tree.flags and arg != "identifier_case":
            out.append(f"'{cond}': no flag '{arg}'")
    return out
