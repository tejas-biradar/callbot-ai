"""Integration: the FastAPI surface end-to-end on the offline mock provider.

Validates the HTTP contract and that a call flows start -> turns -> end with AE routing,
rolling extraction, slot capture, and a final extracted Interaction. No network.
"""

from __future__ import annotations

import json

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from callbot.config import Settings  # noqa: E402
import callbot.apps.api as api  # noqa: E402


def _client(tmp_path):
    api.app.state.settings_override = Settings(
        large_provider="mock", small_provider="mock", extractor_provider="mock",
        classifier_provider="mock", incall_provider="mock",
        matcher_impl="lexical", incall_reasoning_enabled=False,
        rolling_extraction_enabled=True, rolling_extraction_every_n=2,
        working_set_loader="seed", warm_on_startup=True, warm_reps="rep1",
        snapshot_path=str(tmp_path / "snap.json"),
    )
    return TestClient(api.app)


def test_api_end_to_end(tmp_path):
    with _client(tmp_path) as c:
        # health
        h = c.get("/health").json()
        assert h["status"] == "ok"
        assert "phrasing" in h["models"]

        # start
        st = c.post("/calls", json={"rep_id": "rep1"}).json()
        sid = st["session_id"]
        assert sid and st["hcp_id"]
        assert isinstance(st["agenda"], list)

        # turns: brand, samples, adverse event, commitment
        script = [
            "Hi, just wrapped up the visit.",
            "We talked about the therapy.",
            "I left 6 samples.",
            "A patient had a rash after the dose.",
            "I'll follow up next week.",
        ]
        ae_seen = False
        for utt in script:
            r = c.post(f"/calls/{sid}/turn", json={"utterance": utt}).json()
            assert r["kind"]
            assert isinstance(r["reply"], str)
            assert "first_token_ms" in r and "full_ms" in r
            # the tree fields nbq annotates from: answers recorded unasked / banked for later
            assert isinstance(r["qg_volunteered"], list) and isinstance(r["qg_known"], dict)
            assert isinstance(r["confirmed"], str)
            ae_seen = ae_seen or r["ae_routed"]
        assert ae_seen, "the rash turn should have routed an adverse event"

        # state reflects captured slots (+1 for the bot's opening line — bot initiates)
        g = c.get(f"/calls/{sid}").json()
        assert len(g["turns"]) == 2 * len(script) + 1
        assert "samples" in g["slots_filled"]
        assert "adverse_event_flag" in g["slots_filled"]

        # end -> structured interaction
        e = c.post(f"/calls/{sid}/end").json()
        inter = e["interaction"]
        assert "products_discussed" in inter and "samples" in inter
        assert inter["adverse_event_flag"] is True
        assert e["ae_events_routed_total"] >= 1

        # session is gone after end
        assert c.get(f"/calls/{sid}").status_code == 404


def test_api_turn_stream_sse(tmp_path):
    with _client(tmp_path) as c:
        sid = c.post("/calls", json={"rep_id": "rep1"}).json()["session_id"]
        r = c.post(f"/calls/{sid}/turn/stream",
                   json={"utterance": "We talked about the therapy and I left 6 samples."})
        assert r.status_code == 200
        assert "text/event-stream" in r.headers["content-type"]
        body = r.text
        assert "event: meta" in body and "event: done" in body

        done = None
        for block in body.split("\n\n"):
            if block.startswith("event: done"):
                data = [ln for ln in block.splitlines() if ln.startswith("data: ")][0][6:]
                done = json.loads(data)
        assert done is not None
        for k in ("reply", "kind", "first_token_ms", "full_ms", "slots_filled"):
            assert k in done

        g = c.get(f"/calls/{sid}").json()  # state advanced by the streamed turn
        assert len(g["turns"]) == 3  # bot greeting + rep + bot reply (bot initiates)


def test_api_unknown_session(tmp_path):
    with _client(tmp_path) as c:
        assert c.post("/calls/nope/turn", json={"utterance": "hi"}).status_code == 404
        assert c.get("/calls/nope").status_code == 404


def test_unknown_rep_is_404_everywhere(tmp_path):
    """A mistyped rep id must not start a call as someone else."""
    with _client(tmp_path) as c:
        assert c.get("/reps/no_such_rep/hcps").status_code == 404
        r = c.post("/calls", json={"rep_id": "no_such_rep"})
        assert r.status_code == 404, r.text
        assert c.post("/calls", json={"rep_id": "rep1"}).status_code == 200
