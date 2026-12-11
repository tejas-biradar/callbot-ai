"""The first two turns of a call, read by the classifier: the ready-check and the opener.

    python -m callbot.legacy.tools.opener_eval                # classifier role from .env, 4 repeats
    python -m callbot.legacy.tools.opener_eval --repeats 6

What can go wrong before the tree is even reached (all found live):
  * a DECLINE of the ready-check read as a go-ahead ("Not at the moment" -> the debrief
    started; domain team, 2026-09-17) - must be end_call / decline_more
  * a terse visit opener read as off-topic ("Back from Fulton's." -> declined) - must be
    in-domain
  * an opener that names only the ACCOUNT, or the wrong doctor - must be in-domain (the
    manager then confirms the HCP by name; that part is deterministic and unit-tested)
  * a real aside must still be off-topic

Held-out phrasings are kept apart so a prompt tuned on the first batch is scored on the
second. Exits 1 on any miss.
"""

from __future__ import annotations

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor

READY = "bot: Hi Carlos—are you ready for me to capture your call notes from the visit?"
ASK_WHO = ("bot: Hi Carlos—ready to capture your call notes?\nrep: yes\n"
           "bot: Who did you meet with, and what's the account name and location?")

# (context, reply, expected) - expected: "go" | "decline" | "in" | "off"
CASES: list[tuple[str, str, str, str]] = [
    # ---- ready-check: go-aheads ----
    ("go", READY, "yes I am", "go"), ("go", READY, "yes", "go"), ("go", READY, "sure, go ahead", "go"),
    ("go", READY, "yep ready", "go"), ("go", READY, "ok let's do it", "go"),
    # ---- ready-check: declines (the live miss) ----
    ("decline", READY, "Not at the moment", "decline"),
    ("decline", READY, "not now", "decline"),
    ("decline", READY, "can't right now, I'm driving", "decline"),
    ("decline", READY, "later please", "decline"),
    ("decline", READY, "no, not yet", "decline"),
    ("decline", READY, "not right now sorry", "decline"),
    # held out
    ("decline-heldout", READY, "give me ten minutes", "decline"),
    ("decline-heldout", READY, "can we do this after my next visit?", "decline"),
    ("decline-heldout", READY, "no time right now", "decline"),
    ("decline-heldout", READY, "call me back in an hour", "decline"),
    # ---- openers: terse visit reports must be in-domain ----
    ("opener", READY, "Back from Fulton's.", "in"), ("opener", READY, "Just left Fulton.", "in"),
    ("opener", READY, "Out of Fulton's office now.", "in"), ("opener", READY, "Back from Fulton's, quick one.", "in"),
    ("opener", READY, "Heading back from the Uro Group.", "in"), ("opener", READY, "Fulton, this morning.", "in"),
    # held out
    ("opener-heldout", READY, "Wrapped with Dr. Fulton.", "in"), ("opener-heldout", READY, "Uro Group, saw the doc.", "in"),
    ("opener-heldout", READY, "In the car outside Fulton's now.", "in"), ("opener-heldout", READY, "Okay so, Fulton today.", "in"),
    # ---- openers naming only the account, or another doctor: still the visit report ----
    ("account-only", ASK_WHO, "I have met at boston medical center", "in"),
    ("account-only", ASK_WHO, "Just left the Uro Group.", "in"),
    ("account-only", ASK_WHO, "The urology practice downtown.", "in"),
    ("account-only", ASK_WHO, "Saw Dr. Chen at the Uro Group.", "in"),
    # ---- real asides must stay off-topic ----
    ("aside", READY, "Traffic's awful on the way back.", "off"),
    ("aside", READY, "Can you book me a table for lunch?", "off"),
    ("aside", READY, "Sorry, my coffee just went everywhere.", "off"),
    ("aside", READY, "Ugh, stuck behind a bin lorry.", "off"),
    ("aside", READY, "My phone is about to die.", "off"),
    ("aside", READY, "What a gorgeous day out here.", "off"),
]


def _ok(expected: str, a) -> bool:
    is_in = bool(a.in_domain) and a.intent != "off_domain"
    if expected == "go":
        return is_in and a.intent in ("affirm", "provide_info")
    if expected == "decline":
        return a.intent in ("end_call", "decline_more")
    if expected == "in":
        return is_in and a.intent not in ("end_call", "decline_more")
    return not is_in


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repeats", type=int, default=4)
    ap.add_argument("--workers", type=int, default=10)
    args = ap.parse_args()

    from callbot.config import Settings
    from callbot.llm.factory import build_llm_from_settings
    from callbot.legacy.turn_classifier import LLMTurnClassifier

    clf = LLMTurnClassifier(build_llm_from_settings(Settings(), "classifier"))

    def run(case):
        group, ctx, reply, expected = case
        try:
            a = clf.classify(reply, ctx + f"\nrep: {reply}")
        except Exception:
            return case, None
        return case, a

    with ThreadPoolExecutor(args.workers) as ex:
        results = [r for r in ex.map(run, CASES * args.repeats) if r[1] is not None]
    if len(results) < len(CASES) * args.repeats * 0.9:
        print("too many classifier failures - is the API up and funded?")
        return 2

    groups: dict[str, list[bool]] = {}
    bad_lines: dict[str, set] = {}
    for (group, _ctx, reply, expected), a in results:
        ok = _ok(expected, a)
        groups.setdefault(group, []).append(ok)
        if not ok:
            bad_lines.setdefault(group, set()).add(f"{reply!r} -> {a.intent}")
    wrong = 0
    for group, oks in groups.items():
        miss = len(oks) - sum(oks)
        wrong += miss
        print(f"  {group:16s} {sum(oks)}/{len(oks)} correct" + (f"   MISS: {sorted(bad_lines[group])}" if miss else ""))
    print(f"\nwrong: {wrong}/{len(results)}")
    return 0 if wrong == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
