"""How many calls at once can one service process carry? A LOAD check with NO model: the real API over real HTTP, the
real debrief core and its reading pools - only the model is a fake that takes as long as one (0.6-1.4 s per reading,
the production p50 is ~0.9 s) and returns valid readings, so every turn does the work a real turn does. N calls run at
the same time, every turn has a deadline; a turn that misses it is reported HUNG.

    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.postcall.tools.load_check [--calls 4,8,16,32] [--turns 10]

Nothing is sent anywhere and no key is needed. Why it exists: a guess made ahead (`DEBRIEF_HEAR_AHEAD`) waits on the
readings it starts, and it used to run in the SAME pool as those readings. Measured with this check (2026-09-21): the
build handed over first hung EVERY call at 24 calls at once (16 with the re-aimed guesses); with the guesses on workers of
their own, 32 calls at once and none hung. What it measures now is capacity: turns slow down as the reading pool fills
(p50 about 1.5 s at 4 calls, 3-5 s at 32 over two runs), they do not stop. Exit code 1 if any turn hung.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import tempfile
import threading
import time
import urllib.request

REPLY = {
    "greet_ready": "Yes, ready.",
    "id_who": "I met Dr. Matthew Fulton.", "id_name": "Matthew Fulton.",
    "id_confirm_match": "Yes, that's him.",
    "opener_broad": "He has four identified patients and one started; the ASC has no buy-and-bill process yet.",
}


class SlowFake:
    """Takes as long as a model and returns VALID readings, so the walk moves the way a call does."""
    model_id = "slowfake"

    def complete(self, system, messages, response_model=None):
        time.sleep(random.uniform(0.6, 1.4))
        if response_model is None:
            return "Noted - the doctor has patients waiting on coverage."
        data = {
            "MoveReading": {"move": "answers"},
            "OutcomeReading": {"outcome": "yes"},
            "IdentityReading": {"hcp_name": "Dr. Matthew Fulton", "last_name": "Fulton", "has_first_and_last_name": True},
            "MatchReading": {"verdict": "CONFIRMS"},
            "FaithReading": {"outcome": "FAITHFUL", "lead_in": ""},
            "NothingLeftReading": {"verdict": "SOMETHING_NEW"},
            "RulesOutReading": {"verdict": "STANDS"},
            "PremiseReading": {"premise": "STANDS"},
        }.get(response_model.__name__, {})
        try:
            return response_model(**data).model_dump_json()
        except Exception:
            return response_model().model_dump_json()


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--calls", default="4,8,16,32", help="calls at once, one run per value")
    ap.add_argument("--turns", type=int, default=10, help="turns per call")
    ap.add_argument("--deadline", type=float, default=45.0, help="seconds a turn may take before it counts as HUNG")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()

    def http(method, path, body=None, timeout=None):
        req = urllib.request.Request(f"http://127.0.0.1:{args.port}{path}", method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"content-type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())

    def one_call(i, out):
        try:
            sid = http("POST", "/calls", {"rep_id": "os_001"}, timeout=args.deadline)["session_id"]
        except Exception as exc:
            out.append((None, f"start: {type(exc).__name__}"))
            return
        node = "greet_ready"
        for t in range(args.turns):
            reply = REPLY.get(node, "Nothing more on that for now.") + f" (visit {i}.{t})"   # unique: no reading is shared
            t0 = time.perf_counter()
            try:
                r = http("POST", f"/calls/{sid}/turn", {"utterance": reply}, timeout=args.deadline)
            except Exception as exc:
                out.append((None, f"{type(exc).__name__} at {node}"))
                return
            out.append((time.perf_counter() - t0, ""))
            node = (r.get("debrief") or {}).get("node") or node
            if r.get("closed"):
                return

    import uvicorn

    from callbot.apps import api
    from callbot.config import Settings

    api.app.state.settings_override = Settings(
        large_provider="mock", small_provider="mock", extractor_provider="mock", classifier_provider="mock",
        incall_provider="mock", memory_provider="mock", matcher_impl="lexical", incall_reasoning_enabled=False,
        rolling_extraction_enabled=False, working_set_loader="jnj", warm_on_startup=False, debrief_warm_up=False,
        snapshot_path=os.path.join(tempfile.gettempdir(), "callbot_load_check_snap.json"), dialogue_core="debrief",
    )
    server = uvicorn.Server(uvicorn.Config(api.app, host="127.0.0.1", port=args.port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        try:
            http("GET", "/health", timeout=2)
            break
        except Exception:
            time.sleep(0.2)
    comp = api.app.state.debrief.comprehender
    comp._llm = comp._speaker = comp._memory = SlowFake()     # the real core, pools and readings; only the model is fake
    comp._path, comp._cache = None, {}
    print(f"reading pool {comp._pool._max_workers} workers | guesses ahead {comp._ahead._max_workers} workers"
          f" | hear-ahead {api.app.state.debrief.hear_ahead} | deadline {args.deadline:.0f} s per turn", flush=True)

    hung_any = False
    for n in [int(x) for x in args.calls.split(",")]:
        out: list = []
        threads = [threading.Thread(target=one_call, args=(i, out), daemon=True) for i in range(n)]
        t0 = time.perf_counter()
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=args.deadline * (args.turns + 2))
        ok = sorted(t for t, err in out if err == "")
        hung = [err for t, err in out if err]
        pct = lambda q: ok[min(len(ok) - 1, int(len(ok) * q))] if ok else float("nan")  # noqa: E731
        print(f"{n:3} calls at once | turns {len(ok):4} ok, {len(hung):3} HUNG | turn p50 {pct(.5):5.1f} s"
              f"  p90 {pct(.9):5.1f} s  max {(ok[-1] if ok else float('nan')):5.1f} s | {time.perf_counter() - t0:4.0f} s",
              flush=True)
        if hung:
            hung_any = True
            print(f"      first: {hung[0]} - a stuck pool cannot be measured again in this process", flush=True)
            break
    sys.stdout.flush()
    os._exit(1 if hung_any else 0)                        # a stuck pool would otherwise keep the process alive


if __name__ == "__main__":
    main()
