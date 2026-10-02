"""Latency matrix - drive REAL scenarios through the HTTP turn path (speculation ON) for
several provider PROFILES and report wall-clock per turn + speculation hit rate.

    python -m callbot.legacy.tools.latency_matrix --list
    python -m callbot.legacy.tools.latency_matrix                                    # every runnable profile
    python -m callbot.legacy.tools.latency_matrix --profiles openai,minimax_m25hs --scenarios inlexzo,0,4
    python -m callbot.legacy.tools.latency_matrix --until-converged --max-rounds 5   # repeat until p50 settles

A profile is a set of Settings overrides for the ON-PATH roles (classifier + phraser) and
the background lanes. Profiles whose keys are missing from .env are skipped. Agenda
generation is forced to the instant `template` generator and writeback to `mock`: neither
is on the per-turn path, and gpt-5 agenda gen would add ~1 min per HCP per profile.

Per turn we record the SERVER wall-clock (request in -> reply out: `wall_ms` from the API),
phrasing first-token / full, whether the speculative phrasing was reused, and the action
kind - so a profile's speed reads as "how many turns hit the fast path", not one average.
A `--gap` sleep between turns simulates the human pause that hides the background lanes.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict
from pathlib import Path


# ---- profiles ------------------------------------------------------------------------

def _all_roles(provider: str, model: str) -> dict:
    return {
        "classifier_provider": provider, "classifier_model_id": model,
        "small_provider": provider, "small_model_id": model,
        "incall_provider": provider, "incall_model_id": model,
        "extractor_provider": provider, "extractor_model_id": model,
    }


_OAI_BG = {  # background lanes on the validated OpenAI models (off the latency path)
    "incall_provider": "openai", "incall_model_id": "gpt-4.1-mini",
    "extractor_provider": "openai", "extractor_model_id": "gpt-4.1-mini",
}
_MM_SPLIT = {"reasoning_split": True}

PROFILES: dict[str, dict] = {
    "openai": {  # the validated baseline (CLAUDE.md)
        "needs": ["openai_api_key"],
        "classifier_provider": "openai", "classifier_model_id": "gpt-4.1-nano",
        "small_provider": "openai", "small_model_id": "gpt-4.1-mini",
        **_OAI_BG,
    },
    "minimax_m25hs": {"needs": ["minimax_api_key"],
                      **_all_roles("minimax", "MiniMax-M2.5-highspeed"),
                      "minimax_extra_body": _MM_SPLIT},
    "minimax_m27hs": {"needs": ["minimax_api_key"],
                      **_all_roles("minimax", "MiniMax-M2.7-highspeed"),
                      "minimax_extra_body": _MM_SPLIT},
    "minimax_m3": {"needs": ["minimax_api_key"],  # winner: thinking off, no split
                   **_all_roles("minimax", "MiniMax-M3"),
                   "minimax_extra_body": {"thinking": {"type": "disabled"}}},
    "minimax_m3_split": {"needs": ["minimax_api_key"],  # control: split made M3 bimodal
                         **_all_roles("minimax", "MiniMax-M3"),
                         "minimax_extra_body": {**_MM_SPLIT, "thinking": {"type": "disabled"}}},
    # mixed: the classifier is the dominant on-path cost - try each side on the other vendor
    "mix_mm_classifier": {"needs": ["openai_api_key", "minimax_api_key"],
                          "classifier_provider": "minimax",
                          "classifier_model_id": "MiniMax-M2.5-highspeed",
                          "small_provider": "openai", "small_model_id": "gpt-4.1-mini",
                          **_OAI_BG, "minimax_extra_body": _MM_SPLIT},
    "mix_mm_phraser": {"needs": ["openai_api_key", "minimax_api_key"],
                       "classifier_provider": "openai", "classifier_model_id": "gpt-4.1-nano",
                       "small_provider": "minimax", "small_model_id": "MiniMax-M2.5-highspeed",
                       **_OAI_BG, "minimax_extra_body": _MM_SPLIT},
    "azure": {  # *_MODEL_ID = deployment names (rename to match your resource)
        "needs": ["azure_openai_api_key", "azure_openai_endpoint"],
        "classifier_provider": "azure", "classifier_model_id": "gpt-4.1-nano",
        "small_provider": "azure", "small_model_id": "gpt-4.1-mini",
        "incall_provider": "azure", "incall_model_id": "gpt-4.1-mini",
        "extractor_provider": "azure", "extractor_model_id": "gpt-4.1-mini",
    },
}

# run these when --profiles is not given (the rest are opt-in controls)
DEFAULT_PROFILES = ["openai", "minimax_m3", "minimax_m27hs", "azure"]

# common to every profile: nothing slow on the per-turn path; lanes as in production
BASE = {
    "agenda_generator_impl": "template",
    "large_provider": "mock", "writeback_provider": "mock",
    "incall_reasoning_enabled": True,
    "rolling_extraction_enabled": True,
    "working_set_loader": "jnj", "warm_reps": "os_001,is_001",
}


# ---- scenarios -----------------------------------------------------------------------

def _inlexzo(tag: str, script: list[str]) -> dict:
    return {"name": f"OS/os_001/hcp_uro_fulton/{tag}/INLEXZO",
            "rep_id": "os_001", "hcp_id": "hcp_uro_fulton", "brand": "INLEXZO", "script": script}


# The INLEXZO/OS variants exercise the query-graph branches: gates answered yes vs no,
# barrier drill-downs, off-scope interjections and a question to the bot, and an AE.
INLEXZO_SET = [
    _inlexzo("gates_clean", [
        "Hi, just finished with Dr. Fulton at The Uro Group.",
        "We talked about INLEXZO for one BCG-unresponsive patient.",
        "No barriers on the patient side, she is keen to go ahead.",
        "No workflow issues, the procedure room and nurses are ready.",
        "The order is in and access is cleared.",
        "Insertion is scheduled for next Thursday.",
        "Nothing else, that's everything.",
    ]),
    _inlexzo("gates_barriers", [
        "Hi, just finished with Dr. Fulton at The Uro Group.",
        "We talked about INLEXZO for one BCG-unresponsive patient.",
        "The patient is worried about the insertion procedure itself.",
        "He also said the nursing staff have not been trained on the insertion yet.",
        "Prior auth is still pending for the first case.",
        "Insertion is not scheduled yet, waiting on the PA.",
        "I will set up the OCE training and chase the PA with the payer team this week.",
        "That's everything.",
    ]),
    _inlexzo("offscope", [
        "Hi, just finished with Dr. Fulton.",
        "The parking there is a nightmare, took me twenty minutes.",
        "We talked about INLEXZO for one BCG-unresponsive patient.",
        "Can you book my lunch reservation for tomorrow?",
        "What did he raise last time about prior auth?",
        "Anyway, no barriers on the patient side.",
        "Insertion is scheduled for next week.",
        "That's it.",
    ]),
    _inlexzo("ae_monitoring", [
        "Hi, done with Dr. Fulton at The Uro Group.",
        "The first INLEXZO patient is two weeks in on treatment.",
        "The patient reported bladder pain and some urinary urgency after the insertion.",
        "He is managing it and keeping the patient on treatment for now.",
        "Nothing else notable, routine follow-up in two weeks.",
        "That's all.",
    ]),
]
INLEXZO = INLEXZO_SET[1]  # the original barrier walk, for --scenarios inlexzo
_INLEXZO_BY_TAG = {s["name"].split("/")[3]: s for s in INLEXZO_SET}


def _scenarios(spec: str) -> list[dict]:
    from callbot.legacy.tools.qa_suite import build_scenarios
    all_ = build_scenarios()
    out: list[dict] = []
    for tok in (spec or "").split(","):
        tok = tok.strip()
        if not tok:
            continue
        if tok == "inlexzo":
            out.append(INLEXZO)
        elif tok == "inlexzo_all":
            out.extend(INLEXZO_SET)
        elif tok in _INLEXZO_BY_TAG:
            out.append(_INLEXZO_BY_TAG[tok])
        elif tok == "all":
            out.extend(all_)
        else:
            out.append(all_[int(tok)])
    # default: the four INLEXZO branch variants + qa_suite access/barrier, offdomain/barrier, ae/clean
    return out or [*INLEXZO_SET, all_[6], all_[4], all_[3]]


# ---- run -----------------------------------------------------------------------------

def _runnable(name: str, settings) -> tuple[bool, str]:
    missing = [k for k in PROFILES[name]["needs"] if not getattr(settings, k, "")]
    return (not missing, ", ".join(missing))


def run_profile(name: str, scenarios: list[dict], repeats: int, gap: float) -> list[dict]:
    from fastapi.testclient import TestClient

    from callbot.apps import api
    from callbot.config import Settings

    over = {k: v for k, v in PROFILES[name].items() if k != "needs"}
    api.app.state.settings_override = Settings(**BASE, **over)
    rows: list[dict] = []
    with TestClient(api.app) as c:
        for scn in scenarios:
            for r in range(repeats):
                t0 = time.perf_counter()
                res = c.post("/calls", json={"rep_id": scn["rep_id"], "hcp_id": scn["hcp_id"]})
                res.raise_for_status()
                sid = res.json()["session_id"]
                open_ms = (time.perf_counter() - t0) * 1000.0
                print(f"  [{name}] {scn['name']} rep{r}  open {open_ms:,.0f} ms", flush=True)
                for i, utt in enumerate(scn["script"]):
                    row = {"profile": name, "scenario": scn["name"], "repeat": r, "turn": i,
                           "utt": utt}
                    t1 = time.perf_counter()
                    try:
                        tr = c.post(f"/calls/{sid}/turn", json={"utterance": utt})
                        row["client_ms"] = (time.perf_counter() - t1) * 1000.0
                        tr.raise_for_status()
                        j = tr.json()
                        row.update({"kind": j.get("kind", "?"), "spec_reused": bool(j.get("spec_reused")),
                                    "ttft_ms": float(j.get("ttft_ms") or 0),
                                    "full_ms": float(j.get("full_ms") or 0),
                                    "wall_ms": float(j.get("wall_ms") or row["client_ms"]),
                                    "reply": j.get("reply", "")})
                    except Exception as e:  # keep going; an error is a data point too
                        row.update({"kind": "ERROR", "spec_reused": False, "ttft_ms": 0.0,
                                    "full_ms": 0.0, "wall_ms": (time.perf_counter() - t1) * 1000.0,
                                    "error": f"{type(e).__name__}: {e}"[:200], "reply": ""})
                    rows.append(row)
                    flag = "*" if row["spec_reused"] else " "
                    print(f"    t{i} {row['kind']:12s} wall {row['wall_ms']:6,.0f}  ttft {row['ttft_ms']:5,.0f}"
                          f"  spec{flag}  {row['reply'][:70]}", flush=True)
                    if gap > 0:
                        time.sleep(gap)  # the human pause that hides the background lanes
    return rows


# ---- stats ---------------------------------------------------------------------------

def _pct(xs: list[float], p: float) -> float:
    if not xs:
        return float("nan")
    s = sorted(xs)
    k = max(0, min(len(s) - 1, int(round(p / 100.0 * (len(s) - 1)))))
    return s[k]


def summarize(rows: list[dict]) -> dict:
    by: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by[r["profile"]].append(r)
    out: dict[str, dict] = {}
    for p, rs in by.items():
        ok = [r for r in rs if r["kind"] != "ERROR"]
        walls = [r["wall_ms"] for r in ok]
        kinds: dict[str, list[float]] = defaultdict(list)
        for r in ok:
            kinds[r["kind"]].append(r["wall_ms"])
        out[p] = {
            "turns": len(rs), "errors": len(rs) - len(ok),
            "wall_p50": _pct(walls, 50), "wall_p90": _pct(walls, 90),
            "wall_max": max(walls) if walls else float("nan"),
            "ttft_p50": _pct([r["ttft_ms"] for r in ok], 50),
            "full_p50": _pct([r["full_ms"] for r in ok], 50),
            "spec_hit_rate": (sum(1 for r in ok if r["spec_reused"]) / len(ok)) if ok else 0.0,
            "over_2000": sum(1 for r in ok if r["turn"] > 0 and r["wall_ms"] > 2000),
            "by_kind": {k: {"n": len(v), "p50": _pct(v, 50)} for k, v in sorted(kinds.items())},
        }
    return out


def print_table(summ: dict, rnd: int) -> None:
    print(f"\n=== round {rnd}: cumulative per-profile latency (server wall-clock, ms) ===")
    print(f"{'profile':20s} {'turns':>5s} {'err':>3s} {'p50':>6s} {'p90':>6s} {'max':>6s}"
          f" {'ttft':>6s} {'phrase':>6s} {'spec%':>6s} {'>2s':>4s}")
    for p, s in summ.items():
        print(f"{p:20s} {s['turns']:5d} {s['errors']:3d} {s['wall_p50']:6,.0f} {s['wall_p90']:6,.0f}"
              f" {s['wall_max']:6,.0f} {s['ttft_p50']:6,.0f} {s['full_p50']:6,.0f}"
              f" {s['spec_hit_rate']*100:5.0f}% {s['over_2000']:4d}")
        print("   by kind: " + ", ".join(f"{k} n={v['n']} p50={v['p50']:,.0f}"
                                         for k, v in s["by_kind"].items()))


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profiles", default="", help="comma list (default: every runnable profile)")
    ap.add_argument("--scenarios", default="",
                    help="comma list of qa_suite idx | inlexzo | inlexzo_all | gates_clean | "
                         "gates_barriers | offscope | ae_monitoring | all")
    ap.add_argument("--repeats", type=int, default=1, help="calls per scenario per round")
    ap.add_argument("--gap", type=float, default=1.5, help="seconds between turns (human pause)")
    ap.add_argument("--until-converged", action="store_true",
                    help="repeat rounds until every profile's cumulative p50 drifts <= --tol")
    ap.add_argument("--max-rounds", type=int, default=4)
    ap.add_argument("--tol", type=float, default=0.05)
    ap.add_argument("--out", default="", help="write rows + summary JSON here")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()

    from callbot.config import Settings
    settings = Settings()
    names = [n for n in (args.profiles.split(",") if args.profiles else DEFAULT_PROFILES) if n]
    runnable: list[str] = []
    for n in names:
        if n not in PROFILES:
            raise SystemExit(f"unknown profile {n!r}; known: {', '.join(PROFILES)}")
        ok, missing = _runnable(n, settings)
        print(f"{'RUN ' if ok else 'SKIP'} {n:22s} {'' if ok else '(missing in .env: ' + missing + ')'}")
        if ok:
            runnable.append(n)
    if args.list:
        for i, sc in enumerate(_scenarios("all")):
            print(f"{i:2d}  {sc['name']}")
        for sc in INLEXZO_SET:
            print(f"{sc['name'].split('/')[3]:14s} {sc['name']}")
        return
    if not runnable:
        raise SystemExit("no runnable profile - add the provider keys to .env")

    scns = _scenarios(args.scenarios)
    rows: list[dict] = []
    prev: dict | None = None
    summ: dict = {}
    rounds = args.max_rounds if args.until_converged else 1
    for rnd in range(1, rounds + 1):
        for n in runnable:
            rows += run_profile(n, scns, args.repeats, args.gap)
        summ = summarize(rows)
        print_table(summ, rnd)
        if args.until_converged and prev is not None:
            drift = {p: abs(summ[p]["wall_p50"] - prev[p]["wall_p50"]) / max(prev[p]["wall_p50"], 1.0)
                     for p in summ if p in prev}
            print("  p50 drift vs previous round: " + ", ".join(f"{p} {d:.1%}" for p, d in drift.items()))
            if drift and all(d <= args.tol for d in drift.values()):
                print(f"  converged (all p50 drift <= {args.tol:.0%})")
                break
        prev = summ
    if args.out:
        Path(args.out).write_text(json.dumps({"rows": rows, "summary": summ}, indent=1), encoding="utf-8")
        print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
