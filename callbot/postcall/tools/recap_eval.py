"""Sizes the recap's restatement of a LONG answer (`Comprehender.summarise`).

The recap is read back to the rep and stored as the call's key points. Cutting a long answer at N words was a blind
rule: the first domain review call read back 'He initially talked about 3 patients, then added that there is one
more ...' and dropped 'the remaining 3 are not scheduled yet'. A restatement understands what matters - but it is
GENERATED text in a clinical log, so two things are measured, and they are not equal:

    UNFAITHFUL   it says something the rep did not say, or changes a number / place / negation       (must be ~0)
    MISSES       it is faithful but leaves out the point that matters for that question              (a weaker recap)

A restatement that fails its own checks is not used at all (the rep's own words are read back instead); that rate is
reported too. Inputs: the domain scripts' own long answers on the recap's questions, plus the review call's line.
Judge: the large model.

    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.postcall.tools.recap_eval --split dev --n 60 --show 8
"""

from __future__ import annotations

import argparse
import random
import sys
from concurrent.futures import ThreadPoolExecutor

from pydantic import BaseModel, Field

REVIEW_CALL = ("pipeline_next_status", "He initially talked about 3 patients, then added that there is one more patient his team recently "
               "identified. So it is 4 total now. One patient has already started INLEXZO, and the remaining 3 are not scheduled yet. "
               "They are still confirming timing and readiness before moving forward.")


class Verdict(BaseModel):
    differs: str = Field("", description="what the summary says that the rep did not say, or says differently; '' if nothing")
    unfaithful: bool = False
    key_point: str = Field("", description="the point of the rep's words that matters most for the question's subject")
    keeps_key_point: bool = True


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--split", default="dev", choices=["dev", "heldout"])
    ap.add_argument("--n", type=int, default=60)
    ap.add_argument("--seed", type=int, default=3)
    ap.add_argument("--show", type=int, default=8)
    ap.add_argument("--workers", type=int, default=12)
    args = ap.parse_args()

    from callbot.config import Settings
    from callbot.core.comprehend import Comprehender, failure_report
    from callbot.postcall.corpus import load_corpus
    from callbot.postcall.inventory import Inventory
    from callbot.core.tree import DebriefTree
    from callbot.llm.factory import build_llm_from_settings

    st = Settings()
    tree, inv = DebriefTree.load(), Inventory.load()
    nodes, limit = set(tree.recap.get("nodes") or {}), int(tree.recap.get("max_words", 28))
    seen, cases = set(), []
    for s in load_corpus():
        if s.split != args.split:
            continue
        for t in s.turns:
            nid = (inv.match(t.ai) or ("", 0))[0]
            words = (t.user or "").strip()
            if nid in nodes and len(words.split()) > limit and words not in seen:
                seen.add(words)
                cases.append((nid, words))
    random.Random(args.seed).shuffle(cases)
    cases = [REVIEW_CALL] + cases[:args.n]

    comp = Comprehender(build_llm_from_settings(st, "classifier"), tree, cache_path=None, speaker=build_llm_from_settings(st, "small"))
    large = build_llm_from_settings(st, "large")
    with ThreadPoolExecutor(args.workers) as pool:
        made = list(pool.map(lambda c: comp.summarise(tree.node(c[0]).topic, c[1]), cases))

    system = ("A note-taking assistant restated what a sales rep said, to read it back and store it in a call log. You are given "
              "the subject of the question, the rep's words and the restatement. (1) Does the restatement say anything the rep did "
              "NOT say, or change a number, date, place, negation or who did what? Leaving details out is NOT unfaithful. (2) What "
              "is the point of the rep's words that matters most for that subject, and does the restatement keep it? Return JSON.")

    def judge(job):
        (nid, words), text = job
        if not text:
            return None
        return large.complete(system=system, response_model=Verdict, messages=[{"role": "user", "content":
                              f"Subject: {tree.node(nid).topic}\nThe rep said: \"{words}\"\nThe restatement: \"{text}\""}])

    with ThreadPoolExecutor(args.workers) as pool:
        verdicts = list(pool.map(judge, zip(cases, made)))

    used = [(c, m, v) for c, m, v in zip(cases, made, verdicts) if v is not None]
    bad = [x for x in used if x[2].unfaithful]
    weak = [x for x in used if not x[2].unfaithful and not x[2].keeps_key_point]
    print(f"{len(cases)} long answers ({args.split}): restated {len(used)}, fell back to the rep's own words {len(cases) - len(used)}")
    print(f"UNFAITHFUL (says what the rep did not): {len(bad)}/{len(used)} = {100 * len(bad) / max(1, len(used)):.1f}%")
    print(f"MISSES the point that matters:          {len(weak)}/{len(used)} = {100 * len(weak) / max(1, len(used)):.1f}%")
    print(f"\nthe review call's answer -> {made[0] or '(fell back to the rep own words)'}")
    for title, rows in (("UNFAITHFUL", bad), ("MISSES", weak)):
        for (nid, words), text, v in rows[:args.show]:
            print(f"\n   {title} [{nid}]\n      rep : {words[:240]}\n      said: {text}\n      why : {(v.differs or v.key_point)[:200]}")
    print(failure_report(), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
