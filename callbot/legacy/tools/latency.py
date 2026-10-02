"""Live latency test harness — measures fast-path turn latency and writeback time (§8.12).

Run::

    python -m callbot.legacy.tools.latency [--hcp <hcp_id>] [--repeats <n>]

Uses mock providers by default (no API keys required) so this measures pure
framework / fast-path overhead.  If a real provider is configured via .env the
same script exercises the real stack.
"""

from __future__ import annotations

import argparse
import time
from typing import Any


# Scripted utterances that cover all required slots so end_call writeback
# exercises the full slow-path pipeline even in mock mode.
_SCRIPTED_UTTERANCES = [
    "I left 5 samples of Cardiox with the office",
    "we talked about Cardiox and Neuroline today",
    "she was worried about the pricing compared to generics",
    "I'll send the comparison data next week",
    "overall it went really well, very receptive",
    "no side effects or adverse events were mentioned",
]


def run(
    provider_mode: str = "config",
    hcp_id: str = "hcp_sharma",
    repeats: int = 3,
) -> dict[str, Any]:
    """Run the latency benchmark and return a stats dict.

    Parameters
    ----------
    provider_mode:
        Ignored — provider selection comes from settings/env.  Present for
        forward-compatibility if a caller wants to pass it.
    hcp_id:
        The HCP to run calls against.
    repeats:
        Number of full call cycles to run (each cycle = start_call + N turns +
        end_call).
    """
    from callbot.config import load_settings
    from callbot.container import build_system  # type: ignore[import]
    from callbot.telemetry import latency_stats

    settings = load_settings()
    system = build_system(settings)
    sm = system.session_manager

    fast_path_ms: list[float] = []
    writeback_ms: list[float] = []

    for run_idx in range(repeats):
        session = sm.start_call("rep1", hcp_id)

        for utterance in _SCRIPTED_UTTERANCES:
            t0 = time.perf_counter()
            sm.handle_turn(session, utterance)
            elapsed = (time.perf_counter() - t0) * 1000.0
            fast_path_ms.append(elapsed)

        t0 = time.perf_counter()
        sm.end_call(session)
        elapsed = (time.perf_counter() - t0) * 1000.0
        writeback_ms.append(elapsed)

    turns_measured = len(fast_path_ms)

    report: dict[str, Any] = {
        "fast_path_turn_ms": latency_stats(fast_path_ms),
        "writeback_ms": latency_stats(writeback_ms),
        "providers": {
            "large": f"{settings.large_provider}/{settings.large_model_id}",
            "small": f"{settings.small_provider}/{settings.small_model_id}",
        },
        "turns_measured": turns_measured,
        "repeats": repeats,
    }

    _pretty_print(report)
    return report


def _pretty_print(report: dict[str, Any]) -> None:
    """Print a human-readable latency table."""
    print("\n" + "=" * 60)
    print("  CallBot Latency Report")
    print("=" * 60)

    providers = report.get("providers", {})
    print(f"  Large provider : {providers.get('large', 'n/a')}")
    print(f"  Small provider : {providers.get('small', 'n/a')}")
    print(f"  Repeats        : {report.get('repeats', '?')}")
    print(f"  Turns measured : {report.get('turns_measured', '?')}")
    print()

    def _fmt_stats(label: str, stats: dict[str, float]) -> None:
        print(f"  {label}:")
        print(f"    count : {int(stats.get('count', 0))}")
        print(f"    mean  : {stats.get('mean', 0.0):.1f} ms")
        print(f"    p50   : {stats.get('p50', 0.0):.1f} ms")
        print(f"    p95   : {stats.get('p95', 0.0):.1f} ms")
        print(f"    p99   : {stats.get('p99', 0.0):.1f} ms")
        print(f"    max   : {stats.get('max', 0.0):.1f} ms")
        print()

    _fmt_stats("Fast-path turn latency", report.get("fast_path_turn_ms", {}))
    _fmt_stats("Writeback (end_call) latency", report.get("writeback_ms", {}))
    print("=" * 60 + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="CallBot latency harness")
    parser.add_argument("--hcp", default="hcp_sharma", help="HCP id (default: hcp_sharma)")
    parser.add_argument(
        "--repeats", type=int, default=3, help="Number of full call cycles (default: 3)"
    )
    args = parser.parse_args()

    run(hcp_id=args.hcp, repeats=args.repeats)


if __name__ == "__main__":
    main()
