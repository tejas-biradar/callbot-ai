"""Live demo (real models) of §E1–E3: real-time graph enrichment, grounded follow-ups,
and no-repeat. Drives the HTTP API in-process; prints the conversation + graph state.

    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.legacy.tools.enrichment_demo
"""

from __future__ import annotations

import sys
import time

from fastapi.testclient import TestClient

from callbot.config import Settings


def _say(c, sid, utt):
    r = c.post(f"/calls/{sid}/turn", json={"utterance": utt}).json()
    tag = ""
    if r.get("followup"):
        tag = f"  ⟵ FOLLOW-UP (category={r.get('category')})"
    print(f"\nREP  {utt}")
    print(f"BOT  [{r['kind']}]{tag}\n     {r['reply']}")
    return r


def _show_graph(c, sid, note=""):
    g = c.get(f"/calls/{sid}/graph").json()
    ib = g["in_call_barriers"]
    print(f"   [graph{(' '+note) if note else ''}] in-call barriers captured: "
          + (str([(b['text'][:48], b['category'], 'needs_followup' if b['needs_followup'] else 'done')
                  for b in ib]) if ib else "(none yet)"))
    return g


def _wait_for_enrichment(c, sid, seconds=8.0):
    """Give the background rolling-extraction lane time to land an in-call barrier."""
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < seconds:
        g = c.get(f"/calls/{sid}/graph").json()
        if g["in_call_barriers"]:
            return True
        time.sleep(0.5)
    return False


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    import callbot.apps.api as api
    # Real models from .env; rolling on with a short period so enrichment is near-real-time.
    api.app.state.settings_override = Settings(
        working_set_loader="jnj", warm_on_startup=False,
        incall_reasoning_enabled=False,
        rolling_extraction_enabled=True, rolling_extraction_every_n=2,
    )

    from callbot.data.jnj import JnjWorkingSetLoader, build_jnj_dataset
    rep_id, hcp_id = JnjWorkingSetLoader.first_barrier_os(build_jnj_dataset())

    with TestClient(api.app) as c:
        st = c.post("/calls", json={"rep_id": rep_id, "hcp_id": hcp_id}).json()
        sid = st["session_id"]
        print("=" * 78)
        print(f"CALL  rep={rep_id}  HCP={st['hcp_id']} ({st.get('specialty')})")
        print(f"  pre-existing account barriers: {st['account_barriers']}")
        print("=" * 78)

        _say(c, sid, "Hi, just wrapped up with the doctor.")
        _say(c, sid, "We spent time on Darzalex and coverage.")
        # The rep raises a NEW medication/billing issue — nothing like it in the graph yet.
        _say(c, sid, "Pharmacy flagged a J3590 unclassified-drug billing denial on the Darzalex claim.")
        print("\n   …(rep keeps talking; background lane extracts + enriches the graph)…")
        _wait_for_enrichment(c, sid)
        _show_graph(c, sid, "after the J-code mention")

        # Neutral turns — the agent should now FOLLOW UP on the captured J-code issue (E2/E3),
        r1 = _say(c, sid, "Anyway, overall it was a good visit.")
        _show_graph(c, sid, "after follow-up")
        # …and must NOT raise the same issue again (no-repeat).
        r2 = _say(c, sid, "I left some samples too.")
        r3 = _say(c, sid, "That's about it.")

        print("\n" + "-" * 78)
        followed_up = any(r.get("followup") for r in (r1, r2, r3))
        repeats = sum(1 for r in (r1, r2, r3) if "J3590" in (r.get("reply") or "")
                      or "j-code" in (r.get("reply") or "").lower())
        print(f"VALIDATION: agent followed up on the captured J-code issue = {followed_up}")
        print(f"VALIDATION: times the J-code issue was raised after capture = {repeats} "
              f"({'OK — raised once, no repeat' if repeats <= 1 else 'REPEAT DETECTED'})")
        end = c.post(f"/calls/{sid}/end").json()
        print(f"WRITE-BACK objections logged: {end['interaction']['objections']}")
        print("=" * 78)


if __name__ == "__main__":
    main()
