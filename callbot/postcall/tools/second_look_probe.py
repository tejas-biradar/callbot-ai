"""Label pairs and wordings for the SECOND LOOK ("would asking this now make the rep say 'I just told you'?").

The second look runs before a volunteered answer is allowed to SKIP a question, so both of its errors are
audible: a wrong "told us" silently drops a question, a wrong "not told" re-asks what the rep just said.
This probe is where its labels were chosen (fresh readings, 12 hand cases x 8):

    yes / no                 74/96   echoes the rep's own words: "no support is needed" -> "no"
    SKIP_IT / STILL_ASK      85/96
    TOLD_US / NOT_TOLD       88/96   <- in code (`comprehend.SECOND_LOOK_SYSTEM`); its one miss, a bare
                                        "The team is set.", costs a repeated question - the safe direction
    ALREADY_ANSWERED / NOT_ANSWERED  answered NOT_ANSWERED 8/8 on the first case: label NAMES matter too

Hand cases are a floor, not a measurement - `postcall/tools/answers_eval --reading second_look` sizes the same check on
the domain scripts' own question/reply pairs. Use this one to compare label pairs quickly:

    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.postcall.tools.second_look_probe --repeats 8
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

CASES = [("insertion_support", "no support is needed, the team is set", True),
         ("insertion_support", "The team is set.", True),
         ("pipeline_barriers", "the main barrier he raised is that the ASC has no buy-and-bill process yet", True),
         ("pipeline_barriers", "no barriers for the next two patients", True),
         ("insertion_timing_site", "it will be at the hospital outpatient department, probably in two weeks", True),
         ("profile_post_bcg", "after BCG failure he usually discusses cystectomy first", True),
         ("challenge_sweep", "no other challenges came up", True),
         ("insertion_support", "It will occur at the ASC", False),
         ("pipeline_barriers", "He should start scheduling the 2nd patient in about two weeks", False),
         ("profile_criteria", "the team is set", False),
         ("insertion_timing_site", "they asked for a prep session with the nursing team", False),
         ("profile_post_bcg", "no barriers for the next two patients", False)]

_BASE = ("A rep said something BEFORE being asked a question. outcome = \"{P}\" only if their words already answer that "
         "question, so that asking it now would make them say 'I just told you'. outcome = \"{N}\" if the words are about "
         "something else, or only touch the subject. Return JSON.")


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repeats", type=int, default=8, help="fresh readings per case and variant")
    args = ap.parse_args()

    from callbot.config import Settings
    from callbot.core.comprehend import SECOND_LOOK_SYSTEM
    from callbot.core.record import OutcomeReading
    from callbot.core.tree import DebriefTree
    from callbot.llm.factory import build_llm_from_settings

    tree = DebriefTree.load()
    llm = build_llm_from_settings(Settings(), "classifier")
    variants = {"yes / no": ("yes", _BASE.replace("{P}", "yes").replace("{N}", "no")),
                "SKIP_IT / STILL_ASK": ("SKIP_IT", _BASE.replace("{P}", "SKIP_IT").replace("{N}", "STILL_ASK")),
                "TOLD_US / NOT_TOLD (in code)": ("TOLD_US", SECOND_LOOK_SYSTEM)}
    failed = Counter()

    def run(job):
        (nid, quote, _), (positive, system) = job
        question = re.sub(r"\{\w+\}", "the doctor", tree.node(nid).ask[0])
        user = f'The rep said: "{quote}"\nThe question that would be skipped: "{question}"'
        try:
            out = llm.complete(system=system, response_model=OutcomeReading, messages=[{"role": "user", "content": user}])
        except Exception as exc:                   # a failed call must never look like a reading
            failed[f"{type(exc).__name__}: {str(exc)[:120]}"] += 1
            return None
        return out.outcome.strip().upper() == positive.upper()

    with ThreadPoolExecutor(24) as pool:
        for name, variant in variants.items():
            right = total = 0
            bad = []
            for case in CASES:
                got = Counter(pool.map(run, [(case, variant)] * args.repeats))
                right += got[case[2]]
                total += args.repeats
                if got[case[2]] != args.repeats:
                    bad.append(f"{got[case[2]]}/{args.repeats} {case[0]} <- {case[1][:50]}")
            print(f"{name:32s} {right}/{total}" + ("   misses: " + "; ".join(bad) if bad else ""))
    if failed:
        print(f"\n*** INVALID RUN: {sum(failed.values())} model calls FAILED ({next(iter(failed))}). "
              "The numbers above are not a measurement. ***")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
