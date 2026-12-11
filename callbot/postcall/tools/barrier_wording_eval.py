"""Choose the account-barrier wording on EVIDENCE: candidate wordings, rendered into the same real call contexts (taken
from postcall/tools/barrier_check transcripts), each judged several times by an independent reading of HOW the item is raised.

    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.postcall.tools.barrier_wording_eval --runs out/barrier_check/<run> --repeats 3

A floor for the domain team's review, not a replacement for it: the judge is a model, and its verdicts moved between runs
on the same line - hence repeats, the same contexts for every candidate, and rates rather than single verdicts.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

from callbot.postcall.tools.barrier_check import JUDGE

# {b}: the barrier's spoken form; {when}: 'in September'; {dr}: 'Doctor Marsh'. `mine` = the rep's own call note.
CANDIDATES = {
    "A_current": {"file": "Before we wrap up, one item on the account's file: {b}. Any update on that from this visit?",
                  "mine": "Before we wrap up - {when} you logged {b}. Any update on that from this visit?"},
    "B_one_last_thing": {"file": "One last thing before we wrap up - the account's file has {b}. Did anything come up on that today?",
                         "mine": "One last thing before we wrap up - your notes from {month} have {b}. Did anything come up on that today?"},
    "C_before_i_close": {"file": "Before I close this out - the account still shows {b}. Did that come up at all today?",
                         "mine": "Before I close this out - your {month} notes show {b}. Did that come up at all today?"},
    "D_any_news": {"file": "Last thing - any news on {b}? It's still open on the account's file.",
                   "mine": "Last thing - any news on {b}? It's still open from your {month} notes."},
}


def contexts(run_dir: Path) -> list[dict]:
    """The call up to (not including) each barrier line, and the barrier's spoken form, from a barrier_check run."""
    out = []
    for f in sorted(run_dir.glob("*.md")):
        lines = [l.strip() for l in f.read_text(encoding="utf-8").splitlines() if l.strip().startswith(("BOT:", "REP:"))]
        rec = re.search(r"^record: (.*)$", f.read_text(encoding="utf-8"), re.M)
        if not rec:
            continue
        bound = json.loads(rec.group(1)).get("account_barriers") or []
        idx = next((i for i, l in enumerate(lines) if "[account_barrier_" in l), None)
        if idx is None or not bound:
            continue
        b = bound[0]
        out.append({"name": f.stem, "before": [l.split("    [")[0] for l in lines[max(0, idx - 6): idx]], "say": b["say"],
                    "mine": bool(b.get("mine")), "when": b.get("when") or "", "doctor": bool(b.get("about_doctor"))})
    return out


def render(cand: dict, ctx: dict) -> str:
    month = (ctx["when"] or "in an earlier call").replace("in ", "", 1)
    text = cand["mine" if ctx["mine"] and ctx["when"] else "file"].format(b=ctx["say"], when=ctx["when"], month=month)
    return "BOT: " + text


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--runs", nargs="+", required=True, help="barrier_check run folders to take contexts from")
    ap.add_argument("--repeats", type=int, default=3)
    args = ap.parse_args()
    from concurrent.futures import ThreadPoolExecutor
    from callbot.config import Settings
    from callbot.llm.factory import build_llm_from_settings
    judge = build_llm_from_settings(Settings(), "large")
    ctxs = [c for d in args.runs for c in contexts(Path(d))]
    seen, uniq = set(), []
    for c in ctxs:                                   # one context per scenario
        if c["name"] not in seen:
            seen.add(c["name"]), uniq.append(c)
    jobs = [(name, c, r) for name in CANDIDATES for c in uniq for r in range(args.repeats)]

    def one(job):
        name, c, _r = job
        text = "\n".join(c["before"] + [render(CANDIDATES[name], c)])
        try:
            raw = judge.complete(system=JUDGE, messages=[{"role": "user", "content": text}])
            v = json.loads(raw[raw.find("{"): raw.rfind("}") + 1]).get("verdict", "")
        except Exception:
            v = "UNJUDGED"
        return name, c["name"], v

    with ThreadPoolExecutor(4) as ex:
        res = list(ex.map(one, jobs))
    by = defaultdict(list)
    for name, _ctx, v in res:
        by[name].append(v)
    print(f"{len(uniq)} contexts x {args.repeats} repeats per candidate")
    for name, vs in sorted(by.items(), key=lambda kv: -kv[1].count("NATURAL")):
        judged = [v for v in vs if v != "UNJUDGED"]
        print(f"  {name:18s} natural {judged.count('NATURAL')}/{len(judged)}  "
              f"({100 * judged.count('NATURAL') / max(1, len(judged)):.0f}%)   unjudged {vs.count('UNJUDGED')}")
    example = uniq[0]
    for name, cand in CANDIDATES.items():
        print(f"\n{name}: {render(cand, example)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
