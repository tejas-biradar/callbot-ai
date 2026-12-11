"""Where does a debrief turn spend its time? A profile, not a benchmark: every stage of every turn and every model call
inside it, on real calls, with the production settings from .env.

A turn is three stages, one after the other:
    read     `fold()` - the reply's scoped readings, in two parallel waves (events, move, outcome, answers ... then the
             second looks); `reading.ms_wave1` is the first wave
    decide   `policy.decide()` - the tree proposes its next question; the MEMORY reading (`hear`) runs for it against
             the whole conversation, and for the next if that one is taken or dropped - one after the other
    say      the line: wordings, say-backs (a restatement is faithfulness-checked before it is spoken), the recap
Model calls started AHEAD of a stage (`DEBRIEF_HEAR_AHEAD`) or BETWEEN turns (recap restatements) are counted by the
stage they were started in, and marked when a later stage JOINED one still in flight.

    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.postcall.tools.latency_profile [--calls domain,visits] [--out prof.json]

Calls: the domain team's two review calls (feedback4) and two held-out visits to one doctor (the second remembers the
first). The rep answers the question actually asked, in the scripts' own words.
"""

from __future__ import annotations

import argparse
import contextvars
import json
import re
import statistics
import sys
import threading
import time
from collections import defaultdict

_STAGE: contextvars.ContextVar[str] = contextvars.ContextVar("stage", default="other")
_LOCK = threading.Lock()


class Recorder:
    def __init__(self) -> None:
        self.turns: list[dict] = []
        self.current: dict | None = None

    def call(self, reading: str, model: str, ms: float, stage: str) -> None:
        with _LOCK:
            if self.current is not None:
                self.current["calls"].append({"reading": reading, "model": model, "ms": round(ms), "stage": stage})


REC = Recorder()


def _instrument():
    """Wrap the core's stages and every model call - the code under test is not changed."""
    from callbot.postcall import comprehend, engine

    real_call_model = comprehend.Comprehender._call_model

    def timed_call_model(self, key, system, user, model, llm):
        t0 = time.perf_counter()
        try:
            return real_call_model(self, key, system, user, model, llm)
        finally:
            REC.call(model.__name__, getattr(llm, "model_id", "?"), (time.perf_counter() - t0) * 1000, _STAGE.get())

    comprehend.Comprehender._call_model = timed_call_model

    # generated speech (restatements, the 'Noted - ...' line) does not go through _call_model
    for name in ("reflect", "summarise"):
        real = getattr(comprehend.Comprehender, name)

        def wrap(real=real, name=name):
            def timed(self, *a, **k):
                t0 = time.perf_counter()
                try:
                    return real(self, *a, **k)
                finally:
                    REC.call(name, "speaker", (time.perf_counter() - t0) * 1000, _STAGE.get())
            return timed
        setattr(comprehend.Comprehender, name, wrap())

    # the thread pool runs submitted work in the SUBMITTER's stage (so ahead / between-turn work is attributed to it)
    real_submit = comprehend.ThreadPoolExecutor.submit

    def submit(self, fn, *a, **k):
        ctx = contextvars.copy_context()
        return real_submit(self, ctx.run, fn, *a, **k)
    comprehend.ThreadPoolExecutor.submit = submit

    real_fold = engine.fold
    real_next = engine.DebriefEngine._next
    real_prepare = engine.DebriefEngine._prepare_recap
    real_ahead = engine.DebriefEngine._start_hearing_ahead

    def staged(name, fn):
        def run(*a, **k):
            token = _STAGE.set(name)
            t0 = time.perf_counter()
            try:
                return fn(*a, **k)
            finally:
                if REC.current is not None:
                    REC.current["stages"][name] = REC.current["stages"].get(name, 0) + (time.perf_counter() - t0) * 1000
                _STAGE.reset(token)
        return run

    engine.fold = staged("read", real_fold)
    engine.DebriefEngine._next = staged("decide+say", real_next)
    engine.DebriefEngine._prepare_recap = staged("recap-ahead", real_prepare)
    engine.DebriefEngine._start_hearing_ahead = staged("hear-ahead", real_ahead)


def _calls(which: list[str]) -> list[tuple[str, dict]]:
    from pathlib import Path
    out = []
    if "domain" in which:
        spec = Path(__file__).resolve().parent / "latency_profile_calls.json"
        data = json.loads(spec.read_text(encoding="utf-8"))
        out += [(k, v) for k, v in data.items()]
    if "visits" in which:
        from callbot.postcall.corpus import load_corpus
        from callbot.postcall.inventory import Inventory
        inv = Inventory.load()
        by = defaultdict(list)
        for s in load_corpus():
            if s.split != "heldout":
                continue
            doc = next((m.group(1) for t in s.turns if (m := re.search(r"I found (Dr\. [A-Z][\w.'-]+(?: [A-Z][\w.'-]+)+) "
                                                                         r"affiliated with", t.ai))), "")
            if doc:
                by[(s.rep, doc)].append(s)
        pair = sorted((k, v) for k, v in by.items() if len(v) == 2)[0][1]
        ident = {"greet_ready": ["Yes, ready."], "id_who": ["I met Dr. Fulton."], "id_name": ["Matthew Fulton."],
                 "id_confirm_match": ["Yes, that's him."]}
        for n, script in enumerate(pair, 1):
            answers = dict(ident)
            for t in script.turns:
                hit = inv.match(t.ai)
                if hit and hit[0] not in ident:
                    answers.setdefault(hit[0], []).append(t.user)
            out.append((f"visit {n} (held-out script {script.id})", answers))
    return out


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--calls", default="domain,visits")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    _instrument()
    from callbot.config import Settings
    from callbot.data.jnj import build_jnj_dataset  # noqa: F401  (warms imports outside the timed turns)
    from callbot.postcall.service import DebriefCall, DebriefRuntime
    from callbot.container import build_system

    st = Settings()
    sysm = build_system(st)
    rt = DebriefRuntime(st, tree_path=st.debrief_tree_path, compliance=sysm.compliance)
    if getattr(st, "debrief_warm_up", True):                  # exactly what the API does at start-up
        t0 = time.perf_counter()
        print(f"warm-up at start-up: {rt.warm_up()}  ({(time.perf_counter() - t0) * 1000:.0f} ms, before any call)")
    store, _r, _ = sysm.warmer.get("os_001")
    print(f"models: classifier {st.model_for('classifier')} | memory {st.model_for('memory')} | small {st.model_for('small')}"
          f" | hear-ahead {st.debrief_hear_ahead}")

    for label, answers in _calls(args.calls.split(",")):
        call = DebriefCall(rt, f"prof{len(REC.turns)}", "os_001", "hcp_uro_fulton", store)
        call.open()
        node, used = "greet_ready", {}
        for _ in range(32):
            pool = answers.get(node) or (["Yes, ready."] if node == "greet_ready" else ["Nothing more on that."])
            reply = pool[min(used.get(node, 0), len(pool) - 1)]
            used[node] = used.get(node, 0) + 1
            REC.current = {"call": label, "asked": node, "stages": {}, "calls": []}
            t0 = time.perf_counter()
            out = call.turn(reply)
            REC.current["wall"] = (time.perf_counter() - t0) * 1000
            REC.current["next"] = out["debrief"]["node"]
            REC.turns.append(REC.current)
            REC.current = None
            if out.get("closed"):
                break
            node = out["debrief"]["node"] or node
        time.sleep(1.0)                              # let between-turn work finish before the next call is timed
        call.end()

    turns = REC.turns
    walls = sorted(t["wall"] for t in turns)
    pct = lambda xs, q: xs[min(len(xs) - 1, int(q * len(xs)))] if xs else 0  # noqa: E731
    print(f"\n{len(turns)} turns | wall p50 {pct(walls, .5):.0f} ms  p90 {pct(walls, .9):.0f} ms  max {walls[-1]:.0f} ms")
    for stage in ("read", "decide+say", "hear-ahead", "recap-ahead"):
        xs = sorted(t["stages"].get(stage, 0) for t in turns)
        print(f"   {stage:12s} p50 {pct(xs, .5):6.0f} ms   p90 {pct(xs, .9):6.0f} ms   share of wall {100 * sum(xs) / sum(walls):4.1f}%")

    print("\nmodel calls per turn, by stage (median):")
    for stage in ("read", "decide+say", "hear-ahead", "recap-ahead"):
        n = sorted(sum(1 for c in t["calls"] if c["stage"] == stage) for t in turns)
        print(f"   {stage:12s} {pct(n, .5):3d} calls   (max {n[-1] if n else 0})")

    print("\nwhere the DECIDE stage goes (the memory reading is sequential per proposed question):")
    agg = defaultdict(list)
    for t in turns:
        for c in t["calls"]:
            agg[(c["stage"], c["reading"])].append(c["ms"])
    for (stage, reading), xs in sorted(agg.items(), key=lambda kv: -sum(kv[1]))[:14]:
        print(f"   {stage:12s} {reading:22s} n={len(xs):4d}  p50 {statistics.median(xs):6.0f} ms  total {sum(xs) / 1000:6.1f} s")

    print("\nslowest turns:")
    for t in sorted(turns, key=lambda t: -t["wall"])[:8]:
        st_ = " ".join(f"{k} {v:.0f}" for k, v in t["stages"].items())
        n_dec = sum(1 for c in t["calls"] if c["stage"] == "decide+say")
        print(f"   {t['wall']:6.0f} ms  [{t['asked']} -> {t['next']}]  {st_}  | decide calls {n_dec}  ({t['call']})")
    if args.out:
        json.dump(turns, open(args.out, "w", encoding="utf-8"), indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
