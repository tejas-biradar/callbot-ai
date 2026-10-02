"""Talk to the debrief core, or let a domain script's rep lines talk to it.

    python -m callbot.postcall.tools.debrief_cli --rep "Lauren Reyes"          # interactive
    python -m callbot.postcall.tools.debrief_cli --replay 7                    # script #7's rep lines, live engine
    python -m callbot.postcall.tools.debrief_cli --replay 7 --record           # ... and print the visit record

Unlike postcall/tools/replay_eval (teacher forcing, intents only) this runs the engine for real: it asks
ITS OWN next question in the domain team's wording and the rep line answers that.
"""

from __future__ import annotations

import argparse
import json
import sys

from callbot.core.comprehend import Comprehender
from callbot.postcall.corpus import load_corpus
from callbot.postcall.engine import DebriefEngine
from callbot.postcall.inventory import Inventory
from callbot.postcall.policy import Env
from callbot.core.tree import DebriefTree


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rep", default="Carlos Rivera")
    ap.add_argument("--replay", default="", help="feed the rep lines of this domain script id")
    ap.add_argument("--no-roster-match", action="store_true")
    ap.add_argument("--record", action="store_true")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--richness", type=int, default=0, help="1 essentials .. 3 full debrief (0 = the tree's default)")
    args = ap.parse_args()

    from callbot.config import Settings
    from callbot.llm.factory import build_llm_from_settings
    tree, inv = DebriefTree.load(), Inventory.load()
    comp = Comprehender(build_llm_from_settings(Settings(), "classifier"), tree)
    lines: list[str] = []
    rep = args.rep
    if args.replay:
        script = next(s for s in load_corpus() if s.id == args.replay)
        rep, lines = script.rep, [t.user for t in script.turns]
    eng = DebriefEngine(tree, inv, comp, rep_name=rep, env=Env(roster_match=not args.no_roster_match),
                        richness=args.richness or None, seed=args.seed)

    bot = eng.open()
    while bot is not None:
        print(f"AI : {bot}")
        if eng._last[0] == "id_lookup" and not args.replay:
            reply = "Okay."                      # live, the lookup line needs no answer
        elif args.replay:
            if not lines:
                break
            reply = lines.pop(0)
        else:
            try:
                reply = input("REP: ").strip()
            except EOFError:
                break
        if args.replay or eng._last[0] == "id_lookup":
            print(f"REP: {reply}")
        bot = eng.turn(reply)
    if args.record:
        r = eng.record
        print("\n--- visit record ---")
        print(json.dumps({"identity": r.identity.model_dump(), "cases": [c.model_dump() for c in r.cases],
                          "flags": r.flags, "identified": r.identified, "started": r.started,
                          "events": r.events_seen, "outcomes": r.outcomes,
                          "said": {f"{k} - {tree.node(k).topic}": v for k, v in r.said.items()}},
                         indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
