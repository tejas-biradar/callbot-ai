"""WHY did the script gate miss? Prints the turn BEFORE a given (wanted -> got) confusion, with what was read.

`replay_eval` ends with its top confusions ("17  addl_patient_bcg_status -> ae_reported"). This replays the
same scripts from the cached readings and shows, for the first N such misses, the rep's reply that led there
and how it was read - which is where the cause always is:

    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.postcall.tools.replay_why addl_patient_bcg_status ae_reported
    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.postcall.tools.replay_why truncated_clarify challenge_sweep --split heldout -n 5

(That pair of commands found that an edit to the does-it-answer reading had made "I will report it after I
finish this note" stop counting as an answer, and had cancelled the cut-off-reply clarification.)
"""

from __future__ import annotations

import argparse
import sys


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("wanted", help="the node the domain script asks")
    ap.add_argument("got", help="the node the core would have asked")
    ap.add_argument("--split", default="dev", choices=["dev", "heldout", "all"])
    ap.add_argument("-n", type=int, default=3, help="misses to show")
    args = ap.parse_args()

    from callbot.core.comprehend import failure_report
    from callbot.postcall.corpus import load_corpus
    from callbot.postcall.engine import ReplaySystem, fold
    from callbot.postcall.inventory import Inventory
    from callbot.postcall.policy import Env, next_node
    from callbot.core.record import VisitRecord

    inv = Inventory.load()
    rs = ReplaySystem(inv)
    shown = 0
    for s in load_corpus():
        if shown >= args.n:
            break
        if args.split != "all" and s.split != args.split:
            continue
        seq = [(inv.match(t.ai) or ("", 0))[0] for t in s.turns]
        record, env = VisitRecord(rep_name=s.rep), Env(roster_match="id_spell_last" not in seq)
        prev = None
        for i, t in enumerate(s.turns):
            pred = next_node(record, rs.tree, env, None) or "<end>"
            if seq[i] == args.wanted and pred == args.got and prev is not None:
                shown += 1
                pt, r = prev
                print(f"--- script {s.id}, turn {i}\n  AI : {pt.ai}\n  REP: {pt.user}\n"
                      f"  read: events={r.events} acted={r.acted} move={r.move} answers_asked={r.addresses_asked} "
                      f"outcome={r.outcome!r} filed={[(f.node, f.quote[:40]) for f in r.filed]}\n"
                      f"  the script then asks : {t.ai}\n  the core would ask    : {args.got}")
                break
            prev = (t, fold(record, rs.tree, rs.comprehender, seq[i], t.ai, t.user))
    if not shown:
        print(f"no '{args.wanted} -> {args.got}' miss on {args.split}")
    print(failure_report(), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
