"""Unit tests for callbot.telemetry — latency_stats and InMemoryTelemetrySink."""

from __future__ import annotations

import pytest

from callbot.telemetry import InMemoryTelemetrySink, latency_stats
from callbot.models import TurnTelemetry


# ---------------------------------------------------------------------------
# latency_stats — pure function tests
# ---------------------------------------------------------------------------


class TestLatencyStats:
    def test_empty_list_returns_zeros(self) -> None:
        result = latency_stats([])
        assert result["count"] == 0
        assert result["mean"] == 0.0
        assert result["p50"] == 0.0
        assert result["p95"] == 0.0
        assert result["p99"] == 0.0
        assert result["max"] == 0.0

    def test_single_value(self) -> None:
        result = latency_stats([42.0])
        assert result["count"] == 1
        assert result["mean"] == pytest.approx(42.0)
        assert result["p50"] == pytest.approx(42.0)
        assert result["p95"] == pytest.approx(42.0)
        assert result["p99"] == pytest.approx(42.0)
        assert result["max"] == pytest.approx(42.0)

    def test_known_list_percentiles(self) -> None:
        # 100 values: 1, 2, ..., 100
        values = [float(i) for i in range(1, 101)]
        result = latency_stats(values)

        assert result["count"] == pytest.approx(100)
        assert result["mean"] == pytest.approx(50.5)
        # p50 of 1..100: midpoint between index 49 (val=50) and 50 (val=51) → 50.5
        assert result["p50"] == pytest.approx(50.5)
        # p95 index = 0.95 * 99 = 94.05 → interp between idx 94 (95) and 95 (96)
        assert result["p95"] == pytest.approx(95.05, rel=1e-3)
        # p99 index = 0.99 * 99 = 98.01 → interp between idx 98 (99) and 99 (100)
        assert result["p99"] == pytest.approx(99.01, rel=1e-3)
        assert result["max"] == pytest.approx(100.0)

    def test_two_values_percentiles(self) -> None:
        # [10, 20] — p50 should be midpoint
        result = latency_stats([10.0, 20.0])
        assert result["p50"] == pytest.approx(15.0)
        assert result["max"] == pytest.approx(20.0)

    def test_unsorted_input_handled(self) -> None:
        values = [5.0, 1.0, 3.0, 2.0, 4.0]
        result = latency_stats(values)
        assert result["max"] == pytest.approx(5.0)
        assert result["mean"] == pytest.approx(3.0)

    def test_returns_all_required_keys(self) -> None:
        result = latency_stats([1.0, 2.0, 3.0])
        for key in ("count", "mean", "p50", "p95", "p99", "max"):
            assert key in result, f"Missing key: {key}"


# ---------------------------------------------------------------------------
# InMemoryTelemetrySink tests
# ---------------------------------------------------------------------------


def _make_turn(
    session_id: str = "s1",
    turn_index: int = 0,
    top_match_score: float = 0.8,
    matched_slot: str | None = "products_discussed",
    matched_agenda_id: str | None = "ag_001",
    latency_ms: float = 50.0,
) -> TurnTelemetry:
    return TurnTelemetry(
        session_id=session_id,
        turn_index=turn_index,
        top_match_score=top_match_score,
        matched_slot=matched_slot,
        matched_agenda_id=matched_agenda_id,
        latency_ms=latency_ms,
    )


class TestInMemoryTelemetrySink:
    def test_empty_report_shape(self) -> None:
        sink = InMemoryTelemetrySink()
        report = sink.report()
        assert "total_turns" in report
        assert "agenda_coverage" in report
        assert "unmatched_fraction" in report
        assert "required_slot_turns" in report
        assert "latency" in report
        assert "per_call" in report
        assert report["total_turns"] == 0

    def test_record_and_count(self) -> None:
        sink = InMemoryTelemetrySink()
        sink.record_turn(_make_turn(turn_index=0))
        sink.record_turn(_make_turn(turn_index=1))
        report = sink.report()
        assert report["total_turns"] == 2

    def test_agenda_coverage_all_matched(self) -> None:
        sink = InMemoryTelemetrySink()
        # All turns have a matched_agenda_id
        for i in range(5):
            sink.record_turn(_make_turn(turn_index=i, matched_agenda_id="ag_001"))
        assert sink.report()["agenda_coverage"] == pytest.approx(1.0)

    def test_agenda_coverage_none_matched(self) -> None:
        sink = InMemoryTelemetrySink()
        for i in range(4):
            sink.record_turn(_make_turn(turn_index=i, matched_agenda_id=None))
        assert sink.report()["agenda_coverage"] == pytest.approx(0.0)

    def test_unmatched_fraction(self) -> None:
        # threshold = 0.35 (default)
        sink = InMemoryTelemetrySink()
        # 2 turns above threshold, 2 below
        sink.record_turn(_make_turn(top_match_score=0.8, turn_index=0))
        sink.record_turn(_make_turn(top_match_score=0.9, turn_index=1))
        sink.record_turn(_make_turn(top_match_score=0.1, turn_index=2))
        sink.record_turn(_make_turn(top_match_score=0.2, turn_index=3))
        report = sink.report()
        assert report["unmatched_fraction"] == pytest.approx(0.5)

    def test_required_slot_turns(self) -> None:
        sink = InMemoryTelemetrySink()
        sink.record_turn(_make_turn(matched_slot="products_discussed", turn_index=0))
        sink.record_turn(_make_turn(matched_slot=None, turn_index=1))
        sink.record_turn(_make_turn(matched_slot="samples", turn_index=2))
        assert sink.report()["required_slot_turns"] == 2

    def test_latency_stats_in_report(self) -> None:
        sink = InMemoryTelemetrySink()
        for i, ms in enumerate([10.0, 20.0, 30.0]):
            sink.record_turn(_make_turn(turn_index=i, latency_ms=ms))
        report = sink.report()
        lat = report["latency"]
        assert lat["count"] == pytest.approx(3)
        assert lat["mean"] == pytest.approx(20.0)
        assert lat["max"] == pytest.approx(30.0)

    def test_per_call_breakdown(self) -> None:
        sink = InMemoryTelemetrySink()
        # 2 turns from session s1, 1 turn from session s2
        sink.record_turn(_make_turn(session_id="s1", turn_index=0))
        sink.record_turn(_make_turn(session_id="s1", turn_index=1))
        sink.record_turn(_make_turn(session_id="s2", turn_index=0))
        report = sink.report()
        assert "s1" in report["per_call"]
        assert "s2" in report["per_call"]
        assert report["per_call"]["s1"]["turns"] == 2
        assert report["per_call"]["s2"]["turns"] == 1

    def test_per_call_has_required_shape(self) -> None:
        sink = InMemoryTelemetrySink()
        sink.record_turn(_make_turn())
        per_call = sink.report()["per_call"]
        assert len(per_call) == 1
        entry = next(iter(per_call.values()))
        for key in ("turns", "agenda_coverage", "unmatched_fraction", "required_slot_turns", "latency"):
            assert key in entry, f"Missing per_call key: {key}"

    def test_custom_threshold(self) -> None:
        # With a higher threshold (0.7), scores of 0.5 count as unmatched.
        sink = InMemoryTelemetrySink(unmatched_threshold=0.7)
        sink.record_turn(_make_turn(top_match_score=0.5, turn_index=0))  # below 0.7
        sink.record_turn(_make_turn(top_match_score=0.8, turn_index=1))  # above 0.7
        assert sink.report()["unmatched_fraction"] == pytest.approx(0.5)
