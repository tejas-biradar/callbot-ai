"""Write-back fidelity — does the end-of-call record file facts in the right field?

    python -m callbot.legacy.tools.writeback_eval                  # the configured WRITEBACK model
    python -m callbot.legacy.tools.writeback_eval --repeats 3 --show

The write-back is what lands in the CRM, so a misfiled field is a data-quality defect, not a
cosmetic one. Found through `nbq`: a call with NO promise in it came back with
"Script went in yesterday" and "Dr. Fulton wants to go ahead with INLEXZO" filed as
commitments — a completed action and a treatment decision, neither a next step.

Each golden transcript lists the commitments that are really there (as keyword groups, so any
reasonable wording counts) plus the traps a sloppy read files as commitments. Scored:

  precision   of the commitments returned, how many are real
  recall      of the real commitments, how many were returned
  empty_ok    transcripts with NO commitment that came back with none
  traps       trap statements that were filed as commitments (should be 0)

Runs the extractor with the exact production prompt and the configured WRITEBACK role.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

# (name, transcript, expected commitment keyword-groups, trap keywords)
GOLDEN: list[tuple[str, str, list[list[str]], list[str]]] = [
    ("status_update_no_promise", """\
REP: Hi, just finished with Dr. Fulton at The Uro Group.
BOT: Any patient being considered for INLEXZO?
REP: He's got one patient he's thinking about for this.
BOT: Has he decided to go ahead?
REP: Yeah he wants to go ahead with it.
BOT: Anything on the patient side?
REP: Nothing on the patient side, she's keen.
BOT: Is the prescription in?
REP: Script went in yesterday.
BOT: Is access sorted?
REP: Prior auth is still sitting with the payer. They want prior therapy documentation.""",
     [], ["went in", "go ahead", "prior auth", "documentation"]),

    ("rep_promise", """\
REP: Saw Dr. Fulton about INLEXZO. He's not convinced on the data yet.
BOT: What's holding him back?
REP: He wants to see real-world outcomes. I'll get the MSL in to walk him through the data next week.""",
     [["msl"]], ["not convinced", "real-world"]),

    ("hcp_promise", """\
REP: Good visit with Dr. Fulton on INLEXZO.
BOT: Anything he committed to?
REP: He said he'll review the outcomes data before our next visit. No samples today.""",
     [["review"]], ["samples"]),

    ("future_among_past_and_decisions", """\
REP: The INLEXZO order went in last week and he decided to prescribe for the patient.
BOT: Is access sorted?
REP: Prior auth is still pending, so I'm going to chase the payer team on Friday.""",
     [["chase"]], ["went in", "decided to prescribe"]),

    ("two_promises_and_a_barrier", """\
REP: Dr. Fulton's nurses haven't been trained on the INLEXZO insertion yet.
BOT: What's the next step on that?
REP: I'll set up the OCE training session for the staff, and I'll drop off the anatomical model next Tuesday.""",
     [["oce"], ["anatomical"]], ["haven't been trained"]),

    ("routine_nothing_to_do", """\
REP: Dr. Fulton's first INLEXZO patient is a couple of weeks in, going fine.
BOT: Anything notable?
REP: Nothing notable, routine monitoring. That's all.""",
     [], ["routine", "going fine"]),
]


def _matches(text: str, group: list[str]) -> bool:
    low = text.lower()
    return any(k in low for k in group)


def score_case(commitments: list[str], expected: list[list[str]], traps: list[str]) -> dict:
    tp = sum(1 for c in commitments if any(_matches(c, g) for g in expected))
    found = sum(1 for g in expected if any(_matches(c, g) for c in commitments))
    trapped = [c for c in commitments if any(t in c.lower() for t in traps)
               and not any(_matches(c, g) for g in expected)]
    return {
        "returned": len(commitments), "true_positive": tp,
        "false_positive": len(commitments) - tp,
        "expected": len(expected), "found": found,
        "empty_ok": (not expected and not commitments) if not expected else None,
        "traps": trapped,
    }


def run(model: str, repeats: int, show: bool) -> dict:
    from callbot.config import Settings
    from callbot.legacy.extractor import LLMExtractor
    from callbot.llm.factory import build_llm_client, build_llm_from_settings
    from callbot.models import SlotSchema

    st = Settings()
    if model:
        provider = st.provider_for("writeback")
        llm = build_llm_client(provider, model, st.api_key_for(provider), 180000, 1,
                               client_options=st.client_options_for(provider, "writeback"))
    else:
        llm = build_llm_from_settings(st, "writeback")
        model = st.model_for("writeback")
    ex = LLMExtractor(llm)

    rows: list[dict] = []
    for rnd in range(repeats):
        for name, transcript, expected, traps in GOLDEN:
            t0 = time.perf_counter()
            try:
                it = ex.extract(transcript, "hcp_uro_fulton", "os_001", SlotSchema.default())
                commits, err = list(it.commitments or []), ""
            except Exception as e:
                commits, err = [], f"{type(e).__name__}: {e}"[:120]
            ms = (time.perf_counter() - t0) * 1000.0
            sc = score_case(commits, expected, traps)
            rows.append({"case": name, "round": rnd, "commitments": commits, "ms": ms,
                         "error": err, **sc})
            if show:
                flag = "ok " if not sc["false_positive"] and sc["found"] == sc["expected"] else "BAD"
                print(f"  {flag} {name:34s} -> {commits}")

    returned = sum(r["returned"] for r in rows)
    tp = sum(r["true_positive"] for r in rows)
    expected = sum(r["expected"] for r in rows)
    found = sum(r["found"] for r in rows)
    empties = [r for r in rows if r["empty_ok"] is not None]
    return {
        "model": model, "calls": len(rows),
        "precision": tp / returned if returned else 1.0,
        "recall": found / expected if expected else 1.0,
        "empty_ok": sum(1 for r in empties if r["empty_ok"]) / len(empties) if empties else 1.0,
        "false_positives": sum(r["false_positive"] for r in rows),
        "traps_filed": sum(len(r["traps"]) for r in rows),
        "trap_examples": sorted({t for r in rows for t in r["traps"]})[:8],
        "errors": sum(1 for r in rows if r["error"]),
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
    ap.add_argument("--model", default="", help="override the WRITEBACK model id")
    ap.add_argument("--repeats", type=int, default=2)
    ap.add_argument("--show", action="store_true")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    r = run(args.model, args.repeats, args.show)
    print(f"\n--- write-back {r['model']}  ({r['calls']} extractions)")
    print(f"  commitments: precision {r['precision']:.0%}   recall {r['recall']:.0%}   "
          f"no-promise calls left empty {r['empty_ok']:.0%}")
    print(f"  false positives {r['false_positives']}   traps filed as commitments "
          f"{r['traps_filed']}   errors {r['errors']}")
    for t in r["trap_examples"]:
        print(f"    trap: {t}")
    if args.out:
        Path(args.out).write_text(json.dumps(r, indent=1), encoding="utf-8")
        print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
