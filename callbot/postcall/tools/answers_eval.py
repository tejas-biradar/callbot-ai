"""Sizes ONE reading on domain truth: "did this reply answer THIS question?" (`Comprehender.answers`).

The labelled set is not written by hand - it is the domain team's own scripted calls:

  ANSWERS      every (question, reply) pair the scripts contain at an open question, except replies the
               script itself treats as an interruption (the next line is a presence check, a cut-off
               clarification, an identifier refusal) or re-asks.
  OUT OF STEP  the same question paired with the reply the SAME script gives to a different question -
               what a reviewer typing from a script produces when the bot skipped a question they expected.
               A scripted reply often touches a second subject ("waiting on P&T review" does answer "what
               is the approval blocker?"), so each candidate is checked once by the LARGE model and kept
               only if it agrees no part of the reply answers the question. The bank is cached on disk.

Why it exists: editing this reading's prompt on eight hand-picked probes made them 12/12 and cost the
script gate a point ("I will report it after I finish this note" stopped counting as an answer to "has it
been reported?"). Tune on --split dev, report on --split heldout.

    python -m callbot.postcall.tools.answers_eval --split dev --per-node 10 --show 12
    python -m callbot.postcall.tools.answers_eval --reading second_look          # the look before a question is skipped
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pydantic import BaseModel, Field

from callbot.postcall.corpus import load_corpus
from callbot.postcall.inventory import Inventory
from callbot.core.tree import DebriefTree

_NOT_A_QUESTION = {"greet_ready", "pause", "presence_repeat", "id_lookup", "close"}
_GENERIC_NO = re.compile(r"^\s*(no|none|nothing|not really|nope)\b", re.I)
_BANK = Path(".debrief_cache/answers_bank.json")


class _Arbiter(BaseModel):
    reply_is_about: str = Field("", description="a few words")
    any_part_answers: bool = Field(False, description="true if ANY part of the reply answers the question or speaks to its subject")


def _norm(text: str) -> str:
    return re.sub(r"\d+", "#", re.sub(r"\s+", " ", (text or "").strip().lower()))


def build(split: str, per_node: int, seed: int):
    tree, inv = DebriefTree.load(), Inventory.load()
    interrupts = {e.node for e in tree.events.values()}
    identity = set(tree.identity_nodes()) | set(tree.placement_at)

    def open_question(nid: str) -> bool:
        n = tree.node(nid)
        return (n is not None and bool(n.topic) and not n.outcomes and nid not in _NOT_A_QUESTION
                and nid not in identity)

    pos, neg = defaultdict(dict), defaultdict(dict)
    for s in load_corpus():
        if split != "all" and s.split != split:
            continue
        seq = [(inv.match(t.ai) or ("", 0))[0] for t in s.turns]
        answered = []                                           # (node, question, reply) the script accepts
        for i, t in enumerate(s.turns):
            nid, nxt = seq[i], seq[i + 1] if i + 1 < len(seq) else ""
            if not open_question(nid) or not (t.user or "").strip():
                continue
            if nxt in interrupts or nxt in _NOT_A_QUESTION - {"close"} or nxt == nid:
                continue                                        # the script itself did not take it as an answer
            answered.append((nid, t.ai, t.user))
        for nid, q, reply in answered:
            pos[nid].setdefault(_norm(reply), [nid, q, reply, True])
            for mid, _, other in answered:
                if mid == nid or _GENERIC_NO.match(other) or set(tree.node(mid).informs) & set(tree.node(nid).informs):
                    continue
                neg[nid].setdefault(_norm(other), [nid, q, other, False])
    rng = random.Random(seed)
    cases = []
    for bucket, take in ((pos, per_node), (neg, per_node * 2)):   # negatives are thinned by the arbiter
        for nid in sorted(bucket):
            rows = list(bucket[nid].values())
            rng.shuffle(rows)
            cases += rows[:take]
    return tree, cases


def bank(split: str, per_node: int, seed: int, workers: int):
    """The labelled set, with the out-of-step candidates cleaned once by the large model (cached)."""
    from callbot.config import Settings
    from callbot.llm.factory import build_llm_from_settings
    tree, cases = build(split, per_node, seed)
    key = f"{split}/{per_node}/{seed}"
    store = json.loads(_BANK.read_text(encoding="utf-8")) if _BANK.exists() else {}
    if key not in store:
        large = build_llm_from_settings(Settings(), "large")
        system = ("A note-taking assistant asked a pharmaceutical sales rep a question about a visit to a urologist. "
                  "State in a few words what the reply is about, then whether ANY part of the reply answers the question "
                  "or speaks to the question's subject. Return JSON.")

        def judge(case):
            if case[3]:
                return True
            try:
                got = large.complete(system=system, response_model=_Arbiter, messages=[{
                    "role": "user", "content": f"The question was about: {tree.node(case[0]).topic}\nQuestion: \"{case[1]}\"\nReply: \"{case[2]}\""}])
                return not got.any_part_answers
            except Exception as exc:
                raise SystemExit(f"the arbiter call failed - no bank was written ({type(exc).__name__}: {str(exc)[:160]})")

        with ThreadPoolExecutor(workers) as pool:
            keep = list(pool.map(judge, cases))
        store[key] = [c for c, k in zip(cases, keep) if k]
        _BANK.parent.mkdir(exist_ok=True)
        _BANK.write_text(json.dumps(store, ensure_ascii=False, indent=0), encoding="utf-8")
    rows, seen, out = store[key], Counter(), []
    for c in rows:                                              # at most per_node of each kind per question
        seen[(c[0], c[3])] += 1
        if seen[(c[0], c[3])] <= per_node:
            out.append(tuple(c))
    return tree, out


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--split", default="dev", choices=["dev", "heldout", "all"])
    ap.add_argument("--per-node", type=int, default=10)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--show", type=int, default=10, help="failures to print per kind")
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--repeats", type=int, default=1, help="fresh readings per case")
    ap.add_argument("--prompt-file", default="", help="try another wording of the reading's instruction")
    ap.add_argument("--reading", default="answers", choices=["answers", "second_look"],
                    help="second_look = the check made before a volunteered answer SKIPS a question")
    args = ap.parse_args()

    from callbot.config import Settings
    from callbot.core.comprehend import Comprehender
    from callbot.core.record import Filed
    from callbot.llm.factory import build_llm_from_settings

    tree, cases = bank(args.split, args.per_node, args.seed, args.workers)
    comp = Comprehender(build_llm_from_settings(Settings(), "classifier"), tree, cache_path=None)
    if args.prompt_file:
        text = open(args.prompt_file, encoding="utf-8").read().strip()
        if args.reading == "second_look":
            comp.second_look_system = text
        else:
            comp.answers_system = text
    cases = cases * args.repeats

    def one(case):
        nid, q, reply, _ = case
        comp._cache.clear()
        if args.reading == "second_look":                       # same relation, asked BEFORE the question is put
            return comp._makes_pointless(Filed(node=nid, quote=reply))
        return comp.answers(q, reply, tree.node(nid).topic)

    with ThreadPoolExecutor(args.workers) as pool:
        got = list(pool.map(one, cases))

    from callbot.core.comprehend import failure_report
    print(failure_report(), end="")
    for want, title, cost in ((True, "ANSWERS (the script accepts the reply)", "a wrong 'not answered' = a needless re-ask"),
                              (False, "OUT OF STEP (the reply belongs to another question)", "a wrong 'answered' = words filed under the wrong question")):
        rows = [(c, g) for c, g in zip(cases, got) if c[3] is want]
        ok = sum(1 for c, g in rows if g is want)
        print(f"\n{title}: {ok}/{len(rows)} = {100 * ok / max(1, len(rows)):.1f}%    ({cost})")
        by = Counter(c[0] for c, g in rows if g is not want)
        if by:
            print("   misses by question: " + ", ".join(f"{k} {v}" for k, v in by.most_common(8)))
        for c, g in [x for x in rows if x[1] is not want][:args.show]:
            print(f"   - [{c[0]}] Q: {c[1][:95]}\n       R: {c[2][:130]}")


if __name__ == "__main__":
    main()
