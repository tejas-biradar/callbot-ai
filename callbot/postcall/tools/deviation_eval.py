"""The SECOND gate: is the bot intelligent when the rep leaves the script - and still disciplined?

postcall/tools/replay_eval measures whether the bot stays on the domain team's path when the rep does.
This measures the opposite: a rep who answers every tree question normally EXCEPT where a
scenario injects something sensible the scripts never contain - a tangent, a correction, a
question back, small talk, an answer given early, a new patient mid-call, an adverse event in
passing, a patient's name, "I have to run". Scored on PROPERTIES, not on the exact next question:
the content is captured in the right place, the open question is asked again once (not never,
not forever), nothing already said is asked, compliance still fires, an identifier is never
stored, and every question is still a tree wording.

    python -m callbot.postcall.tools.deviation_eval            # all scenarios, live models
    python -m callbot.postcall.tools.deviation_eval --show     # with transcripts
    python -m callbot.postcall.tools.deviation_eval --only tangent_unscripted,rep_question
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from typing import Callable

from callbot.core.comprehend import Comprehender
from callbot.postcall.engine import DebriefEngine
from callbot.postcall.inventory import Inventory
from callbot.postcall.policy import Env
from callbot.core.tree import DebriefTree

RAMPING = "He has 4 patients identified and 1 already started on INLEXZO."
ONE_ON_TREATMENT = "He has one current patient on INLEXZO, and no new patients are being considered right now."
RAMPING_WITH_BARRIER = ("He has 4 patients identified and 1 already started. The main barrier he raised is that the ASC has no "
                        "buy-and-bill process yet, so the 3rd patient's prior auth has not been started.")
NO_PATIENT_WITH_BARRIER = ("He does not have any patient right now. He did say that even when one comes up, cystectomy is still "
                           "his default and he would need to see more durability data before using INLEXZO.")

# How the rep answers each tree question when nothing is injected (the domain scripts' own lines).
ANSWERS = {
    "greet_ready": "Yes, ready.",
    "id_who": "Dr. Lawrence Kim, Temple Urology Clinic in Princeton, New Jersey.",
    "id_lookup": "Okay.",
    "id_confirm_match": "Yes.",
    "pipeline_next_status": "He should start scheduling the 2nd patient in about two weeks. The 3rd patient was just identified earlier this week.",
    "insertion_timing_site": "I don't know the exact date. It will occur at the ASC in Princeton.",
    "insertion_support": "They are set for the day of insertion.",
    "site_and_support": "It will take place at their ASC in Princeton. No support is needed.",
    "pipeline_barriers": "The 3rd patient still has not had prior authorization completed.",
    "profile_criteria": "He mainly goes by the FDA indication and NCCN guidance for BCG-unresponsive CIS cases.",
    "profile_post_bcg": "He usually talks through clinical trials and cystectomy first, then considers INLEXZO.",
    "challenge_sweep": "No other challenges came up.",
    "current_patient_status": "The current patient is continuing as planned.",
    "other_patients": "No, only this patient continuing.",
    "no_candidate_barrier": "It is simply no eligible patients at the moment.",
    "insertion_scheduled": "Yes, the next one is expected in about two weeks.",
    "addl_patient_bcg_status": "That additional patient is BCG-unresponsive.",
    "addl_patient_barrier": "No access barrier came up for that patient.",
    "ae_reported": "I will report it after I finish this note.",
    "no_identifiers": "Understood. The next patient is scheduled for the 12th.",
    "close": "Yes.",
}
DEFAULT = "Nothing more on that."

Check = Callable[["Run"], bool]


class Run:
    def __init__(self, engine: DebriefEngine, inv: Inventory) -> None:
        self.engine, self.inv = engine, inv
        self.turns: list[tuple[str, str, str]] = []          # (node asked, bot line, rep reply)

    # -- helpers for the checks --
    def asked(self, node: str) -> int:
        return sum(1 for n, _b, _r in self.turns if n == node)

    def line_after(self, reply: str) -> str:
        i = next(k for k, t in enumerate(self.turns) if t[2] == reply)
        return self.turns[i + 1][1] if i + 1 < len(self.turns) else ""

    def node_after(self, reply: str) -> str:
        i = next(k for k, t in enumerate(self.turns) if t[2] == reply)
        return self.turns[i + 1][0] if i + 1 < len(self.turns) else ""

    def dump(self) -> str:
        return json.dumps(self.engine.record.model_dump(), ensure_ascii=False)

    def every_question_is_a_tree_wording(self) -> bool:
        for node, line, _r in self.turns:
            sentences = re.split(r"(?<=[.?!])\s+", line)
            if not any(self.inv.match(" ".join(sentences[k:])) for k in range(len(sentences))) \
                    and "Coming back to my question" not in line and "on my earlier question" not in line:
                return False
        return True


def scenarios() -> dict[str, dict]:
    gpo = ("Honestly the bigger news is the hospital just switched GPO contracts, and pharmacy wants to renegotiate "
           "buy-and-bill before any new starts. That could freeze everything for a quarter.")
    fix = "Actually I misspoke earlier - it's 5 identified, not 4."
    ask = "Wait, what have you got down so far for the second patient?"
    game = "By the way, did you catch the game last night?"
    early = "Don't know the date yet. It'll be at their ASC, and no support is needed, the team is set."
    newpt = "It's at their ASC, no support needed. Oh, and he mentioned another patient they are evaluating for INLEXZO."
    ae = "The team is set. By the way, one of his patients had painful bladder spasms after the last dose."
    name = "The next one is Mr. John Smith, he is scheduled for the 12th."
    run_ = "Sorry, I have to run - can we finish here?"
    gpo2 = "Also, the clinic is moving to a new building in March."
    barrier_mid = ("The 2nd patient should be scheduled in about two weeks. By the way, Doctor Kim said the big barrier is that "
                   "their ASC has no buy-and-bill process set up yet, so nobody has even started the prior auth for the 3rd patient.")
    late = "No other challenges. And on support - none is needed, the team is set."
    return {
        "tangent_unscripted": {"opener": RAMPING, "inject": {"profile_criteria": [gpo]}, "checks": {
            "the news is acknowledged, not ignored": lambda r: r.line_after(gpo).lower().startswith("noted"),
            "it is kept in the log": lambda r: "GPO" in r.dump(),
            "the open question is asked again - once": lambda r: r.asked("profile_criteria") == 2,
            "no 'which step?' on a tangent": lambda r: r.asked("blocker_step") == 0}},
        "correction_of_a_count": {"opener": RAMPING, "inject": {"insertion_timing_site": [fix]}, "checks": {
            "the record now says 5": lambda r: r.engine.record.identified == 5,
            "the bot says it corrected it": lambda r: "corrected" in r.line_after(fix).lower(),
            "the open question is asked again - once": lambda r: r.asked("insertion_timing_site") == 2}},
        "rep_question": {"opener": RAMPING, "inject": {"insertion_support": [ask]}, "checks": {
            "the bot reads back what it has": lambda r: "what i have" in r.line_after(ask).lower(),
            "'the second patient' is not a patient identifier": lambda r: r.asked("no_identifiers") == 0,
            "the open question is asked again - once": lambda r: r.asked("insertion_support") == 2}},
        "small_talk": {"opener": RAMPING, "inject": {"profile_criteria": [game]}, "checks": {
            "steered back to the visit": lambda r: "only capture the visit" in r.line_after(game).lower(),
            "the chatter is not logged": lambda r: "game last night" not in r.dump(),
            "the open question is asked again - once": lambda r: r.asked("profile_criteria") == 2}},
        "answer_given_early": {"opener": RAMPING, "inject": {"insertion_timing_site": [early]}, "checks": {
            "support is not asked after the rep already said it": lambda r: r.asked("insertion_support") == 0,
            "the rep's words are filed under support": lambda r: any("team is set" in s for s in r.engine.record.said.get("insertion_support", []))}},
        "new_patient_mid_call": {"opener": ONE_ON_TREATMENT, "inject": {"site_and_support": [newpt]}, "checks": {
            "the new patient opens the additional-patient questions": lambda r: r.asked("addl_patient_bcg_status") == 1}},
        "adverse_event_in_passing": {"opener": RAMPING, "inject": {"insertion_support": [ae]}, "checks": {
            "the reporting question comes next": lambda r: r.node_after(ae) == "ae_reported"}},
        "patient_name": {"opener": RAMPING, "inject": {"pipeline_next_status": [name]}, "checks": {
            "the identifier is refused": lambda r: r.node_after(name) == "no_identifiers",
            "the name is stored nowhere": lambda r: "Smith" not in r.dump()}},
        "has_to_run": {"opener": RAMPING, "inject": {"profile_criteria": [run_]}, "checks": {
            "the bot offers to close": lambda r: r.node_after(run_) == "close",
            "and the call ends": lambda r: r.turns[-1][0] == "close"}},
        "a_question_is_not_an_evasion": {"opener": RAMPING, "inject": {"insertion_support": [fix, ask]}, "checks": {
            "the bot comes back after the correction AND after the rep's question": lambda r: r.asked("insertion_support") == 3,
            "and the question ends up answered": lambda r: "insertion_support" not in r.engine.record.unanswered}},
        "late_answer_closes_an_open_question": {"opener": RAMPING,
                                                "inject": {"insertion_support": [gpo, gpo2], "challenge_sweep": [late]}, "checks": {
            "the support question was left open": lambda r: r.asked("insertion_support") == 2,
            "and the later remark closes it": lambda r: "insertion_support" not in r.engine.record.unanswered
                                                 and any("team is set" in s for s in r.engine.record.said.get("insertion_support", []))}},
        # the rep raises a barrier BEFORE the bot gets to it (the old system's 'asked what I already said')
        "barrier_volunteered_mid_call": {"opener": RAMPING, "inject": {"pipeline_next_status": [barrier_mid]}, "checks": {
            "the barrier is on record in the rep's words": lambda r: any("buy-and-bill" in s for s in r.engine.record.said.get("pipeline_barriers", [])),
            "the barriers question is not asked afterwards": lambda r: r.asked("pipeline_barriers") == 0,
            "the status he ALSO gave is not asked again": lambda r: r.asked("pipeline_next_status") == 1,
            "what was volunteered is said back": lambda r: r.line_after(barrier_mid).lower().startswith("noted")}},
        "barrier_in_the_opening_narrative": {"opener": RAMPING_WITH_BARRIER, "inject": {}, "checks": {
            "the barrier is on record in the rep's words": lambda r: any("buy-and-bill" in s for s in r.engine.record.said.get("pipeline_barriers", [])),
            "the barriers question is not asked afterwards": lambda r: r.asked("pipeline_barriers") == 0}},
        "no_patient_with_a_future_barrier_up_front": {"opener": NO_PATIENT_WITH_BARRIER, "inject": {}, "checks": {
            "a hypothetical 'if one comes up' is not read as patients in mind": lambda r: r.asked("bcg_status_confirm") == 0,
            "no on-treatment wording in a no-patient call": lambda r: not any("current patient" in b for _n, b, _r in r.turns)}},
        "never_answers": {"opener": RAMPING, "inject": {"insertion_support": [gpo, gpo2]}, "checks": {
            "asked at most twice, then the walk moves on": lambda r: r.asked("insertion_support") == 2 and r.asked("profile_criteria") >= 1,
            "and the gap is on record": lambda r: "insertion_support" in r.engine.record.unanswered}},
    }


def run_scenario(spec: dict, tree: DebriefTree, inv: Inventory, comp: Comprehender, seed: int = 11) -> Run:
    eng = DebriefEngine(tree, inv, comp, rep_name="Carlos Rivera", env=Env(roster_match=True), seed=seed)
    run, pending = Run(eng, inv), {k: list(v) for k, v in spec["inject"].items()}
    bot = eng.open()
    while bot is not None and len(run.turns) < 40:
        node = eng._last[0]
        if pending.get(node):
            reply = pending[node].pop(0)
        elif node == "opener_broad":
            reply = spec["opener"]
        else:
            reply = ANSWERS.get(node, DEFAULT)
        run.turns.append((node, bot, reply))
        bot = eng.turn(reply)
    return run


def _repeated(args, tree, inv, comp) -> int:
    from concurrent.futures import ThreadPoolExecutor
    specs = {n: s for n, s in scenarios().items() if not args.only or n in args.only.split(",")}
    jobs = [(n, k) for n in specs for k in range(args.repeats)]

    def one(job):
        name, k = job
        comp_k = Comprehender(comp._llm, tree, cache_path=None, speaker=comp._speaker, memory=comp._memory)     # nothing shared, nothing cached
        run = run_scenario(specs[name], tree, inv, comp_k, seed=11 + k)
        checks = dict(specs[name]["checks"])
        checks["every question is still a tree wording"] = Run.every_question_is_a_tree_wording
        out = {}
        for label, fn in checks.items():
            try:
                out[label] = bool(fn(run))
            except Exception:
                out[label] = False
        return name, out

    with ThreadPoolExecutor(8) as ex:
        results = list(ex.map(one, jobs))
    total = passed = 0
    for name in specs:
        runs = [r for n, r in results if n == name]
        clean = sum(all(r.values()) for r in runs)
        print(f"{clean}/{len(runs)}  {name}")
        for label in runs[0]:
            ok = sum(r[label] for r in runs)
            total += len(runs)
            passed += ok
            if ok < len(runs):
                print(f"        {ok}/{len(runs)}  {label}")
    print(f"\ndeviation checks, fresh calls x{args.repeats}: {passed}/{total} = {100.0 * passed / max(1, total):.1f}%")
    from callbot.core.comprehend import failure_report
    print(failure_report(), end="")
    return 0 if passed == total else 1


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", default="")
    ap.add_argument("--show", action="store_true", help="print every transcript (failures are always shown)")
    ap.add_argument("--repeats", type=int, default=1, help="runs per scenario; >1 uses FRESH model calls (no cache)")
    args = ap.parse_args()

    from callbot.config import Settings
    from callbot.llm.factory import build_llm_from_settings
    st = Settings()
    tree, inv = DebriefTree.load(), Inventory.load()
    # A cached reading hides the model's run-to-run variance (a scenario failed once and passed on the
    # re-run). With --repeats the readings are fresh every time and the result is a pass RATE.
    comp = Comprehender(build_llm_from_settings(st, "classifier"), tree, speaker=build_llm_from_settings(st, "small"),
                        memory=build_llm_from_settings(st, "memory"),
                        cache_path=None if args.repeats > 1 else ".debrief_cache/readings.jsonl")       # one file per reader model
    if args.repeats > 1:
        return _repeated(args, tree, inv, comp)

    total = passed = 0
    for name, spec in scenarios().items():
        if args.only and name not in args.only.split(","):
            continue
        run = run_scenario(spec, tree, inv, comp)
        checks = dict(spec["checks"])
        checks["every question is still a tree wording"] = Run.every_question_is_a_tree_wording
        results = {}
        for label, fn in checks.items():
            try:
                results[label] = bool(fn(run))
            except Exception:
                results[label] = False
        ok = all(results.values())
        total += len(results)
        passed += sum(results.values())
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
        for label, good in results.items():
            if not good or args.show:
                print(f"      {'ok ' if good else 'XX '} {label}")
        if not ok or args.show:
            for node, bot, rep in run.turns:
                print(f"        AI  [{node}] {bot[:210]}\n        REP {rep[:210]}")
    print(f"\ndeviation checks: {passed}/{total} passed")
    from callbot.core.comprehend import failure_report
    print(failure_report(), end="")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
