"""Where the domain team's two artefacts agree and where they do not.

Flow NBQ (query_graphs/inlexzo_os.json) says WHAT must be known at each funnel state; the debrief
tree (debrief/inlexzo_os_tree.json) is how their scripted calls actually ask. Every debrief node
names the Flow NBQ nodes its answer `informs`. This report is what to put in front of the domain
team: only they can say which artefact wins where the two differ.

    python -m callbot.postcall.tools.tree_report
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from callbot.core.tree import DebriefTree

FLOW_NBQ = "fixtures/jnj/query_graphs/inlexzo_os.json"


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    flow = json.loads(Path(FLOW_NBQ).read_text(encoding="utf-8"))
    tree = DebriefTree.load()
    fnodes = {k: v for k, v in flow["nodes"].items() if v.get("kind") != "terminal"}
    informed: dict[str, list[str]] = {k: [] for k in fnodes}
    for n in tree.nodes():
        for f in n.informs:
            if n.id not in informed[f]:
                informed[f].append(n.id)

    print(f"Flow NBQ: {len(fnodes)} nodes   |   debrief tree: {len({n.id for n in tree.nodes()})} nodes in "
          f"{len(tree.branches)} branches, {len(tree.events)} events\n")

    print("1. Flow NBQ nodes NO scripted question reaches (the tree asks for them, the scripts never do):")
    for k, v in fnodes.items():
        if not informed[k]:
            print(f"   - {k:28s} [{flow['stages'][v['stage']]['phase']}] {v.get('source_text') or v.get('topic')}")

    print("\n2. Flow NBQ nodes reached only through a broader open question (never asked as their own yes/no):")
    for k, v in fnodes.items():
        if informed[k] and v.get("kind") == "gate":
            print(f"   - {k:28s} <- {', '.join(informed[k])}")

    print("\n3. Scripted questions with NO Flow NBQ node (the scripts ask them, the tree has no place for them):")
    for b in tree.branches:
        for top in b.nodes:
            for n in top.walk():
                if not n.informs:
                    print(f"   - {n.id:28s} [{b.id}] {n.topic}")
    for ev in tree.events.values():
        print(f"   - {ev.node:28s} [event: {ev.id}]")
    print("   - identity: id_who / id_name / roster check / confirm (Flow NBQ starts after the HCP is known)")

    print("\n4. Structural differences:")
    print("   - Flow NBQ is ONE funnel per HCP; the scripts routinely carry several patients in different "
          "phases in one call (the debrief tree walks every branch whose phase is present).")
    print("   - Flow NBQ asks the HCP profile (criteria, preference, trigger) only on the no-patient branch; "
          "the scripts ask it in every call - except the single-maintenance-patient scripts, which drop the "
          "post-BCG question (27 held-back turns in the development split).")
    print("   - Flow NBQ's prescribing decision is yes/no; the scripts ask proceeding / delaying / not starting / undecided.")
    print("   - In the scripts a question is never dropped because the rep touched on it earlier - they go one "
          "level deeper. Which questions may be skipped when volunteered is an open domain decision.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
