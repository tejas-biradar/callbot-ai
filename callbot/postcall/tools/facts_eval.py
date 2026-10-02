"""Sizes the reading that says WHAT THE REP SAID (`Comprehender.said`) - the facts a question or a wording builds on.

The two errors are not equal. A MISSED fact costs a plainer wording. An INVENTED fact lets the bot claim something
the rep never said ("the staff training you mentioned") - the defect the domain team reported. So the headline is
invented facts per 100 replies, and it must stay near zero.

Replies are the domain scripts' own rep lines (unique, after the identity step). The reference labels come from the
LARGE model, once, cached on disk; the reading under test is the small on-path model with its proof check (the
quoted words must be in the reply).

    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.postcall.tools.facts_eval --split dev --n 240 --show 8
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

_BANK = Path(".debrief_cache/facts_bank.json")
_EXTRA = ["Not at the moment.", "Nothing on that yet.", "No, not yet.", "I'm not sure yet.", "no nothing like that",
          "no they want to schedule once the approval comes", "I am not sure about the exact date it will occur in ASC princeton"]


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--split", default="dev", choices=["dev", "heldout"])
    ap.add_argument("--n", type=int, default=240)
    ap.add_argument("--seed", type=int, default=5)
    ap.add_argument("--show", type=int, default=8)
    ap.add_argument("--workers", type=int, default=16)
    args = ap.parse_args()

    from callbot.config import Settings
    from callbot.core.comprehend import Comprehender, _CONTEXT, _lines, failure_report
    from callbot.postcall.corpus import load_corpus
    from callbot.postcall.inventory import Inventory
    from callbot.core.record import SaidReading
    from callbot.core.tree import DebriefTree
    from callbot.llm.factory import build_llm_from_settings

    st = Settings()
    tree, inv = DebriefTree.load(), Inventory.load()
    seen, replies = set(), []
    for s in load_corpus():
        if s.split != args.split:
            continue
        seq = [(inv.match(t.ai) or ("", 0))[0] for t in s.turns]
        if "opener_broad" not in seq:
            continue
        for t in s.turns[seq.index("opener_broad"):]:
            key = re.sub(r"\d+", "#", (t.user or "").strip().lower())
            if key and key not in seen and len(key.split()) >= 3:
                seen.add(key)
                replies.append(t.user.strip())
    random.Random(args.seed).shuffle(replies)
    replies = replies[:args.n] + _EXTRA

    definition = json.dumps(tree.facts, sort_keys=True)
    key = f"{args.split}/{args.n}/{args.seed}/" + hashlib.sha1(definition.encode()).hexdigest()[:10]
    store = json.loads(_BANK.read_text(encoding="utf-8")) if _BANK.exists() else {}
    if key not in store:
        large = build_llm_from_settings(st, "large")
        system = (_CONTEXT + "From the list below, return what the REP SAYS in this reply - each with the rep's exact words. Only "
                  "what is plainly said counts. [] is the normal answer.\n" + _lines(tree.facts) + "\nReturn JSON.")

        def label(reply):
            got = large.complete(system=system, response_model=SaidReading,
                                 messages=[{"role": "user", "content": f"Rep said: \"{reply}\"\n\nReturn the JSON."}])
            return sorted({x.fact for x in got.said if x.fact in tree.facts})

        with ThreadPoolExecutor(args.workers) as pool:
            store[key] = dict(zip(replies, pool.map(label, replies)))
        _BANK.parent.mkdir(exist_ok=True)
        _BANK.write_text(json.dumps(store, ensure_ascii=False), encoding="utf-8")
    ref = store[key]

    comp = Comprehender(build_llm_from_settings(st, "classifier"), tree, cache_path=None)
    with ThreadPoolExecutor(args.workers) as pool:
        raw = list(pool.map(comp.said, replies))
    got = [sorted({x.fact for x in r if x.fact in tree.facts}) for r in raw]
    quote = {(reply, x.fact): x.quote for reply, r in zip(replies, raw) for x in r}

    invented, missed, rows = Counter(), Counter(), []
    for reply, g in zip(replies, got):
        r = set(ref.get(reply, []))
        for f in set(g) - r:
            invented[f] += 1
            rows.append(("INVENTED", f, reply))
        for f in r - set(g):
            missed[f] += 1
            rows.append(("missed", f, reply))
    print(f"{len(replies)} replies from {args.split}")
    print(f"{'fact':26s} {'reference says said':>20} {'caught':>8} {'INVENTED':>9}")
    for f in tree.facts:
        n = sum(1 for reply in replies if f in ref.get(reply, []))
        print(f"{f:26s} {n:20d} {n - missed[f]:8d} {invented[f]:9d}")
    total = sum(invented.values())
    print(f"\ninvented facts: {total} over {len(replies)} replies = {100 * total / len(replies):.1f} per 100 replies   "
          f"(missed: {sum(missed.values())})")
    for kind, f, reply in [x for x in rows if x[0] == "INVENTED"][:args.show] + [x for x in rows if x[0] == "missed"][:args.show // 2]:
        print(f"   {kind:8s} {f:24s} <- {reply[:230]}")
        if kind == "INVENTED":
            print(f"            proof offered: {quote.get((reply, f), '')!r}")
    print(failure_report(), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
