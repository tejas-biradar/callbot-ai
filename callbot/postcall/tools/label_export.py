"""Sheets for the DOMAIN TEAM to label - a human reference no model and no engineer can tune on.

Two of the gates take their 'truth' from the large model: whether a rep's earlier words already answer a question
(`filing_eval`), and whether a bot line claims something the rep never said (`grounding_eval`, `live_judge_eval`). An
independent review pointed out that this measures agreement with a sibling model, not truth - and on the skip check
many of the model's 'wrong skips' are arguable ("the office is working through prior authorization" DOES name the
blocker). One afternoon of labelling settles it:

    docs/postcall/nbq/labelling/skip_candidates.csv   the rep's words + the question that would be SKIPPED    -> answer Y / N
    docs/postcall/nbq/labelling/bot_lines.csv         the call so far + the bot's next line                   -> false claim Y / N

Neither sheet shows what the model thought. When a sheet comes back filled in:

    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.postcall.tools.filing_eval --labels docs/postcall/nbq/labelling/skip_candidates.csv

    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.postcall.tools.label_export --live <file written by live_judge_eval --out>
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import re
import sys
from collections import defaultdict
from pathlib import Path

OUT = Path("docs/postcall/nbq/labelling")


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--n", type=int, default=120, help="skip candidates to export")
    ap.add_argument("--live", default="", help="a live_judge_eval --out file: its bot lines become the second sheet")
    ap.add_argument("--seed", type=int, default=19)
    args = ap.parse_args()

    from callbot.core.tree import DebriefTree
    tree = DebriefTree.load()
    OUT.mkdir(parents=True, exist_ok=True)
    rng = random.Random(args.seed)

    bank = Path(".debrief_cache/filing_bank.json")
    if bank.exists():
        by_node = defaultdict(list)
        for key in json.loads(bank.read_text(encoding="utf-8")):
            node, _, words = key.partition("|")
            if tree.node(node) is not None:
                by_node[node].append(words)
        rows = []
        per = max(1, args.n // max(1, len(by_node)))
        for node in sorted(by_node):
            words = sorted(set(by_node[node]))
            rng.shuffle(words)
            rows += [(node, w) for w in words[:per]]
        rng.shuffle(rows)
        with (OUT / "skip_candidates.csv").open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["id", "node", "the question that would be skipped", "what the rep had already said",
                        "do those words already answer that question? (Y / N)", "comment"])
            for i, (node, words) in enumerate(rows[:args.n], 1):
                w.writerow([i, node, re.sub(r"\{\w+\}", "the doctor", tree.node(node).ask[0]), words, "", ""])
        print(f"wrote {OUT / 'skip_candidates.csv'}: {min(len(rows), args.n)} candidates over {len(by_node)} questions")
    else:
        print("no .debrief_cache/filing_bank.json - run `python -m callbot.postcall.tools.filing_eval --split heldout --limit 300` first")

    if args.live:
        data = json.loads(Path(args.live).read_text(encoding="utf-8"))
        lines = [(c["k"], i, ln) for c in data["calls"] for i, ln in enumerate(c["lines"]) if i > 0]
        rng.shuffle(lines)
        with (OUT / "bot_lines.csv").open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["id", "the call so far", "the bot's next line",
                        "does the line state or presume something the rep never said? (Y / N)", "what, if so"])
            for n, (k, i, ln) in enumerate(lines[:100], 1):
                w.writerow([f"{k}.{i}", ln["before"], ln["bot"], "", ""])
        print(f"wrote {OUT / 'bot_lines.csv'}: {min(len(lines), 100)} bot lines from {len(data['calls'])} live calls")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
