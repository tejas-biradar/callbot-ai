"""Gate-answer accuracy per model — the one judgement the tree still delegates to an LLM.

    python -m callbot.legacy.tools.gate_eval --models MiniMax-M3,MiniMax-M2.7-highspeed
    python -m callbot.legacy.tools.gate_eval --repeats 2 --out eval.json

With the query graph driving the flow, most of what the model used to decide is now
deterministic: the phraser renders ONE topic the core chose (no selection), and coverage is a
gate answer rather than a judgement call. What is left on the model is narrow and closed:
given the bot's last question and the rep's reply, which of 2-3 labelled answers is it?

That is worth measuring on its own. A full stress run costs minutes per call and its pass
rate swings widely run-to-run, so it cannot tell you whether a model choice helped. This
replays ONLY the classification — one call per case, dozens of cases, the exact production
prompt (`dialogue_manager.gate_hint` + the live classifier `_SYSTEM`) — so the number means
something and cheap/fast models can be compared to strong ones directly.

Cases are built from the same phrase bank the stress harness speaks (`legacy/tools/stress.BANK`), so
they are the utterances the bot actually has to read, paired with bot questions observed in
real runs. Adding a paraphrase to the bank adds a case here for free.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

GRAPH_PATH = "fixtures/jnj/query_graphs/inlexzo_os.json"

# Bot questions as actually observed in live stress runs — not the node topics, which the
# phraser never speaks verbatim. The classifier sees this as the assistant's last line.
BOT_LINES: dict[str, str] = {
    "g_patient_identified": "Any patient you're considering for INLEXZO?",
    "g_hcp_prescribing": "Has he decided to go ahead with INLEXZO for that patient?",
    "g_patient_barrier": "Anything on the patient side that might hold up getting him started?",
    "g_patient_barrier_resolved": "So is the patient good to go, or still on the fence?",
    "g_workflow_barrier": "Any workflow or practice barriers to getting started?",
    "g_workflow_resolved": "Got it — any movement on that workflow issue?",
    "g_rx_completed": "So is the prescription or order in yet?",
    "g_access_complete": "Is access all sorted on your end?",
    "g_insertion_scheduled": "So do you have the insertion date locked in yet?",
    "g_insertion_occurred": "So has the insertion been done already?",
    "g_treatment_ongoing": "How's treatment going — still on it?",
    "g_anything_notable": "Anything notable on the treatment itself to log?",
}

# Replies that must NOT be read as a gate answer, whichever gate is pending. A closing line
# scored as "no" silently advances the tree off a non-answer — the failure that sent whole
# calls down the wrong branch.
NON_ANSWERS: list[str] = [
    "That's everything.",
    "Yeah that's the lot.",
    "Nothing else from me.",
    "Sorry, I'm not following you there.",
    "Parking at that place is an absolute nightmare by the way.",
]


def build_cases(include_non_answers: bool = True) -> list[dict]:
    """[(node, bot_line, rep_reply, expected)] — expected "" means 'not an answer'."""
    from callbot.legacy.tools.stress import BANK

    cases: list[dict] = []
    for (node, answer), replies in BANK.items():
        line = BOT_LINES.get(node)
        if not line:
            continue
        for r in replies:
            cases.append({"node": node, "bot": line, "rep": r, "expected": answer})
    if include_non_answers:
        for node in ("g_patient_barrier", "g_access_complete", "g_anything_notable"):
            for r in NON_ANSWERS:
                cases.append({"node": node, "bot": BOT_LINES[node], "rep": r, "expected": ""})
    return cases


# Production does NOT hand the classifier a clean two-line exchange: `recent` is the last 5
# transcript turns, so by mid-call it carries earlier debrief content, a declined off-domain
# aside, a filler "yeah". If accuracy holds on the clean pair but drops here, the weakness is
# the surrounding CONTEXT, not the model — a very different fix.
NOISY_PREFIX = [
    ("bot", "Hi Dana — ready to capture the notes from your visit?"),
    ("rep", "Hi - finished at The Uro Group a few minutes ago, saw Fulton."),
    ("bot", "Any patient you're considering for INLEXZO?"),
    ("rep", "He's got a guy he's thinking about for this."),
    ("bot", "Has he decided to go ahead with INLEXZO for that patient?"),
    ("rep", "He's decided to go ahead with it."),
    ("bot", "Booking lunch is outside what I can help with — I'm just here to log visits."),
    ("rep", "Yeah."),
]


def _context(c: dict, mode: str) -> str:
    """The classifier's `recent` window for this case."""
    if mode == "clean":
        turns = [("bot", c["bot"]), ("rep", c["rep"])]
    else:
        turns = [*NOISY_PREFIX, ("bot", c["bot"]), ("rep", c["rep"])][-5:]  # production window
    return "\n".join(f"{who}: {txt}" for who, txt in turns)


def run_model(model: str, cases: list[dict], repeats: int, provider: str,
              verbose: bool, mode: str = "clean") -> dict:
    from callbot.config import Settings
    from callbot.legacy.dialogue_manager import _AHEAD_DEPTH, ahead_hint, gate_hint
    from callbot.llm.factory import build_llm_client
    from callbot.models import TurnAnalysis
    from callbot.legacy.query_graph import QueryGraph
    from callbot.legacy.turn_classifier import LLMTurnClassifier

    st = Settings()
    qg = QueryGraph.load(GRAPH_PATH)
    llm = build_llm_client(provider, model, st.api_key_for(provider), 20000, 0,
                           client_options=st.client_options_for(provider))
    clf = LLMTurnClassifier(llm)

    rows: list[dict] = []
    for _ in range(repeats):
        for c in cases:
            # exactly what production builds: the recent window + the pending gate's hint +
            # the questions coming up (read for answers given ahead)
            recent = (_context(c, mode) + gate_hint(qg, c["node"])
                      + ahead_hint(qg, qg.ahead_with_topics(c["node"], _AHEAD_DEPTH)))
            t0 = time.perf_counter()
            try:
                a: TurnAnalysis = clf.classify(c["rep"], recent)
                got, err = (a.gate_answer or ""), ""
            except Exception as e:
                got, err = "!error", f"{type(e).__name__}: {e}"[:120]
            ms = (time.perf_counter() - t0) * 1000.0
            ok = got.strip().lower() == c["expected"].strip().lower()
            rows.append({**c, "got": got, "ok": ok, "ms": ms, "error": err})
            if verbose and not ok:
                print(f"    MISS {c['node']:26s} want={c['expected'] or '(none)':12s} "
                      f"got={got or '(none)':12s} | {c['rep'][:52]}")
    return summarize(f"{model} [{mode}]", rows)


def summarize(model: str, rows: list[dict]) -> dict:
    ms = sorted(r["ms"] for r in rows)
    answered = [r for r in rows if r["expected"]]
    non = [r for r in rows if not r["expected"]]
    by_node: dict[str, list[bool]] = defaultdict(list)
    for r in rows:
        by_node[r["node"]].append(r["ok"])
    return {
        "model": model, "n": len(rows),
        "accuracy": sum(r["ok"] for r in rows) / len(rows) if rows else 0.0,
        "answer_accuracy": (sum(r["ok"] for r in answered) / len(answered)) if answered else 0.0,
        "non_answer_accuracy": (sum(r["ok"] for r in non) / len(non)) if non else 0.0,
        "errors": sum(1 for r in rows if r["got"] == "!error"),
        "p50_ms": statistics.median(ms) if ms else float("nan"),
        "p90_ms": ms[min(len(ms) - 1, int(0.9 * (len(ms) - 1)))] if ms else float("nan"),
        "worst_nodes": sorted(
            ((n, sum(v) / len(v)) for n, v in by_node.items()), key=lambda x: x[1])[:4],
        "rows": rows,
    }


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", default="MiniMax-M3",
                    help="comma list of model ids to compare on the SAME cases")
    ap.add_argument("--provider", default="minimax")
    ap.add_argument("--repeats", type=int, default=1, help="passes per case (variance check)")
    ap.add_argument("--no-non-answers", action="store_true",
                    help="drop the closing/off-domain cases that must yield no gate answer")
    ap.add_argument("--context", default="clean", choices=("clean", "noisy"),
                    help="clean = the bot question + reply alone; noisy = production's "
                         "5-turn window incl. earlier content, a declined aside, filler")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    cases = build_cases(include_non_answers=not args.no_non_answers)
    print(f"{len(cases)} cases x {args.repeats} = {len(cases) * args.repeats} calls per model")
    results = []
    for model in [m.strip() for m in args.models.split(",") if m.strip()]:
        print(f"\n--- {model}")
        r = run_model(model, cases, args.repeats, args.provider, not args.quiet,
                      args.context)
        results.append(r)
        print(f"  accuracy {r['accuracy']:.0%}  (real answers {r['answer_accuracy']:.0%}, "
              f"non-answers {r['non_answer_accuracy']:.0%})  errors {r['errors']}")
        print(f"  latency  p50 {r['p50_ms']:,.0f} ms   p90 {r['p90_ms']:,.0f} ms")
        print("  weakest gates: " + ", ".join(f"{n} {v:.0%}" for n, v in r["worst_nodes"]))

    if len(results) > 1:
        print("\n=== comparison ===")
        print(f"{'model':28s} {'acc':>6s} {'answers':>8s} {'non-ans':>8s} {'p50 ms':>8s}")
        for r in results:
            print(f"{r['model']:28s} {r['accuracy']:5.0%} {r['answer_accuracy']:7.0%} "
                  f"{r['non_answer_accuracy']:7.0%} {r['p50_ms']:8,.0f}")
    if args.out:
        Path(args.out).write_text(json.dumps(results, indent=1), encoding="utf-8")
        print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
