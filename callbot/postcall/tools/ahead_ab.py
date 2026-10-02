"""Does reading AHEAD change what the bot says? It must not: `DEBRIEF_HEAR_AHEAD` (the guess at the start of a turn and
the re-aim after the first wave) only starts, earlier, readings the decision would make anyway. This checks exactly that.

    Run A  hear-ahead OFF. Every reading it makes stays in the comprehender's in-memory cache.
    Run B  hear-ahead 2 + the re-aim, the SAME comprehender and cache, a fresh store, the same wording seeds.
    PASS   every bot line, every decision, the record (taken / not applicable / said back) and what is written at the end
           are IDENTICAL, and B's turns needed NO reading that A had not made. The guesses' own extra readings are what
           reading ahead costs, in tokens.

    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.postcall.tools.ahead_ab

Real models from .env (about 500 readings); the calls are the latency profile's (`postcall/tools/latency_profile`). Generated speech
(reflect / summarise) does not go through the reading cache, so it is kept per input and reused by run B.
2026-09-21, gpt-5.4-mini: 64 steps identical, 0 readings B needed that A had not made, 45 extra readings by the guesses.
"""

from __future__ import annotations

import contextvars
import random
import sys
import time

from callbot.postcall import comprehend

_GUESS = contextvars.ContextVar("guess", default=False)
_COUNT = {"A": 0, "B_turn": 0, "B_guess": 0}
_PHASE = {"now": "A"}


def _instrument() -> None:
    real_call_model = comprehend.Comprehender._call_model

    def counted(self, key, system, user, model, llm):
        _COUNT["A" if _PHASE["now"] == "A" else ("B_guess" if _GUESS.get() else "B_turn")] += 1
        return real_call_model(self, key, system, user, model, llm)
    comprehend.Comprehender._call_model = counted

    real_quiet = comprehend.Comprehender._hear_quietly

    def quiet(self, *a, **k):
        _GUESS.set(True)
        return real_quiet(self, *a, **k)
    comprehend.Comprehender._hear_quietly = quiet

    real_submit = comprehend.ThreadPoolExecutor.submit

    def submit(self, fn, *a, **k):                   # work runs in its submitter's context: a guess's readings are marked
        return real_submit(self, contextvars.copy_context().run, fn, *a, **k)
    comprehend.ThreadPoolExecutor.submit = submit

    memo: dict = {}
    for name in ("reflect", "summarise"):
        real = getattr(comprehend.Comprehender, name)

        def wrap(real=real, name=name):
            def kept(self, *a):
                if (name, a) not in memo:
                    memo[(name, a)] = real(self, *a)
                return memo[(name, a)]
            return kept
        setattr(comprehend.Comprehender, name, wrap())


def _run(rt, st, ahead: int) -> list:
    from callbot.postcall.tools.latency_profile import _calls
    from callbot.container import build_system
    from callbot.postcall.service import DebriefCall

    rt.hear_ahead = ahead
    store, _r, _ = build_system(st).warmer.get("os_001")      # a fresh store: nothing remembered from the other run
    trace = []
    for i, (label, answers) in enumerate(_calls(["domain", "visits"])):
        call = DebriefCall(rt, f"ab{i}", "os_001", "hcp_uro_fulton", store)
        call.engine._rng = random.Random(i)                     # the same wording choices in both runs
        trace.append((label, "open", str(call.open()), ""))
        node, used = "greet_ready", {}
        for _ in range(32):
            pool = answers.get(node) or (["Yes, ready."] if node == "greet_ready" else ["Nothing more on that."])
            reply = pool[min(used.get(node, 0), len(pool) - 1)]
            used[node] = used.get(node, 0) + 1
            out = call.turn(reply)
            r = call.engine.record
            trace.append((label, node, out["reply"], f'-> {out["debrief"]["node"]} | taken {sorted(r.taken)}'
                          f' | n/a {sorted(r.not_applicable)} | said back {len(r.said_back)}'))
            if out.get("closed"):
                break
            node = out["debrief"]["node"] or node
        time.sleep(1.5)                                         # between-turn work (recap restatements) finishes
        written = call.end()
        trace.append((label, "end", "", str(written.get("written"))))
    return trace


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    _instrument()
    from callbot.config import Settings
    from callbot.container import build_system
    from callbot.core.comprehend import FAILURES
    from callbot.postcall.service import DebriefRuntime

    st = Settings()
    rt = DebriefRuntime(st, tree_path=st.debrief_tree_path, compliance=build_system(st).compliance)
    a = _run(rt, st, 0)
    _PHASE["now"] = "B"
    b = _run(rt, st, 2)
    same = len(a) == len(b) and all(x == y for x, y in zip(a, b))
    print(f"models: classifier {st.model_for('classifier')} | memory {st.model_for('memory')} | small {st.model_for('small')}")
    print(f"run A (hear-ahead off): {len(a)} steps, {_COUNT['A']} readings")
    print(f"run B (hear-ahead 2 + re-aim): {len(b)} steps | readings B's turns needed that A had not made: {_COUNT['B_turn']}"
          f" | extra readings made by the guesses: {_COUNT['B_guess']}")
    if FAILURES["n"]:
        print(f"*** INVALID RUN: {FAILURES['n']} of {FAILURES['calls']} model calls failed ({FAILURES['first']}) ***")
    print(f"IDENTICAL lines, decisions, record and write-back: {same}")
    for x, y in [(x, y) for x, y in zip(a, b) if x != y][:6]:
        print("\n  A:", x, "\n  B:", y)
    return 0 if same and _COUNT["B_turn"] == 0 and not FAILURES["n"] else 1


if __name__ == "__main__":
    sys.exit(main())
