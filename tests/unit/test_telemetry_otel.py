"""Tests for the OpenTelemetry telemetry sink (telemetry_otel.py).

`opentelemetry` is an optional dependency; these tests cover registration and the
lazy-import contract without requiring the package. When it IS installed, we also
verify the sink records and still produces an in-memory report.
"""

from __future__ import annotations

import importlib.util

import pytest

from callbot import registry
from callbot.interfaces import TelemetrySink
from callbot.telemetry import InMemoryTelemetrySink
from callbot.telemetry_otel import OpenTelemetryTelemetrySink

_HAS_OTEL = importlib.util.find_spec("opentelemetry") is not None


def test_registered_under_otel():
    assert "otel" in registry.available(TelemetrySink)
    assert registry.get(TelemetrySink, "otel") is OpenTelemetryTelemetrySink


def test_is_a_telemetry_sink_and_inmemory_subclass():
    # Subclassing InMemoryTelemetrySink is what keeps report() working.
    assert issubclass(OpenTelemetryTelemetrySink, InMemoryTelemetrySink)


@pytest.mark.skipif(_HAS_OTEL, reason="opentelemetry installed; import won't fail")
def test_construction_raises_without_package():
    with pytest.raises(ImportError):
        OpenTelemetryTelemetrySink()


@pytest.mark.skipif(not _HAS_OTEL, reason="requires the `otel` extra")
def test_records_and_reports_when_available():
    from callbot.models import TurnTelemetry

    sink = OpenTelemetryTelemetrySink()
    sink.record_turn(TurnTelemetry(session_id="s1", turn_index=0,
                                   top_match_score=0.9, latency_ms=12.0))
    assert sink.report()["total_turns"] == 1
