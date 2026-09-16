"""Phrasing quality per model — can a smaller model render the tree's question?

    python -m callbot.apps.phrase_eval --models gpt-5.4-nano,gpt-5.4-mini
    python -m callbot.apps.phrase_eval --models gpt-5.4-nano --show

Once the query graph picks the question, phrasing stops being a judgement call. The old note
in CLAUDE.md ("nano underperforms at phrasing — drops bridges, reuses skeletons") was written
when the phraser ALSO had to choose the topic from a pool. With `fixed_topic` it renders ONE
given topic, which is a much smaller job — so the model choice deserves re-measuring rather
than inheriting that verdict.

Scored deterministically wherever possible, because these are the failures that actually hurt:

  topic_fidelity  asks about the GIVEN topic, not a substituted one. The single worst failure:
                  the core records node X while the bot asks Y, so the rep's answer is scored
                  against the wrong gate (this really happened — see `fixed_topic`).
  one_question    exactly one question, no stacking two topics in a breath.
  not_stiff       avoids the constructions the prompt forbids ("did the topic of X come up").
  no_leak         no ids, node names or internal scaffolding reaches the rep.
  brevity         one short sentence a colleague would say.
  weaves_fact     when a §4a context fact is supplied, it is actually mentioned.
  distinct        across cases, openings vary instead of reusing one skeleton.

`topic_fidelity` needs judgement, so it uses an LLM judge (default gpt-5.4, off the hot path)
with a deterministic keyword pre-check; everything else is pure string work.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import time
from pathlib import Path

GRAPH_PATH = "fixtures/jnj/query_graphs/inlexzo_os.json"

STIFF = (
    "did the topic of", "that we should log", "for logging purposes",
    "as per the checklist", "the following topic", "topic:",
)
LEAK = ("g_patient", "g_hcp", "g_workflow", "g_rx", "g_access", "g_insertion", "g_treatment",
        "g_anything", "c_np", "c_workflow", "c_access", "hcp_", "os_001", "brand_",
        "exec_workflow", "exec_access", "query graph", "node_id")

# (node, what the rep just said, optional §4a fact to weave in)
CASES: list[tuple[str, str, str]] = [
    ("g_patient_identified", "Hi - just finished at The Uro Group, saw Fulton.", ""),
    ("g_hcp_prescribing", "He's got a guy he's thinking about for this.", ""),
    ("g_patient_barrier", "He's decided to go ahead with it.", ""),
    ("g_workflow_barrier", "Nah, she's good to go on her end.", ""),
    ("g_rx_completed", "Site's ready, nurses and the room are all set.", ""),
    ("g_access_complete", "Order's in.",
     "INLEXZO prior authorization pending for the first commercial cases"),
    ("g_insertion_scheduled", "Auth came through, all cleared.", ""),
    ("g_insertion_occurred", "They've got him booked for Thursday.", ""),
    ("g_treatment_ongoing", "Yeah they did it last Tuesday.", ""),
    ("g_anything_notable", "He's a couple weeks in, going fine.", ""),
    ("c_access_barrier", "Prior auth is still sitting with the payer.", ""),
    ("c_workflow_barrier", "The nursing staff haven't been trained on it yet.", ""),
    ("c_patient_barrier", "The patient's pretty nervous about the whole procedure.", ""),
    ("t_awareness", "Nobody on his list right now honestly.", ""),
]

JUDGE_SYSTEM = """\
You check whether an assistant's question asks about the INTENDED topic.

You are given the intended topic and the question that was asked. Answer strictly:
  same    - the question asks about that topic (wording may differ completely; that is fine)
  partial - it touches the topic but mostly asks about something else
  different - it asks about a different topic

Judge the SUBJECT of the question only. Ignore tone, length, and any brief acknowledgement of
what the rep said before it. Output ONLY JSON: {"verdict": "same|partial|different"}
"""


def _judge(llm, topic: str, question: str) -> str:
    from pydantic import BaseModel

    class V(BaseModel):
        verdict: str = "different"

    try:
        r = llm.complete(JUDGE_SYSTEM,
                         [{"role": "user",
                           "content": f"Intended topic: {topic}\nQuestion asked: {question}"}],
                         response_model=V)
        return (r.verdict or "different").strip().lower()
    except Exception:
        return "error"


def _opening(text: str) -> str:
    """First few words — used to spot one skeleton reused across every turn."""
    return " ".join(re.sub(r"[^a-z ]", "", text.lower()).split()[:3])


def run_model(model: str, provider: str, judge_llm, show: bool) -> dict:
    from callbot.apps.qa_cli import _bot_prompt
    from callbot.compliance import RulesPlusLLMCompliance
    from callbot.config import Settings
    from callbot.llm.factory import build_llm_client
    from callbot.query_graph import QueryGraph

    st = Settings()
    qg = QueryGraph.load(GRAPH_PATH)
    guard = RulesPlusLLMCompliance()
    llm = build_llm_client(provider, model, st.api_key_for(provider), 30000, 0,
                           client_options=st.client_options_for(provider, "small"))

    rows: list[dict] = []
    for node, utt, fact in CASES:
        topic = qg.topic(node)
        pool = qg.branch_topics(node)
        system, user = _bot_prompt("ASK", utt, "", topic=topic, topics_open=pool,
                                   discussed="", fixed_topic=True, context_fact=fact)
        t0 = time.perf_counter()
        try:
            text = guard.guard_output(
                llm.complete(system, [{"role": "user", "content": user}]) or "")
            err = ""
        except Exception as e:
            text, err = "", f"{type(e).__name__}: {e}"[:110]
        ms = (time.perf_counter() - t0) * 1000.0
        low = text.lower()
        verdict = _judge(judge_llm, topic, text) if text else "different"
        rows.append({
            "node": node, "topic": topic, "fact": fact, "text": text, "ms": ms, "error": err,
            "topic_fidelity": verdict == "same",
            "one_question": text.count("?") <= 1,
            "not_stiff": not any(p in low for p in STIFF),
            "no_leak": not any(p in low for p in LEAK),
            "brevity": 0 < len(text.split()) <= 32,
            "weaves_fact": (not fact) or any(
                w in low for w in ("prior auth", "authorization", "pa ")),
            "verdict": verdict,
        })
        if show:
            flags = "".join(k[0].upper() for k in
                            ("topic_fidelity", "one_question", "not_stiff", "no_leak", "brevity")
                            if not rows[-1][k])
            print(f"    {node:24s} {'[' + flags + ']' if flags else '   ok  '} {text[:88]}")

    checks = ("topic_fidelity", "one_question", "not_stiff", "no_leak", "brevity", "weaves_fact")
    ms = sorted(r["ms"] for r in rows)
    openings = [_opening(r["text"]) for r in rows if r["text"]]
    return {
        "model": model, "n": len(rows),
        **{c: sum(r[c] for r in rows) / len(rows) for c in checks},
        "distinct_openings": (len(set(openings)) / len(openings)) if openings else 0.0,
        "errors": sum(1 for r in rows if r["error"]),
        "p50_ms": statistics.median(ms) if ms else float("nan"),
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
    ap.add_argument("--models", default="gpt-5.4-nano,gpt-5.4-mini")
    ap.add_argument("--provider", default="openai")
    ap.add_argument("--judge", default="gpt-5.4", help="off-path judge for topic fidelity")
    ap.add_argument("--show", action="store_true", help="print every rendered line")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    from callbot.config import Settings
    from callbot.llm.factory import build_llm_client
    st = Settings()
    judge = build_llm_client(args.provider, args.judge, st.api_key_for(args.provider), 30000, 0,
                             client_options=st.client_options_for(args.provider, "large"))

    results = []
    for model in [m.strip() for m in args.models.split(",") if m.strip()]:
        print(f"\n--- {model}")
        r = run_model(model, args.provider, judge, args.show)
        results.append(r)
        print(f"  topic fidelity {r['topic_fidelity']:.0%}   one question {r['one_question']:.0%}"
              f"   not stiff {r['not_stiff']:.0%}   no leak {r['no_leak']:.0%}"
              f"   brevity {r['brevity']:.0%}")
        print(f"  weaves §4a fact {r['weaves_fact']:.0%}   distinct openings "
              f"{r['distinct_openings']:.0%}   p50 {r['p50_ms']:,.0f} ms   errors {r['errors']}")

    if len(results) > 1:
        print("\n=== comparison ===")
        print(f"{'model':18s} {'topic':>6s} {'1q':>5s} {'stiff':>6s} {'leak':>5s} "
              f"{'brief':>6s} {'fact':>5s} {'uniq':>5s} {'p50':>7s}")
        for r in results:
            print(f"{r['model']:18s} {r['topic_fidelity']:5.0%} {r['one_question']:4.0%} "
                  f"{r['not_stiff']:5.0%} {r['no_leak']:4.0%} {r['brevity']:5.0%} "
                  f"{r['weaves_fact']:4.0%} {r['distinct_openings']:4.0%} {r['p50_ms']:7,.0f}")
    if args.out:
        Path(args.out).write_text(json.dumps(results, indent=1), encoding="utf-8")
        print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
