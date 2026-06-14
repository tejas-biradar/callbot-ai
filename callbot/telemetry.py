"""In-memory telemetry sink — records TurnTelemetry and exposes aggregated reports (§8.11)."""

from __future__ import annotations

from typing import Any

from callbot.interfaces import TelemetrySink
from callbot.models import TurnTelemetry
from callbot.registry import register

# Score below this threshold is considered "unmatched content" (divergent utterance).
_DEFAULT_UNMATCHED_THRESHOLD = 0.35


def latency_stats(values: list[float]) -> dict[str, float]:
    """Compute latency statistics over a list of millisecond values.

    Pure function — no side effects.  Returns a dict with keys:
    ``count``, ``mean``, ``p50``, ``p95``, ``p99``, ``max``.
    All values are floats; returns zeros when the list is empty.
    """
    if not values:
        return {"count": 0, "mean": 0.0, "p50": 0.0, "p95": 0.0, "p99": 0.0, "max": 0.0}

    sorted_vals = sorted(values)
    n = len(sorted_vals)

    def _percentile(p: float) -> float:
        # Nearest-rank method (inclusive).
        if n == 1:
            return sorted_vals[0]
        idx = (p / 100.0) * (n - 1)
        lo = int(idx)
        hi = min(lo + 1, n - 1)
        frac = idx - lo
        return sorted_vals[lo] + frac * (sorted_vals[hi] - sorted_vals[lo])

    return {
        "count": float(n),
        "mean": sum(sorted_vals) / n,
        "p50": _percentile(50),
        "p95": _percentile(95),
        "p99": _percentile(99),
        "max": sorted_vals[-1],
    }


@register("memory", TelemetrySink)
class InMemoryTelemetrySink(TelemetrySink):
    """Stores all TurnTelemetry in memory and computes aggregated reports.

    Thread-safety: not guaranteed — this is a v1 single-process implementation.
    """

    def __init__(self, unmatched_threshold: float = _DEFAULT_UNMATCHED_THRESHOLD) -> None:
        self._turns: list[TurnTelemetry] = []
        self._unmatched_threshold = unmatched_threshold

    # ------------------------------------------------------------------
    # TelemetrySink interface
    # ------------------------------------------------------------------

    def record_turn(self, telemetry: TurnTelemetry) -> None:
        self._turns.append(telemetry)

    def report(self) -> dict[str, Any]:
        turns = self._turns
        if not turns:
            return {
                "total_turns": 0,
                "agenda_coverage": 0.0,
                "unmatched_fraction": 0.0,
                "required_slot_turns": 0,
                "latency": latency_stats([]),
                "per_call": {},
            }

        # ---- aggregate across all recorded turns ----------------------
        total = len(turns)
        agenda_hits = sum(1 for t in turns if t.matched_agenda_id is not None)
        unmatched = sum(1 for t in turns if t.top_match_score < self._unmatched_threshold)
        slot_turns = sum(1 for t in turns if t.matched_slot is not None)
        latencies = [t.latency_ms for t in turns if t.latency_ms > 0]

        # ---- per-call breakdown ---------------------------------------
        per_call: dict[str, dict[str, Any]] = {}
        for t in turns:
            sid = t.session_id
            if sid not in per_call:
                per_call[sid] = {
                    "turns": 0,
                    "agenda_hits": 0,
                    "unmatched": 0,
                    "slot_turns": 0,
                    "latencies": [],
                }
            entry = per_call[sid]
            entry["turns"] += 1
            if t.matched_agenda_id is not None:
                entry["agenda_hits"] += 1
            if t.top_match_score < self._unmatched_threshold:
                entry["unmatched"] += 1
            if t.matched_slot is not None:
                entry["slot_turns"] += 1
            if t.latency_ms > 0:
                entry["latencies"].append(t.latency_ms)

        per_call_summary: dict[str, dict[str, Any]] = {}
        for sid, entry in per_call.items():
            n = entry["turns"]
            per_call_summary[sid] = {
                "turns": n,
                "agenda_coverage": entry["agenda_hits"] / n if n else 0.0,
                "unmatched_fraction": entry["unmatched"] / n if n else 0.0,
                "required_slot_turns": entry["slot_turns"],
                "latency": latency_stats(entry["latencies"]),
            }

        return {
            "total_turns": total,
            "agenda_coverage": agenda_hits / total,
            "unmatched_fraction": unmatched / total,
            "required_slot_turns": slot_turns,
            "latency": latency_stats(latencies),
            "per_call": per_call_summary,
        }
