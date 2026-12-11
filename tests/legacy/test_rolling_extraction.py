"""Integration: rolling background extraction (§10) — keeps slot_state and the agenda
thread authoritative DURING the call, off the critical latency path.

Runs offline (mock provider). Uses a stub extractor so the assertions are deterministic
(independent of the mock LLM's output) and drives the background executor explicitly via
the future so there is no timing flakiness.
"""

from __future__ import annotations

from callbot.config import Settings
from callbot.container import build_system
from callbot.models import Interaction, Sample, Sentiment, SlotSchema

REP = "rep1"
HCP = "hcp_sharma"


class _StubExtractor:
    """Returns a fixed Interaction so we can assert the merge precisely."""

    def __init__(self) -> None:
        self.calls = 0

    def extract(self, transcript_text, hcp_id, rep_id, schema):  # noqa: D401
        self.calls += 1
        return Interaction(
            id="rolling-1",
            hcp_id=hcp_id,
            rep_id=rep_id,
            products_discussed=["Therapy A"],
            samples=[Sample(product_id="Therapy A", qty=2)],
            commitments=["follow up next week"],
            adverse_event_flag=True,           # NOT present in the driven utterances
            sentiment=Sentiment.positive,
        )


def _system(tmp_path):
    settings = Settings(
        large_provider="mock",
        small_provider="mock",
        extractor_provider="mock",
        matcher_impl="lexical",
        incall_reasoning_enabled=False,
        rolling_extraction_enabled=True,
        rolling_extraction_every_n=2,
        working_set_loader="seed",
        warm_on_startup=True,
        warm_reps=REP,
        fixtures_dir="fixtures",
        snapshot_path=str(tmp_path / "snap.json"),
    )
    return build_system(settings)


def test_rolling_extraction_refreshes_slots_and_agenda(tmp_path):
    s = _system(tmp_path)
    sm = s.session_manager
    stub = _StubExtractor()
    sm._extractor = stub  # inject deterministic extractor

    sess = sm.start_call(REP, HCP)

    # Two neutral turns that do NOT mention an adverse event — so the fast path
    # leaves adverse_event_flag unfilled. every_n=2 → a rolling extract is scheduled.
    sm.handle_turn(sess, "Hi, just finished the visit.")
    assert not sess.slot_state.filled.get("adverse_event_flag"), "no AE from utterances yet"
    sm.handle_turn(sess, "We went over the materials together.")

    # A background extraction must have been scheduled at turn 2 (off the latency path).
    fut = sm._extract_futures.get(sess.id)
    assert fut is not None, "rolling extraction should be scheduled at N=2 turns"
    fut.result(timeout=5)  # let the background job finish (test-only blocking wait)
    assert stub.calls == 1, "extractor ran exactly once in the background"

    # Consume happens at the start of the NEXT turn (non-blocking in production).
    sm._consume_rolling_extraction(sess)

    # The authoritative extraction is folded into the session...
    assert sess.rolling_interaction is not None
    assert sess.rolling_interaction.id == "rolling-1"
    # ...marking slots the fast path missed (AE) and the ones it found.
    assert sess.slot_state.filled.get("adverse_event_flag") is True, \
        "rolling extraction filled the AE slot the fast path missed"
    assert sess.slot_state.filled.get("products_discussed")
    assert sess.slot_state.filled.get("commitments_next_steps")
    assert sess.slot_state.values.get("products_discussed") == ["Therapy A"]

    # Agenda thread refreshed: every item whose target slot is now filled is covered,
    # so the policy won't re-ask it.
    for item in sess.agenda:
        if sess.slot_state.filled.get(item.target_slot, False):
            assert item.id in sess.covered_agenda_ids


def test_rolling_extraction_off_by_default(tmp_path):
    """With the feature disabled, no executor/extraction work is scheduled."""
    settings = Settings(
        large_provider="mock", small_provider="mock", extractor_provider="mock",
        matcher_impl="lexical", incall_reasoning_enabled=False,
        rolling_extraction_enabled=False,
        working_set_loader="seed", warm_on_startup=True, warm_reps=REP,
        fixtures_dir="fixtures", snapshot_path=str(tmp_path / "snap.json"),
    )
    s = build_system(settings)
    sm = s.session_manager
    sess = sm.start_call(REP, HCP)
    for utt in ("Hi, just finished.", "We discussed the product.", "I left 2 samples."):
        sm.handle_turn(sess, utt)
    assert sm._extract_futures.get(sess.id) is None, "no rolling extraction when disabled"
    assert sess.rolling_interaction is None
