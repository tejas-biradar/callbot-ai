"""Write the 'which question comes next' table the flow shows as a % next to each queued question.

From the domain team's scripted calls: every bot line is matched to its tree question (the same labelling as the script gate,
`replay_eval`), and each step 'question A, then question B' is counted. At a live point of the call, the flow takes the row
of the question being asked and shares 100% among the questions queued after it (`DebriefCall._odds`). It is SHOWN only -
the walk keeps the tree's order.

    python -m callbot.postcall.tools.next_odds [--corpus PATH] [--out PATH]
"""

from __future__ import annotations

import argparse
import collections
import json
from datetime import date
from pathlib import Path

from callbot.postcall.corpus import DEFAULT_PATH as CORPUS_PATH, load_corpus
from callbot.postcall.inventory import Inventory
from callbot.postcall.tools.replay_eval import label

OUT = "fixtures/jnj/postcall/next_question_odds.json"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--corpus", default=CORPUS_PATH)
    ap.add_argument("--out", default=OUT)
    args = ap.parse_args(argv)
    scripts = load_corpus(args.corpus)
    labels, unmatched = label(Inventory.load(), scripts)
    table: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for seq in labels.values():
        seq = [i for i in seq if i != "<unmatched>"]
        for a, b in zip(["<start>"] + seq, seq):
            if a != b:
                table[a][b] += 1
    out = {"source": f"{Path(args.corpus).name}: {len(scripts)} scripted calls, counted {date.today().isoformat()} "
                     f"({len(unmatched)} bot lines matched no question and were left out)",
           "use": "display only: the % next to a queued question in the flow; the walk keeps the tree's order",
           "next": {a: dict(c.most_common()) for a, c in sorted(table.items())}}
    Path(args.out).write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{args.out}: {len(out['next'])} questions, {sum(sum(c.values()) for c in table.values())} steps counted")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
