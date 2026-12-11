"""Sizes the reading that says what the rep's reply to a ROSTER MATCH means (`Comprehender.match_reply`).

The bot offers "I found Dr. X affiliated with Y in Z. Is that the same HCP and account you visited?". The domain
scripts only ever answer "Yes." (1,280 of 1,280), so they cannot teach this. A name-similarity threshold decided it
before: "Yes, UroGroup" scored 48 and was a rejection, "no, Dr. Fulton is at Boston Medical Center" became a DIFFERENT
doctor (the visit was then logged as not in the roster), "yes, but at their Mason office" was confirmed at Cincinnati
(independent review, 2026-09-19). Now one reading decides by meaning, and this measures it on replies the LARGE model
wrote (the author must not write the test lines). The errors, worst first:

    WRONG CONFIRM        something differs, read as confirmed          -> the wrong place or doctor goes into the log
    WRONG OTHER DOCTOR   the same doctor, read as a different one      -> the visit is logged as 'not in the roster'
    NEEDLESS REJECTION   the rep confirmed, read as a rejection        -> friction only

    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.postcall.tools.identity_eval --bank dev --show 8
    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.postcall.tools.identity_eval --bank sealed        # report only
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pydantic import BaseModel, Field

_BANK = Path(".debrief_cache/identity_bank.json")
OFFERS = [("Dr. Matthew Fulton", "The Uro Group", "Cincinnati, OH"),
          ("Dr. Lawrence Kim", "Temple Urology Clinic", "Princeton, New Jersey"),
          ("Dr. Priya Raman", "Lakeside Urology Associates", "Tampa, Florida")]
KINDS = {
    "confirms_plain": ("CONFIRMS", "the rep simply confirms it is the right doctor and account"),
    "confirms_other_words": ("CONFIRMS", "the rep confirms and repeats the SAME account or city in other words, shortened or "
                                         "abbreviated (never a different one)"),
    "other_account": ("SAME_DOCTOR_OTHER_PLACE", "it is that doctor, but the rep met them at a DIFFERENT practice or hospital - the "
                                                 "rep names it"),
    "other_office": ("SAME_DOCTOR_OTHER_PLACE", "it is that doctor and that account, but at a DIFFERENT office, site or city of it - "
                                                "the rep says which"),
    "other_doctor": ("OTHER_DOCTOR", "the rep actually met a DIFFERENT doctor (a partner, a namesake) - the rep names them"),
    "no_detail": ("REJECTS_NO_DETAIL", "the rep says that is wrong / not the one, WITHOUT saying what is different"),
}
SEEDS = {"dev": "Rep A is brisk and uses shorthand.", "sealed": "Rep B rambles, hedges and corrects themselves."}


class Lines(BaseModel):
    lines: list[str] = Field(default_factory=list)


def build(bank: str, per: int, workers: int):
    store = json.loads(_BANK.read_text(encoding="utf-8")) if _BANK.exists() else {}
    key = f"{bank}/{per}"
    if key in store:
        return store[key]
    from callbot.config import Settings
    from callbot.llm.factory import build_llm_from_settings
    large = build_llm_from_settings(Settings(), "large")

    def write(job):
        (doctor, account, place), kind = job
        want, what = KINDS[kind]
        system = ("You write realistic spoken replies of a pharmaceutical sales rep to a voice assistant. Vary length and wording a "
                  "lot. " + SEEDS[bank] + " Return JSON {\"lines\": [...]}.")
        user = (f"The assistant said: \"I found {doctor} affiliated with {account} in {place}. Is that the same HCP and account you "
                f"visited?\"\nWrite {per} different replies where {what}.")
        try:
            got = large.complete(system=system, response_model=Lines, messages=[{"role": "user", "content": user}]).lines[:per]
        except Exception:
            got = []
        return [[doctor, account, place, kind, want, line] for line in got]

    jobs = [(o, k) for o in OFFERS for k in KINDS]
    with ThreadPoolExecutor(workers) as pool:
        rows = [r for batch in pool.map(write, jobs) for r in batch]
    store[key] = rows
    _BANK.parent.mkdir(exist_ok=True)
    _BANK.write_text(json.dumps(store, ensure_ascii=False, indent=0), encoding="utf-8")
    return rows


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bank", default="dev", choices=["dev", "sealed"])
    ap.add_argument("--per", type=int, default=6)
    ap.add_argument("--show", type=int, default=8)
    ap.add_argument("--workers", type=int, default=12)
    args = ap.parse_args()

    from callbot.config import Settings
    from callbot.core.comprehend import Comprehender, failure_report
    from callbot.core.tree import DebriefTree
    from callbot.llm.factory import build_llm_from_settings
    rows = build(args.bank, args.per, args.workers)
    comp = Comprehender(build_llm_from_settings(Settings(), "classifier"), DebriefTree.load(), cache_path=None)
    with ThreadPoolExecutor(args.workers) as pool:
        got = list(pool.map(lambda r: comp.match_reply(r[0], r[1], r[2], r[5]), rows))

    wrong_confirm = [(r, g) for r, g in zip(rows, got) if r[4] != "CONFIRMS" and g.verdict == "CONFIRMS"]
    wrong_doctor = [(r, g) for r, g in zip(rows, got) if r[4] == "SAME_DOCTOR_OTHER_PLACE" and g.verdict == "OTHER_DOCTOR"]
    needless = [(r, g) for r, g in zip(rows, got) if r[4] == "CONFIRMS" and g.verdict not in ("CONFIRMS",)]
    nothing_taken = [(r, g) for r, g in zip(rows, got)
                     if r[3] in ("other_account", "other_office") and g.verdict == "SAME_DOCTOR_OTHER_PLACE" and not (g.account or g.location)]
    right = sum(1 for r, g in zip(rows, got) if g.verdict == r[4])
    print(f"bank '{args.bank}': {len(rows)} replies written by the large model; verdict right {right}/{len(rows)} = {100 * right / len(rows):.1f}%")
    for title, bad in (("WRONG CONFIRM       (the wrong place or doctor is logged)", wrong_confirm),
                       ("WRONG OTHER DOCTOR  (logged as not in the roster)      ", wrong_doctor),
                       ("NEEDLESS REJECTION  (friction)                         ", needless),
                       ("right verdict, but what differs was not taken          ", nothing_taken)):
        print(f"  {title} {len(bad)}")
        if args.bank == "dev":
            for r, g in bad[:args.show]:
                print(f"       [{r[3]}] read {g.verdict}: {r[5][:170]}")
    print("  confusions: " + ", ".join(f"{a}->{b} {n}" for (a, b), n in
                                        Counter((r[4], g.verdict) for r, g in zip(rows, got) if g.verdict != r[4]).most_common(6)))
    print(failure_report(), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
