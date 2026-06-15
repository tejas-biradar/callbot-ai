"""OpenTelemetry telemetry sink — exports per-turn metrics to an OTel pipeline.

Production observability: rather than only aggregating turns in memory, this sink
emits standard OpenTelemetry metrics (a turn counter + a latency histogram) to the
globally-configured meter provider, so latency/throughput land in whatever backend
the deployment wires up (Prometheus, OTLP collector, vendor APM) via the normal
OTel SDK/env configuration — no app code change.

It SUBCLASSES `InMemoryTelemetrySink`, so `report()` keeps working exactly as before
(the QA suite / API summary still get their aggregates); OTel export is additive.

`opentelemetry` is an optional dependency (the `otel` extra), imported lazily in
`__init__` — importing this module never requires the package, but selecting
`telemetry_impl=otel` without it raises a clear ImportError at construction.

Cardinality note: only low-cardinality attributes are attached (e.g. whether the
turn hit the agenda). The high-cardinality ``session_id`` stays out of metric
labels — it remains available via the in-memory per-call report and logs/traces.
"""

from __future__ import annotations

from callbot.interfaces import TelemetrySink  # noqa: F401  (documents the contract)
from callbot.models import TurnTelemetry
from callbot.registry import register
from callbot.telemetry import InMemoryTelemetrySink, _DEFAULT_UNMATCHED_THRESHOLD


@register("otel", TelemetrySink)
class OpenTelemetryTelemetrySink(InMemoryTelemetrySink):
    """In-memory aggregation (inherited) + OpenTelemetry metric export."""

    def __init__(self, unmatched_threshold: float = _DEFAULT_UNMATCHED_THRESHOLD) -> None:
        super().__init__(unmatched_threshold)
        from opentelemetry import metrics  # lazy: optional `otel` extra

        meter = metrics.get_meter("callbot")
        self._turn_counter = meter.create_counter(
            "callbot.turns",
            unit="1",
            description="Count of processed conversation turns",
        )
        self._latency_hist = meter.create_histogram(
            "callbot.turn.latency",
            unit="ms",
            description="Fast-path turn latency (process_turn + phrase)",
        )

    def record_turn(self, telemetry: TurnTelemetry) -> None:
        super().record_turn(telemetry)  # keep in-memory aggregates for report()
        attrs = {
            "agenda_hit": telemetry.matched_agenda_id is not None,
            "slot_hit": telemetry.matched_slot is not None,
            "unmatched": telemetry.top_match_score < self._unmatched_threshold,
        }
        self._turn_counter.add(1, attrs)
        if telemetry.latency_ms > 0:
            self._latency_hist.record(telemetry.latency_ms, attrs)
