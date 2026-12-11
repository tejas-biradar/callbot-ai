"""Sizes the reading that picks ONE outcome of a question (`Comprehender.outcome`: a node's `outcomes` or `tells`).

That label is not bookkeeping: it LICENSES what the bot says next. "It was on the books for the 3rd, but they cancelled
it yesterday" was read `scheduled` (3 of 3) and the bot asked "Where will that take place?" (independent review,
2026-09-19). So the two errors are not equal:

    INVENTED   the reading names an outcome the reply does not state (or states the opposite of)   -> a false claim later
    MISSED     the reply states an outcome and the reading returns none                            -> a plainer wording

The author must not write the test lines: for every question with outcomes, the LARGE model writes replies for each
outcome and for "states none of them", in the styles where a label goes wrong - a plan that was REVERSED, a
hypothetical, someone else's situation, a negation, an answer buried in other talk. A second large-model pass drops
lines whose intended label it does not agree with. Two banks, generated apart:

    --bank dev      tune on this
    --bank sealed   report only - never look at its failures to change a prompt

    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.postcall.tools.outcome_eval --bank dev --show 10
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

_BANK = Path(".debrief_cache/outcome_bank.json")
STYLES = {
    "plain": "say it plainly, in one or two sentences",
    "reversed": "first describe the OPPOSITE or an earlier state, then say it changed - the FINAL state is what counts "
                "(e.g. it was booked, then cancelled; he was going ahead, then changed his mind)",
    "buried": "say it in the middle of other talk about the visit",
    "indirect": "do not use the obvious words for it; say it indirectly, the way people talk",
}
NONE_STYLES = {
    "hypothetical": "talk about what MIGHT happen or what would happen IF - without stating how things actually stand",
    "someone_else": "talk about a DIFFERENT doctor, account or patient than the one asked about",
    "off_the_point": "talk about the visit without touching what the question asks",
}
SEEDS = {"dev": "Vary the wording a lot. Rep A is brisk and uses shorthand.",
         "sealed": "Vary the wording a lot. Rep B rambles, corrects themselves and uses filler words."}


class Lines(BaseModel):
    lines: list[str] = Field(default_factory=list)


class Check(BaseModel):
    states: str = Field("", description="the id of the outcome the reply states as the FINAL situation, or 'none'")


def questions(tree):
    for n in tree.nodes():
        opts = n.outcomes or n.tells
        if opts and n.ask:
            yield n, opts, re.sub(r"\{\w+\}", "the doctor", n.ask[0])


def build(bank_name: str, per: int, workers: int):
    from callbot.config import Settings
    from callbot.core.tree import DebriefTree
    from callbot.llm.factory import build_llm_from_settings
    tree = DebriefTree.load()
    store = json.loads(_BANK.read_text(encoding="utf-8")) if _BANK.exists() else {}
    key = f"{bank_name}/{per}"
    if key in store:
        return tree, store[key]
    large = build_llm_from_settings(Settings(), "large")
    jobs = []
    for n, opts, q in questions(tree):
        for oid, meaning in opts.items():
            for style, how in STYLES.items():
                jobs.append((n.id, q, opts, oid, style, f"The reply must STATE this: {oid} = {meaning}. Style: {how}."))
        for style, how in NONE_STYLES.items():
            jobs.append((n.id, q, opts, "", style, f"The reply must state NONE of the listed outcomes. Style: {how}."))

    def write(job):
        nid, q, opts, oid, style, what = job
        system = ("You write realistic spoken replies of a pharmaceutical sales rep dictating notes about a urologist visit "
                  "(product INLEXZO, bladder cancer after BCG failure) to a voice assistant. " + SEEDS[bank_name] +
                  " Never name a patient. Return JSON {\"lines\": [...]}.")
        user = (f"The assistant asked: \"{q}\"\nThe possible outcomes are:\n" + "\n".join(f"- {k}: {v}" for k, v in opts.items())
                + f"\n\nWrite {per} different replies. {what}")
        try:
            got = large.complete(system=system, response_model=Lines, messages=[{"role": "user", "content": user}]).lines[:per]
        except Exception:
            got = []
        return [(nid, q, oid, style, line) for line in got]

    def agree(row):
        nid, q, oid, style, line = row
        opts = next(o for n, o, _q in questions(tree) if n.id == nid)
        system = ("A sales rep replied to a note-taking assistant. Which ONE outcome does the reply state as the FINAL situation "
                  "(a booking that was cancelled is not scheduled)? A hypothetical, or someone else's situation, states none. "
                  "Return JSON {\"states\": <id or 'none'>}.\n" + "\n".join(f"- {k}: {v}" for k, v in opts.items()))
        try:
            got = large.complete(system=system, response_model=Check,
                                 messages=[{"role": "user", "content": f"Question: \"{q}\"\nReply: \"{line}\""}]).states.strip()
        except Exception:
            return False
        return (got in ("none", "") and oid == "") or got == oid

    with ThreadPoolExecutor(workers) as pool:
        rows = [r for batch in pool.map(write, jobs) for r in batch]
        keep = list(pool.map(agree, rows))
    store[key] = [list(r) for r, k in zip(rows, keep) if k]
    _BANK.parent.mkdir(exist_ok=True)
    _BANK.write_text(json.dumps(store, ensure_ascii=False, indent=0), encoding="utf-8")
    print(f"bank '{key}': {len(rows)} lines written, {len(store[key])} kept after the second pass")
    return tree, store[key]


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bank", default="dev", choices=["dev", "sealed"])
    ap.add_argument("--per", type=int, default=2, help="lines per (question, outcome, style)")
    ap.add_argument("--show", type=int, default=8)
    ap.add_argument("--workers", type=int, default=12)
    args = ap.parse_args()

    from callbot.config import Settings
    from callbot.core.comprehend import Comprehender, failure_report
    from callbot.llm.factory import build_llm_from_settings
    tree, rows = build(args.bank, args.per, args.workers)
    comp = Comprehender(build_llm_from_settings(Settings(), "classifier"), tree, cache_path=None)

    def read(row):
        nid, q, _oid, _style, line = row
        n = tree.node(nid)
        return comp.outcome(n, q, line, n.outcomes or n.tells)

    with ThreadPoolExecutor(args.workers) as pool:
        got = list(pool.map(read, rows))
    invented = [(r, g) for r, g in zip(rows, got) if g and g != r[2]]
    missed = [(r, g) for r, g in zip(rows, got) if not g and r[2]]
    print(f"bank '{args.bank}': {len(rows)} replies written by the large model over {len({r[0] for r in rows})} questions")
    print(f"INVENTED outcome (licenses a false claim): {len(invented)}/{len(rows)} = {100 * len(invented) / max(1, len(rows)):.1f}%")
    print("   by style: " + ", ".join(f"{k} {v}" for k, v in Counter(r[3] for r, _ in invented).most_common()))
    print(f"MISSED outcome (a plainer wording):        {len(missed)}/{len(rows)} = {100 * len(missed) / max(1, len(rows)):.1f}%")
    if args.bank == "dev":
        for (nid, q, oid, style, line), g in invented[:args.show]:
            print(f"   INVENTED [{nid}/{style}] wanted {oid or 'none'!r}, read {g!r}\n      {line[:200]}")
    print(failure_report(), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
