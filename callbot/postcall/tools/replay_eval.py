"""THE GATE for the debrief core: replay the domain team's own scripted calls.

At every scripted AI turn the system under test is given the conversation so far (the script's
own lines - teacher forcing) and must name the next question INTENT. It is scored against the
intent the domain team scripted. Reported on the held-out split only (4 in 5 scripts); the
policy may be built on the dev split.

    python -m callbot.postcall.tools.replay_eval --check            # every scripted line -> one intent
    python -m callbot.postcall.tools.replay_eval --system bigram    # calibration: "the usual order"
    python -m callbot.postcall.tools.replay_eval --system policy    # the debrief core

Why this and not my own scenarios: 19 green rounds of self-written scripts were followed by 15
defects in 6 domain-reviewed calls. The reviewers type these scripts' rep lines at the bot and
compare its next question with the script's.
"""

from __future__ import annotations

import argparse
import collections
import json
import sys
from typing import Protocol

from callbot.postcall.corpus import DEFAULT_PATH as CORPUS_PATH, Script, load_corpus
from callbot.postcall.inventory import DEFAULT_PATH as INVENTORY_PATH, Inventory


class System(Protocol):
    def next_intent(self, script: Script, upto: int, history: list[tuple[str, str, str]]) -> str:
        """history = [(intent, ai line, rep reply)] for turns [0, upto); name turn `upto`."""


class Bigram:
    """Calibration only: the most frequent next intent given the previous one, learned on the
    dev split. Whatever this scores is what 'the usual order' is worth with NO understanding
    of what the rep said; the debrief core has to beat it where the rep's words matter."""

    def __init__(self, dev: list[list[str]]) -> None:
        self.table: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
        for seq in dev:
            for a, b in zip(["<start>"] + seq, seq):
                self.table[a][b] += 1

    def next_intent(self, script, upto, history) -> str:
        prev = history[-1][0] if history else "<start>"
        c = self.table.get(prev)
        return c.most_common(1)[0][0] if c else "close"


def label(inv: Inventory, scripts: list[Script]) -> tuple[dict[str, list[str]], list[tuple[str, str]]]:
    """{script id: [intent per AI turn]} and the lines no intent matched."""
    out, unmatched = {}, []
    for s in scripts:
        seq = []
        for t in s.turns:
            m = inv.match(t.ai)
            if m is None:
                unmatched.append((s.id, t.ai))
                seq.append("<unmatched>")
            else:
                seq.append(m[0])
        out[s.id] = seq
    return out, unmatched


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--corpus", default=CORPUS_PATH)
    ap.add_argument("--inventory", default=INVENTORY_PATH)
    ap.add_argument("--check", action="store_true", help="coverage of the inventory over the corpus")
    ap.add_argument("--system", default="", choices=("", "bigram", "policy"))
    ap.add_argument("--split", default="heldout", choices=("heldout", "dev", "all"))
    ap.add_argument("--no-memory", action="store_true", help="the plain tree walk, without the memory of the conversation "
                                                                 "deciding (the live engine always decides with it)")
    ap.add_argument("--limit", type=int, default=0, help="at most N scripts (0 = all)")
    ap.add_argument("--show", type=int, default=0, help="print the first N disagreements")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    inv = Inventory.load(args.inventory)
    scripts = load_corpus(args.corpus)
    labels, unmatched = label(inv, scripts)
    n_lines = sum(len(s.turns) for s in scripts)
    print(f"corpus: {len(scripts)} scripts, {n_lines} AI turns | inventory: {len(inv.intents)} intents, "
          f"{sum(len(i.variants) for i in inv.intents.values())} variants")
    print(f"coverage: {n_lines - len(unmatched)}/{n_lines} lines map to an intent")
    if unmatched:
        for sid, line in unmatched[:15]:
            print(f"  UNMATCHED #{sid}: {line[:160]}")
    if args.check or not args.system:
        used = collections.Counter(i for seq in labels.values() for i in seq)
        for iid, it in inv.intents.items():
            print(f"  {used.get(iid, 0):6d}  {it.group:10s} {iid}")
        return 0 if not unmatched else 1

    dev = [s for s in scripts if s.split == "dev"]
    pool = scripts if args.split == "all" else [s for s in scripts if s.split == args.split]
    if args.limit:
        pool = pool[:args.limit]
    if args.system == "bigram":
        system: System = Bigram([labels[s.id] for s in dev])
    else:
        from callbot.postcall.engine import ReplaySystem      # the debrief core
        system = ReplaySystem(inv, memory=not args.no_memory)
        system.prepare(pool, labels)

    from callbot.core.tree import DebriefTree
    same = {n.besides["id"]: n.id for n in DebriefTree.load().nodes() if n.besides}
    rows, by_intent, confusion = [], collections.defaultdict(lambda: [0, 0]), collections.Counter()
    approved_skips = 0
    for s in pool:
        seq = labels[s.id]
        history: list[tuple[str, str, str]] = []
        for i, t in enumerate(s.turns):
            want = seq[i]
            got = system.next_intent(s, i, history)
            # the alternative form of a question ('besides access and staff training, ...') IS that question: which
            # form is said depends on what the rep really raised, and the scripts use it even when nothing was
            ok = same.get(got, got) == same.get(want, want)
            by_intent[want][0] += ok
            by_intent[want][1] += 1
            if not ok:
                # the scripts ask every question; the domain team allows skipping one the rep already answered unasked
                if want in getattr(system, "told", {}).get(s.id, [set()] * (i + 1))[i]:
                    approved_skips += 1
                confusion[(want, got)] += 1
                if len(rows) < args.show:
                    rows.append((s.id, i, want, got, t.ai, history[-1][2] if history else ""))
            history.append((want, t.ai, t.user))
    total = sum(v[1] for v in by_intent.values())
    right = sum(v[0] for v in by_intent.values())
    from callbot.core.comprehend import failure_report
    if failure_report():
        print(failure_report())
    print(f"\n{args.system} on {args.split}: {len(pool)} scripts, next-question agreement "
          f"{right}/{total} = {100.0 * right / max(1, total):.1f}%")
    if approved_skips:
        print(f"   {approved_skips} of the {total - right} disagreements are a question NOT asked because the rep had already answered it "
              f"unasked (allowed by the domain team, 2026-09-19; the scripts always ask). Counting those as agreed: "
              f"{100.0 * (right + approved_skips) / max(1, total):.1f}%")
    groups: dict[str, list[int]] = collections.defaultdict(lambda: [0, 0])
    for iid, (r, n) in by_intent.items():
        g = inv.intents[iid].group if iid in inv.intents else "?"
        groups[g][0] += r
        groups[g][1] += n
    print("by group : " + "  ".join(f"{g} {100.0 * r / n:.0f}% ({n})" for g, (r, n) in sorted(groups.items())))
    print("weakest intents:")
    for iid, (r, n) in sorted(by_intent.items(), key=lambda kv: kv[1][0] / kv[1][1])[:12]:
        print(f"  {100.0 * r / n:5.1f}%  {r:5d}/{n:<5d} {iid}")
    print("top confusions (wanted -> got):")
    for (w, g), c in confusion.most_common(10):
        print(f"  {c:5d}  {w} -> {g}")
    for sid, i, want, got, ai, prev_user in rows:
        print(f"\n  #{sid} turn {i}: wanted {want}, got {got}\n     rep had said: {prev_user[:200]}\n     script asked: {ai[:200]}")
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump({"system": args.system, "split": args.split, "agreement": right / max(1, total),
                       "by_intent": {k: v for k, v in by_intent.items()}}, fh, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
