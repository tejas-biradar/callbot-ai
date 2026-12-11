"""Text-mode conversation harness (§8.12).

Run::

    python -m callbot.legacy.tools.cli [--hcp <hcp_id>]

The harness loads settings, builds the system, starts a call for rep1 against
the chosen HCP, then alternates reading typed rep input and printing the bot's
responses.  Type ``quit``, ``exit``, or an empty line to end the call.
"""

from __future__ import annotations

import argparse
import sys


def main() -> None:
    parser = argparse.ArgumentParser(description="CallBot text-mode harness")
    parser.add_argument(
        "--hcp",
        default="hcp_sharma",
        help="HCP id to call (default: hcp_sharma)",
    )
    args = parser.parse_args()

    # Lazy import so container.py can be added independently.
    from callbot.config import load_settings
    from callbot.container import build_system  # type: ignore[import]

    settings = load_settings()
    system = build_system(settings)

    sm = system.session_manager
    store = system.store

    # Resolve rep and HCP objects.
    rep_id = "rep1"
    hcp_id: str = args.hcp

    rep_list = store.hcps_for_rep(rep_id)
    hcp = next((h for h in rep_list if h.id == hcp_id), None)
    if hcp is None:
        print(f"[ERROR] HCP '{hcp_id}' not found in rep1's panel.", file=sys.stderr)
        sys.exit(1)

    print(f"\n=== CallBot — rep: rep1  HCP: {hcp.name} ({hcp_id}) ===")
    print("Type your visit notes. Enter 'quit', 'exit', or blank line to end the call.\n")

    session = sm.start_call(rep_id, hcp_id)

    while True:
        try:
            rep_input = input("REP> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break

        if not rep_input or rep_input.lower() in {"quit", "exit"}:
            break

        bot_reply = sm.handle_turn(session, rep_input)
        print(f"BOT> {bot_reply}\n")

        # If session reached wrap-up the manager may set status.
        if getattr(session, "status", "active") not in {"active"}:
            break

    print("\n[Ending call — running writeback…]")
    interaction = sm.end_call(session)

    # Print a short summary.
    print("\n--- Call Summary ---")
    print(f"  Interaction id : {interaction.id}")
    print(f"  HCP            : {hcp.name}")
    print(f"  Date           : {interaction.date}")
    print(f"  Products       : {', '.join(interaction.products_discussed) or '(none recorded)'}")
    print(f"  Sentiment      : {interaction.sentiment}")
    print(f"  AE flag        : {interaction.adverse_event_flag}")
    if interaction.commitments:
        print(f"  Commitments    : {'; '.join(interaction.commitments)}")
    if interaction.objections:
        print(f"  Objections     : {'; '.join(interaction.objections)}")
    print(f"  Key points     : {interaction.key_points or '(none)'}")

    # Fresh agenda cached for next visit.
    cached = store.get_cached_agenda(hcp_id)
    print(f"\n  Fresh agenda cached: {len(cached)} item(s) for next visit.")

    snapshot_path = settings.snapshot_path
    print(f"  Snapshot saved : {snapshot_path}")
    print("---\n")


if __name__ == "__main__":
    main()
