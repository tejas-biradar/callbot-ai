"""AUTHORING CHECK for the debrief tree: does any wording take something for granted that the tree does not declare?

The scripts and the tree confine the bot to the domain; they are never followed blindly. Every scripted wording was
written for ONE scenario and may carry that scenario's assumptions ("the staff training you mentioned", "once it is
scheduled", "that insertion"). The tree therefore declares, per wording, what it `builds_on`:

    "builds_on": {"<wording>": {"assumes": "...", "needs": ["said:staff_training_wanted"]}}       checked against the record
    "builds_on": {"<wording>": {"assumes": "...", "needs": [], "guaranteed_by": "the branch ..."}}  true by the walk's position
    "builds_on": {"<wording>": {"assumes": "...", "needs": [], "open": "..."}}                      known, not resolved yet

Run this after ADDING nodes or wordings (extending the tree should make the talk richer, never blinder). The large
model reads each wording on its own and lists what it takes for granted; anything it finds on a wording with no
`builds_on` entry is reported. It is an aid for a person, not a gate: it over-reports mild cases, and the person
decides between a checked condition, a position guarantee, or "stands on its own" (an entry with empty `assumes`).

    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.postcall.tools.wording_audit
    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.postcall.tools.wording_audit --summary      # no model: what the tree declares today
"""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor

from pydantic import BaseModel, Field

from callbot.core.tree import DEFAULT_PATH

SYSTEM = ("A note-taking assistant debriefs a pharmaceutical sales rep after a visit to a urologist (product: INLEXZO, a bladder "
          "cancer treatment given by insertion procedure). Below is ONE question the assistant may ask. List every thing the "
          "question TAKES FOR GRANTED that the rep must ALREADY HAVE SAID earlier in this same call for the question to make "
          "sense - e.g. 'the staff training you mentioned' takes for granted that the rep mentioned staff training; 'that "
          "additional patient' takes for granted the rep spoke of an additional patient; 'once it is scheduled' takes for granted "
          "that nothing is scheduled yet. Do NOT list the setting itself (a visit happened, there is a doctor and an account, the "
          "product is INLEXZO, patients may exist). Items offered as EXAMPLES inside the question ('like access, shipment or "
          "training') are not taken for granted. Return JSON; `presupposes` is [] when the question stands on its own.")


class Audit(BaseModel):
    presupposes: list[str] = Field(default_factory=list, description="short phrases; [] when the question stands on its own")


def wordings(tree: dict):
    """(node id, where, wording, its builds_on entry or None) for every wording on the tree."""
    def walk(nodes, where):
        for n in nodes:
            for w in n.get("ask", []):
                yield n["id"], where, w, (n.get("builds_on") or {}).get(w)
            alt = n.get("besides")
            if alt:
                for w in alt.get("ask", []):
                    entry = (alt.get("builds_on") or {}).get(w) or {}
                    yield alt["id"], where, w, {**entry, "needs": list(alt.get("needs") or []) + list(entry.get("needs") or [])}
            yield from walk(n.get("children") or [], where)
    yield from walk(tree["frame"], "frame")
    for b in tree["branches"]:
        yield from walk(b["nodes"], "branch " + b["id"])


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tree", default=DEFAULT_PATH)
    ap.add_argument("--summary", action="store_true", help="no model call: what the tree declares today")
    args = ap.parse_args()
    tree = json.load(open(args.tree, encoding="utf-8"))
    rows = list(wordings(tree))
    checked = [r for r in rows if r[3] and r[3].get("needs")]
    guaranteed = [r for r in rows if r[3] and not r[3].get("needs") and "open" not in r[3]]
    still_open = [r for r in rows if r[3] and "open" in r[3] and not r[3].get("needs")]
    print(f"{len(rows)} wordings on the tree: {len(rows) - len(checked) - len(guaranteed) - len(still_open)} stand on their own, "
          f"{len(checked)} build on a CHECKED condition, {len(guaranteed)} are guaranteed by the walk's position, {len(still_open)} are open")
    for nid, where, w, e in still_open:
        print(f"   OPEN [{nid}] {w[:90]}\n        {e['open']}")
    if args.summary:
        return 0

    from callbot.config import Settings
    from callbot.llm.factory import build_llm_from_settings
    large = build_llm_from_settings(Settings(), "large")
    undeclared = sorted({(nid, w) for nid, _, w, e in rows if e is None})

    def one(key):
        try:
            return large.complete(system=SYSTEM, response_model=Audit, messages=[{"role": "user", "content": f'Question: "{key[1]}"'}]).presupposes
        except Exception as exc:
            return [f"!! CALL FAILED {type(exc).__name__}: {str(exc)[:80]}"]

    with ThreadPoolExecutor(12) as pool:
        found = list(pool.map(one, undeclared))
    loaded = [(k, f) for k, f in zip(undeclared, found) if f]
    print(f"\n{len(undeclared)} wordings declare nothing; the audit finds something taken for granted in {len(loaded)} of them:")
    for (nid, w), f in loaded:
        print(f"   [{nid}] {w[:100]}\n        takes for granted: {'; '.join(f)[:180]}")
    if any(f and f[0].startswith("!!") for f in found):
        print("\n*** INVALID RUN: some audit calls FAILED. ***")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
