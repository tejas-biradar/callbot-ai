"""Integration (mock): the call forensics flight-recorder — per-turn records, rep
feedback, and the post-mortem (latency, kind mix, coverage gaps, feedback)."""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from callbot.config import Settings  # noqa: E402
import callbot.apps.api as api  # noqa: E402


def _client(tmp_path):
    api.app.state.settings_override = Settings(
        large_provider="mock", small_provider="mock", extractor_provider="mock",
        classifier_provider="mock", incall_provider="mock", matcher_impl="lexical",
        incall_reasoning_enabled=False, rolling_extraction_enabled=True,
        rolling_extraction_every_n=2, working_set_loader="seed", warm_on_startup=True,
        warm_reps="rep1", snapshot_path=str(tmp_path / "snap.json"),
    )
    api.app.state.forensics_dir = str(tmp_path / "forensics")  # don't pollute the repo dir
    return TestClient(api.app)


def test_forensics_postmortem_and_feedback(tmp_path):
    with _client(tmp_path) as c:
        sid = c.post("/calls", json={"rep_id": "rep1"}).json()["session_id"]
        for utt in ["Hi, just wrapped up.", "We discussed the therapy.",
                    "I left 6 samples.", "A patient had a rash after the dose."]:
            c.post(f"/calls/{sid}/turn", json={"utterance": utt})

        # rep feedback (reward signal): thumbs-up on turn 2, thumbs-down on the call
        assert c.post(f"/calls/{sid}/feedback", json={"rating": 1, "turn_index": 2}).status_code == 200
        assert c.post(f"/calls/{sid}/feedback", json={"rating": -1, "note": "missed AE detail"}).status_code == 200

        pm = c.get(f"/calls/{sid}/postmortem").json()
        assert pm["turns"] == 4
        assert "kinds" in pm and sum(pm["kinds"].values()) == 4
        assert "latency_ms" in pm and "full" in pm["latency_ms"]
        assert "coverage" in pm and "gaps" in pm["coverage"]
        assert pm["feedback"]["call"] == -1
        assert pm["feedback"]["turn_feedback_count"] == 1

        # end -> post-mortem embedded + JSONL persisted
        end = c.post(f"/calls/{sid}/end").json()
        assert end["postmortem"]["turns"] == 4
        assert end["forensics_path"] and end["forensics_path"].endswith(".jsonl")


def test_postmortem_unknown_session(tmp_path):
    with _client(tmp_path) as c:
        assert c.get("/calls/nope/postmortem").status_code == 404
        assert c.post("/calls/nope/feedback", json={"rating": 1}).status_code == 404
