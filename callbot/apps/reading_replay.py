"""Phase 0 of docs/SLM_PLAN.md: the logging replay.

Runs the REAL engine (the same fold and decide steps the live bot runs, via the script gate's replay) over the domain
scripts with the reading log switched on, so every reading is recorded with the exact input production gives it: the
full prompt, the task, and which call and turn it came from. Training data for the in-house models is built from this
log (`training/build_datasets.py`), never reconstructed by hand.

    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.reading_replay --scripts 20      # a quick run
    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.reading_replay --scripts 300 --dev

Which scripts: the corpus is mostly repeats (2,384 distinct rep replies in 19,945 turns), so the held-out scripts are
chosen greedily to cover the most distinct (question, reply) pairs first; `--scripts N` takes the first N. `--dev` also
replays the corpus dev split, tagged `report_only` (the prompts were tuned on it; it is never training data).
Readings already in the on-disk cache cost nothing and are still logged with their full input.

Uses the models in .env (the teacher is the classifier / memory model there). The log holds rep speech: run it only on
the synthetic domain scripts and test sets, never on production calls (SLM_PLAN section 10).
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
import time
from pathlib import Path

from callbot.apps.replay_eval import label
from callbot.debrief import comprehend
from callbot.debrief.comprehend import LOG_CONTEXT, Comprehender
from callbot.debrief.corpus import load_corpus
from callbot.debrief.engine import ReplaySystem, fold, hear_for
from callbot.debrief.inventory import Inventory
from callbot.debrief.policy import Env, decide
from callbot.debrief.record import VisitRecord
from callbot.debrief.tree import DEFAULT_PATH as TREE_PATH


def _norm(text: str) -> str:
    return " ".join(re.sub(r"\d+", "#", re.sub(r"[^\w\s]", "", (text or "").lower())).split())


def covering_order(scripts, inv: Inventory) -> list:
    """Scripts ordered so each one adds the most (question, reply) pairs not yet covered."""
    keys = {}
    for s in scripts:
        pairs = set()
        for t in s.turns:
            m = inv.match(t.ai or "")
            pairs.add((m[0] if m else "?", _norm(t.user)))
        keys[s.id] = pairs
    by_id = {s.id: s for s in scripts}
    covered, order = set(), []
    remaining = dict(keys)
    while remaining:
        best = max(remaining, key=lambda k: (len(remaining[k] - covered), k))
        covered |= remaining.pop(best)
        order.append(by_id[best])
    return order


class LoggingReplay(ReplaySystem):
    """The script gate's replay, with each turn's readings tagged by call and turn in the reading log."""

    def _run(self, script, seq):
        record = VisitRecord(rep_name=script.rep)
        record.memory = self.memory
        env = Env(roster_match="id_spell_last" not in seq, others_matched="other_hcps_confirm" in seq)
        walkable = self.tree.branch_node_ids()
        hear = (lambda node_id: hear_for(record, self.tree, self.comprehender, node_id)) if self.memory else None
        base = dict(LOG_CONTEXT.get())
        for i, t in enumerate(script.turns):
            token = LOG_CONTEXT.set({**base, "turn": i, "asked": seq[i]})
            try:
                pred = decide(record, self.tree, env, self.richness, hear) or "<end>"
                record.say_back.clear()
                if pred != seq[i] and pred in walkable and pred not in seq[i:]:
                    record.passed.append(pred)
                if pred != seq[i] and pred == record.reask:
                    record.reask = ""
                fold(record, self.tree, self.comprehender, seq[i], t.ai, t.user)
                if seq[i] == "id_lookup":
                    for o in record.others:
                        o["matched"] = env.others_matched if o.get("matched") is None else o["matched"]
            finally:
                LOG_CONTEXT.reset(token)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scripts", type=int, default=20, help="held-out scripts to replay, most-covering first")
    ap.add_argument("--dev", action="store_true", help="also replay the corpus dev split, tagged report_only")
    ap.add_argument("--out", default="training_data/_log/readings.jsonl")
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tree_version = hashlib.sha1(Path(TREE_PATH).read_bytes()).hexdigest()[:12]
    inv = Inventory.load()
    scripts = load_corpus()
    labels, _ = label(inv, scripts)
    held = covering_order([s for s in scripts if s.split == "heldout"], inv)[: args.scripts]
    runs = [(s, "heldout") for s in held] + ([(s, "report_only") for s in scripts if s.split == "dev"] if args.dev else [])

    Comprehender.log_path = str(out)
    system = LoggingReplay(inv, workers=args.workers, memory=True)
    comp = system.comprehender
    t0 = time.perf_counter()

    def one(item):
        s, split = item
        token = LOG_CONTEXT.set({"source": "script", "source_id": s.id, "corpus_split": split,
                                 "tree_version": tree_version})
        try:
            system._run(s, labels[s.id])
        finally:
            LOG_CONTEXT.reset(token)

    from concurrent.futures import ThreadPoolExecutor
    done = 0
    with ThreadPoolExecutor(args.workers) as ex:
        for _ in ex.map(one, runs):
            done += 1
            if done % 25 == 0:
                print(f"  {done}/{len(runs)} scripts | model calls {comp.calls} | cache hits {comp.hits} | "
                      f"{time.perf_counter() - t0:.0f} s", flush=True)
    rows = sum(1 for _ in out.open(encoding="utf-8"))
    print(f"replayed {len(runs)} scripts ({len(held)} held-out, {len(runs) - len(held)} report-only) | log rows now {rows} | "
          f"model calls {comp.calls} | cache hits {comp.hits} | {time.perf_counter() - t0:.0f} s -> {out}")
    report = comprehend.failure_report()
    if report:
        print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
