"""Live demo: the bot REMEMBERS the conversation. The rep logs a few things, then asks
the bot to recall/summarize what was discussed — overall and about a specific topic. The
bot answers from the graph/structured memory, not from a script.

    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.legacy.tools.recall_demo
"""

from __future__ import annotations

import sys
import time

from fastapi.testclient import TestClient

from callbot.config import Settings


def _say(c, sid, utt):
    r = c.post(f"/calls/{sid}/turn", json={"utterance": utt}).json()
    tag = "  ⟵ RECAP (from memory)" if r["kind"] == "RECAP" else ""
    print(f"\nREP  {utt}")
    print(f"BOT  [{r['kind']}]{tag}\n     {r['reply']}")
    return r


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    import callbot.apps.api as api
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
        print("=" * 78)

        # The rep logs the visit
        _say(c, sid, "Hi, just wrapped up with the doctor.")
        _say(c, sid, "We talked about Darzalex and I left 6 samples.")
        _say(c, sid, "Pharmacy flagged a J3590 unclassified-drug billing denial on the Darzalex claim.")
        _say(c, sid, "I'll send the comparison dossier next week.")

        # let the background lane fold products/samples/commitments into memory
        print("\n   …(giving the background lane a moment to capture the structured log)…")
        time.sleep(6)

        # Now the rep asks the bot to recall what was discussed
        _say(c, sid, "Actually, remind me — what have I covered so far?")
        # …and to recall a SPECIFIC topic
        _say(c, sid, "And what did I say about the billing issue?")

        print("\n" + "-" * 78)
        g = c.get(f"/calls/{sid}/graph").json()
        print("MEMORY (what the bot is holding):")
        print("  in-call issues captured:", [b["text"] for b in g["in_call_barriers"]])
        print("  open commitments:", [x["text"] for x in g["open_commitments"]])
        print("=" * 78)


if __name__ == "__main__":
    main()
