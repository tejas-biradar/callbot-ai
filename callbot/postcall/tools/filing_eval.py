"""Sizes the check that lets a volunteered answer SKIP a question (`Comprehender._makes_pointless`).

The domain team allows skipping a question the rep already answered (decision 2026-09-19). That makes this check
the one place where the bot can silently LOSE a question: in their second review call "The patient is
BCG-unresponsive" was filed as the answer to "what does he usually do after BCG failure?", and that question was
never asked.

The test set is the check's REAL input, not invented pairs: every (rep's words, question) candidate the routing
reading proposes while replaying the domain scripts. Routing proposes clauses that share vocabulary with a question,
so these are the hard cases - an earlier measurement on whole out-of-step replies said 1% wrong accepts and missed
this entirely. Reference labels: the LARGE model, strict, cached on disk.

    wrong SKIP    the words do not give what the question asks for, yet it would be skipped   (a lost question)
    wrong RE-ASK  the words do give it, yet it would be asked again                          (robotic)

    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.postcall.tools.filing_eval --split dev --show 10
    ... --prompt-file x.txt     try another instruction for the check
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pydantic import BaseModel, Field

_BANK = Path(".debrief_cache/filing_bank.json")


class Label(BaseModel):
    words_are_about: str = Field("", description="a few words")
    gives_what_is_asked: bool = Field(False, description="true only if the words contain the specific information the question asks for")


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--split", default="dev", choices=["dev", "heldout"])
    ap.add_argument("--limit", type=int, default=0, help="scripts to replay (0 = the whole split)")
    ap.add_argument("--show", type=int, default=8)
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--prompt-file", default="")
    ap.add_argument("--labels", default="", help="a skip_candidates.csv filled in by the DOMAIN TEAM: score against their Y / N "
                                                 "instead of the large model's (see postcall/tools/label_export)")
    args = ap.parse_args()

    from callbot.config import Settings
    from callbot.core.comprehend import Comprehender, failure_report
    from callbot.postcall.corpus import load_corpus
    from callbot.postcall.engine import fold
    from callbot.postcall.inventory import Inventory
    from callbot.core.record import Filed, VisitRecord
    from callbot.core.tree import DebriefTree
    from callbot.llm.factory import build_llm_from_settings

    st = Settings()
    tree, inv = DebriefTree.load(), Inventory.load()
    comp = Comprehender(build_llm_from_settings(st, "classifier"), tree)          # cached: the scripts' readings
    seen: dict[tuple[str, str], None] = {}
    real = comp._makes_pointless

    def spy(filed):
        seen.setdefault((filed.node, filed.quote.strip()), None)
        return real(filed)

    comp._makes_pointless = spy
    scripts = [s for s in load_corpus() if s.split == args.split]
    scripts = scripts[:args.limit] if args.limit else scripts

    def replay(s):
        seq = [(inv.match(t.ai) or ("", 0))[0] for t in s.turns]
        record = VisitRecord(rep_name=s.rep)
        for i, t in enumerate(s.turns):
            fold(record, tree, comp, seq[i], t.ai, t.user)

    with ThreadPoolExecutor(args.workers) as pool:
        list(pool.map(replay, scripts))
    cands = sorted(seen)

    def question(nid):
        return re.sub(r"\{\w+\}", "the doctor", tree.node(nid).ask[0])

    store = json.loads(_BANK.read_text(encoding="utf-8")) if _BANK.exists() else {}
    todo = [c for c in cands if "|".join(c) not in store]
    if todo:
        large = build_llm_from_settings(st, "large")
        system = ("A note-taking assistant debriefs a pharmaceutical sales rep after a visit to a urologist. Earlier in the call the "
                  "rep said the words below. Later the assistant is due to ask the question below. Would asking it be REDUNDANT - do "
                  "the words already contain the specific information the question asks for? Words that share the subject or the "
                  "vocabulary but do not give what is asked are NOT enough (a patient's BCG status is not the doctor's usual next "
                  "step; 'being worked through scheduling' is not a barrier). 'None' / 'no ... needed' do answer a question that "
                  "asks whether there is any. State what the words are about, then decide. Return JSON.")

        def label(c):
            got = large.complete(system=system, response_model=Label, messages=[{"role": "user", "content":
                                 f"The question is about: {tree.node(c[0]).topic}\nThe question: \"{question(c[0])}\"\n"
                                 f"The rep's earlier words: \"{c[1]}\""}])
            return bool(got.gives_what_is_asked)

        with ThreadPoolExecutor(args.workers) as pool:
            for c, lab in zip(todo, pool.map(label, todo)):
                store["|".join(c)] = lab
        _BANK.parent.mkdir(exist_ok=True)
        _BANK.write_text(json.dumps(store, ensure_ascii=False), encoding="utf-8")

    reference = "the LARGE model"
    if args.labels:
        import csv
        human = {}
        for row in csv.reader(open(args.labels, encoding="utf-8")):
            if len(row) >= 5 and row[4].strip().upper()[:1] in ("Y", "N"):
                human[(row[1].strip(), row[3].strip())] = row[4].strip().upper().startswith("Y")
        cands = [c for c in cands if c in human]
        store = {"|".join(c): human[c] for c in cands}
        reference = f"the DOMAIN TEAM's labels ({len(cands)} rows of {args.labels})"
    fresh = Comprehender(build_llm_from_settings(st, "classifier"), tree, cache_path=None)
    if args.prompt_file:
        fresh.second_look_system = open(args.prompt_file, encoding="utf-8").read().strip()
    jobs = cands * args.repeats

    def check(c):
        fresh._cache.clear()
        return fresh._makes_pointless(Filed(node=c[0], quote=c[1]))

    with ThreadPoolExecutor(args.workers) as pool:
        got = list(pool.map(check, jobs))

    yes = [(c, g) for c, g in zip(jobs, got) if store["|".join(c)]]
    no = [(c, g) for c, g in zip(jobs, got) if not store["|".join(c)]]
    wrong_skip = [c for c, g in no if g]
    wrong_reask = [c for c, g in yes if not g]
    print(f"reference: {reference}")
    print(f"{len(cands)} routing candidates from {len(scripts)} {args.split} scripts: {len(yes) // args.repeats} really answer their question, "
          f"{len(no) // args.repeats} only share its subject")
    print(f"\nwrong SKIP   (a question silently lost): {len(wrong_skip)}/{len(no)} = {100 * len(wrong_skip) / max(1, len(no)):.1f}%")
    for (node, quote), n in Counter(wrong_skip).most_common(args.show):
        print(f"   - [{node}] \"{quote[:110]}\"   vs   {question(node)[:80]}")
    print(f"\nwrong RE-ASK (asks what was already said): {len(wrong_reask)}/{len(yes)} = {100 * len(wrong_reask) / max(1, len(yes)):.1f}%")
    for (node, quote), n in Counter(wrong_reask).most_common(args.show // 2):
        print(f"   - [{node}] \"{quote[:110]}\"   vs   {question(node)[:80]}")
    print(failure_report(), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
