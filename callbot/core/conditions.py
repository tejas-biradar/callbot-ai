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
    barrier:<n>[_mine|_doctor]  a documented account barrier is bound to slot n; this rep logged it; it is about the doctor
    barrier:<n>_category=<c>,<c>  the barrier bound to slot n (1, 2 or `any`) is of one of these categories - the
                             `category` field of the accounts file, so a NEW barrier or category needs no code here
    barrier:<n>_open[=<c>,<c>]  ... and it is still open: not read as resolved in this call ('P&T approved it')
    known:<field>            the record holds that field (identified, started, hcp_name, account, location, match_rejected;
                             patients = a patient is placed, a count is known, or the rep spoke of patients)
    single:<phase>           exactly ONE patient is placed on that phase ('that current patient' with five on treatment)
    on_file:<what>           the LAST call left it on file (counts, stage, answered:<node>, open_item, any) - the backend,
                             never this call: it licenses 'what CHANGED since the earlier count?', which presumes a count
    unverifiable             nothing on the record can vouch for it: never said live (the scripts still match it)

A list of conditions holds when ALL of them hold. No model is called here: selection is deterministic.
"""

from __future__ import annotations

import re
from typing import Iterable

KINDS = ("said", "outcome", "answered", "event", "phase", "flag", "known", "single", "on_file", "barrier")
ON_FILE = ("counts", "stage", "open_item", "any")            # plus `answered:<node>`
# What makes a wording MORE SPECIFIC: what the rep said in this call, and what the last call left on file. Position
# (phase / flag) licenses a wording, it never ranks it.
_BARRIER = re.compile(r"([12]|any)(_(mine|doctor|dated|last|detected|early|raised|otherrep)|_category=[a-z_]+(,[a-z_]+)*|_open(=[a-z_]+(,[a-z_]+)*)?)?")
CONVERSATIONAL = ("said", "outcome", "answered", "event", "on_file")
KNOWN = ("identified", "started", "hcp_name", "account", "location", "match_rejected",
         "others_named", "others_all_matched", "others_two",     # other physicians the rep named / the roster lookup found
         "visit_content",                                        # something about the visit beyond who was seen is on record
         "patients")                                             # a patient is placed, a count is known, or the rep spoke of one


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
    if kind == "known" and arg.startswith("others_"):
        others = record.others
        return {"others_named": bool(others), "others_two": len(others) == 2,
                "others_all_matched": bool(others) and all(o.get("matched") is True for o in others)}.get(arg, False)
    if kind == "known" and arg == "patients":
        return bool(record.cases or record.identified is not None or record.started is not None
                    or getattr(record, "patients_said", False))
    if kind == "known" and arg == "visit_content":
        # patients placed, a flag, or an answer to any question past the identity and the opener
        content = [n for n, w in record.said.items() if w and not n.startswith("id_") and n not in ("greet_ready", "opener_broad", "close")]
        return bool(record.cases or record.flags or content)
    if kind == "known":
        value = getattr(record, arg, None) if arg in ("identified", "started") else getattr(record.identity, arg, None)
        return value is not None and value != "" and value is not False
    if kind == "on_file":
        f = getattr(record, "on_file", None)
        if f is None:
            return False
        if arg.startswith("answered:"):
            entry = f.said.get(arg.split(":", 1)[1])
            return bool(entry and entry.words)
        return {"counts": f.identified is not None or f.started is not None,
                "stage": bool(f.stage), "open_item": bool(f.open_items), "any": True}.get(arg, False)
    if kind == "barrier":
        # a documented account barrier bound to a slot of this call: 'barrier:1' (bound), 'barrier:1_mine' (this rep
        # logged it - 'you logged' only then), 'barrier:1_doctor' (it is about the visited doctor, not the account).
        # 'barrier:any_...' holds when it holds for ANY bound slot.
        slot, _, rest = arg.partition("_")
        prop, _, values = rest.partition("=")
        bound = getattr(record, "account_barriers", [])
        if slot == "any":
            return any(holds(f"barrier:{x.get('slot')}" + (f"_{rest}" if rest else ""), record, present) for x in bound)
        b = next((x for x in bound if str(x.get("slot")) == slot), None)
        if b is None:
            return False
        nid = f"account_barrier_{slot}"
        if prop in ("category", "open"):
            # the category comes from the DATA (accounts file), named in the tree - never a per-category flag in code
            cats = {v.strip() for v in values.split(",") if v.strip()}
            in_cats = not cats or b.get("category") in cats
            if prop == "category":
                return bool(cats) and in_cats
            return in_cats and record.outcomes.get(nid, "") != "resolved"
        return {"": True, "mine": bool(b.get("mine")), "doctor": bool(b.get("about_doctor")),
                "dated": bool(b.get("when")), "last": bool(b.get("mine")) and bool(b.get("last")),
                "detected": bool(b.get("detected")), "early": not record.past_opener(),
                "raised": nid in record.asked or nid in record.taken,
                "otherrep": not b.get("mine") and b.get("source") in ("another rep", "rep call note")}.get(prop, False)
    if kind == "single":
        cases = [c for c in record.cases if c.phase == arg]
        return bool(cases) and sum(c.count or 1 for c in cases) == 1
    return False                                   # an unknown condition never licenses a claim


def specificity(conds: Iterable[str]) -> int:
    """How much of what the rep SAID a wording builds on (position conditions license, they do not rank)."""
    def kind(part: str) -> str:
        part = part.strip()
        while part.startswith("not:"):
            part = part[4:]
        return part.partition(":")[0]
    return sum(1 for c in conds or [] if any(kind(part) in CONVERSATIONAL for part in c.split("|")))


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
        elif kind == "barrier" and not _BARRIER.fullmatch(arg):
            out.append(f"'{cond}': a barrier condition is barrier:<1|2|any>[_mine|_doctor|_dated|_last|_detected|_early|"
                       f"_raised|_otherrep|_category=<c>,<c>|_open[=<c>,<c>]]")
        elif kind == "known" and arg not in KNOWN:
            out.append(f"'{cond}': the record has no field '{arg}'")
        elif kind in ("phase", "single") and arg not in tree.phases:
            out.append(f"'{cond}': no phase '{arg}'")
        elif kind == "flag" and arg not in tree.flags and arg != "identifier_case":
            out.append(f"'{cond}': no flag '{arg}'")
    return out
