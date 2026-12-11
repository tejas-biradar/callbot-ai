"""One REAL call over HTTP against the debrief core: every endpoint, latency per turn, the write-back.

The rep here LISTENS: each reply is keyed by the tree node the API says it is asking, so the call stays in
step whatever the bot skips. Four replies are deliberately off the script, because that is where the
conversation is judged:

  * a reply about another subject            -> kept, and the question is asked again
  * an adverse event mentioned in passing    -> safety queue on that turn + the reporting question
  * a barrier volunteered in the opener      -> filed, and the barriers question is not asked
  * a correction at the recap                -> lands on the question it corrects; the recap is read back again

Start the API first (`DIALOGUE_CORE=debrief` in `.env`), then:

    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.api
    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.postcall.tools.debrief_call_check

READ THE TRANSCRIPT - this prints it for a person; the exit code only covers what cannot be argued with
(the call closed, the log and the stage were written, no model call failed). Latency is wall-clock
request -> reply; do not read a delta from one run, and do not run it while a gate is using the API.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request

ANSWERS = {
    "id_who": ["I met Dr. Fulton."],
    "id_name": ["Matthew Fulton."],
    "id_confirm_match": ["Yes, that's him."],
    "opener_broad": ["He has 4 patients identified and 1 already started on INLEXZO. The main barrier he raised is "
                     "that the ASC has no buy-and-bill process yet."],
    "pipeline_next_status": ["He should start scheduling the 2nd patient in about two weeks. The 3rd was just identified."],
    "insertion_timing_site": ["He goes by the label and NCCN guidance.",          # deliberately another subject
                              "No exact date yet. It will be at the hospital outpatient department."],
    "insertion_support": ["The team is set. By the way, one of his patients had painful bladder spasms after the last dose.",
                          "The team is set."],
    "ae_reported": ["I will report it after this call."],
    "pipeline_barriers": ["Nothing beyond the buy-and-bill issue."],
    "profile_criteria": ["He sticks to the label - BCG-unresponsive CIS."],
    "profile_post_bcg": ["Clinical trials and cystectomy discussion first, then INLEXZO."],
    "challenge_sweep": ["No other challenges."],
    "close": ["Actually the insertion will be at the ASC, not the hospital.", "Yes, that's right."],
}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--rep", default="os_001")
    ap.add_argument("--wait", type=int, default=90, help="seconds to wait for the API to come up")
    args = ap.parse_args()

    def post(path, body=None):
        req = urllib.request.Request(args.url + path, data=json.dumps(body or {}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read().decode())

    for _ in range(args.wait):
        try:
            with urllib.request.urlopen(args.url + "/health", timeout=5):
                break
        except Exception:
            time.sleep(1)
    else:
        print(f"no API at {args.url}")
        return 2

    start = post("/calls", {"rep_id": args.rep})
    if start.get("core") != "debrief":
        print("the API is not running the debrief core - set DIALOGUE_CORE=debrief in .env and restart it")
        return 2
    sid, node = start["session_id"], "greet_ready"
    print(f"AI : {start['greeting']}")
    walls, used, failures, closed = [], {}, 0, False
    for _ in range(30):
        pool = ANSWERS.get(node, ["Yes, ready."] if node == "greet_ready" else ["Nothing more on that."])
        rep = pool[min(used.get(node, 0), len(pool) - 1)]
        used[node] = used.get(node, 0) + 1
        t0 = time.perf_counter()
        out = post(f"/calls/{sid}/turn", {"utterance": rep})
        walls.append(int((time.perf_counter() - t0) * 1000))
        failures += int(out.get("read_failures") or 0)
        print(f"REP: {rep}\nAI : {out['reply']}    [{walls[-1]} ms | reading {out.get('read_ms')} ms, "
              f"first wave {out.get('read_wave1_ms')} ms]")
        for n in out["debrief"]["notes"]:
            print(f"       - {n[:200]}")
        if out.get("closed"):
            closed = True
            break
        node = out["debrief"]["node"] or node

    end = post(f"/calls/{sid}/end")
    print("\n=== POST /end")
    print("written:", end["written"], "| hcp:", end["hcp_id"], "| stage:", end["stage"], "-", end["stage_label"])
    print("key_points:", end["interaction"]["key_points"])
    print("objections:", end["interaction"]["objections"])
    print("AE flag:", end["interaction"]["adverse_event_flag"])
    for n in end["interaction"]["notes"]:
        print("   note:", n[:170])
    ws = sorted(walls[1:]) or [0]
    print(f"\nwall-clock per turn over HTTP (excluding the cold first turn): p50 {ws[len(ws) // 2]} ms, "
          f"p90 {ws[int(len(ws) * 0.9)]} ms, max {max(ws)} ms; first turn {walls[0]} ms")

    problems = []
    if not closed:
        problems.append("the call never closed")
    if not (end["written"].get("interaction") and end["written"].get("stage")):
        problems.append(f"the write-back is incomplete: {end['written']}")
    if failures:
        problems.append(f"{failures} model call(s) FAILED during the call - nothing above is a measurement")
    for p in problems:
        print("*** " + p)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
