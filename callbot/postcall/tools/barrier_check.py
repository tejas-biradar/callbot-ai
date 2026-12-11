"""Live check of documented account barriers (docs/ACCOUNT_BARRIERS.md section 8): the REAL debrief core, in-process over
the HTTP surface, real readings from the models in .env, and a rep who answers the question actually asked - in the
words reps use, not ours.

    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.postcall.tools.barrier_check              # every scenario
    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.postcall.tools.barrier_check --only resolved,hold_on
    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.postcall.tools.barrier_check --list

Each scenario asserts what lands in the RECORD and the write-back (was the barrier raised, taken from earlier words or
not at all; which status was written; what the bot said), and writes the transcript to out/barrier_check/<run>/ for a
person to read. The exit code only covers the assertions and failed model calls; READ the transcripts.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

# What a rep says to each tree question when the scenario does not say otherwise: one patient on INLEXZO, nothing
# eventful - so the call reaches the close and the barrier question is the scenario's.
DEFAULTS = {
    "greet_ready": "Yeah, ready.",
    "current_patient_status": "Yeah, she's continuing as planned, nothing on hold.",
    "other_patients": "Not really, no other candidates right now.",
    "no_candidate_barrier": "Mostly just no BCG-unresponsive patients right now.",
    "future_barrier": "Probably just finding the right patient.",
    "insertion_scheduled": "Next dose is on the calendar for the 14th.",
    "site_and_support": "In the office, and they're good, no support needed.",
    "insertion_timing_site": "Mid next month, in the office.",
    "insertion_support": "No, they're set.",
    "challenge_sweep": "Nope, nothing else.",
    "account_challenges": "No, nothing right now.",
    "profile_criteria": "BCG-unresponsive CIS, pretty much by the label.",
    "profile_post_bcg": "Usually cystectomy first, then options like INLEXZO if the patient declines.",
    "closing_insights": "No, that's it.",
    "close": "Yep, close it out.",
    "ae_reported": "Yes, I reported it through the safety line right after.",
    "pause": "Okay, I'm back.",
    "patients_check": "One patient on INLEXZO, doing fine.",
    # the eligible / prospects branches
    "decision_status": "She wants to go ahead with it.",
    "access_blocker": "Just the insurance approval, nothing clinical.",
    "insertion_timing_site": "Not booked yet, it'll be in the office once it's approved.",
    "bcg_status_confirm": "Both still on BCG, she's watching them.",
    "education_topics": "Mostly how the insertion works and what the nurses need to do.",
    "addl_patient_bcg_status": "Post BCG failure.",
    "addl_patient_barrier": "No barrier on that one yet.",
    "pipeline_next_status": "Same as before, nothing changed.",
    "pipeline_barriers": "Nothing new.",
}
FALLBACK = "Nothing more on that."


@dataclass
class Scenario:
    name: str
    rep: str
    who: str                                   # the reply to 'who did you meet?'
    opener: str                                # the reply to the broad opener
    barrier: list[str] = field(default_factory=list)       # replies to the barrier question, in order
    replies: dict = field(default_factory=dict)             # node -> reply, over the defaults
    expect_raised: bool = True                 # asked OR taken from earlier words
    expect_asked: Optional[bool] = None        # None: either
    expect_outcomes: tuple = ()                # any of these written; () = none written
    expect_in_line: tuple = ()                 # substrings of the barrier line
    expect_not_in_any: tuple = ("last time", "earlier you")
    expect_ae: bool = False
    expect_status: str = ""                    # the barrier's status after the call
    expect_up_front: Optional[bool] = True     # the barrier is asked right after the identity (None: either)
    expect_asked_times: int = 0                # how many times the barrier question is asked (0 = do not check)
    expect_max_followups: int = 0              # at most this many follow-up questions (0 = do not check)
    expect_placed: bool = False                # patients were placed (the stage can be derived)
    confirm: str = "Yes, that's her."


SCENARIOS = [
    Scenario("update_given", "os_001", "Dr. Elena Marsh at Lakeshore Urology in Chicago",
             "Saw Dr. Marsh, she's got one patient on INLEXZO, second instillation went fine.",
             ["They resubmitted the pathology last week, Blue Cross still hasn't come back."],
             expect_outcomes=("still_open",), expect_in_line=("in September you logged", "Blue Cross"), expect_status="open",
             expect_not_in_any=("last time", "earlier you", "insertion slots being limited")),
    Scenario("already_said", "os_001", "Dr. Elena Marsh, Lakeshore Urology",
             "Good visit. One patient on INLEXZO doing fine, and the Blue Cross prior auth for the first two finally came "
             "through last Tuesday, both approved.",
             ["They got approved."], expect_outcomes=("resolved",), expect_status="resolved"),
    Scenario("mentioned_no_status", "os_001", "Elena Marsh at Lakeshore",
             "One patient on INLEXZO, doing okay.", ["Still pending, they're chasing it this week."],
             replies={"challenge_sweep": "Just the Blue Cross PA thing came up again with the office manager."},
             expect_outcomes=("still_open",), expect_status="open"),
    Scenario("resolved", "os_001", "Dr. Marsh, Lakeshore Urology", "One patient on INLEXZO, all going well.",
             ["Yeah that's done, both approved last week."], expect_outcomes=("resolved",), expect_status="resolved"),
    Scenario("partly", "os_001", "Dr. Marsh at Lakeshore", "One patient on INLEXZO, going fine so far.",
             ["One of them got approved, the other one's still sitting with Blue Cross."],
             expect_outcomes=("partly_resolved",), expect_status="open"),
    Scenario("didnt_get_to_it", "os_001", "Dr. Elena Marsh", "One patient on INLEXZO, no issues.",
             ["Didn't get to it today, ran out of time."], expect_outcomes=("no_update",), expect_status="open"),
    Scenario("dont_know", "os_001", "Dr. Marsh at Lakeshore Urology", "Just the one patient on INLEXZO, stable.",
             ["Honestly no idea, I'd have to check with the office."], expect_outcomes=("no_update",), expect_status="open"),
    # domain review 7 (their words): an answer with no readable status must become a next-visit topic, said aloud
    Scenario("missed_it", "os_001", "Dr. Elena marsh at lakeshore urology, chicago", "dr has identified a new eligible patient for the inlexzo",
             ["oh I missed on that"], replies={"decision_status": "yes he will be proceeding with the inlexzo",
                                              "insertion_scheduled": "it is not yet scehduled",
                                              "site_and_support": "it will happen in ASC chicago. they do not need any kind of support",
                                              "challenge_sweep": "no challenges"},
             confirm="yes it is the same", expect_outcomes=("no_update",), expect_status="open"),
    Scenario("sort_of", "os_001", "Dr. Marsh at Lakeshore", "One patient on INLEXZO, doing fine.", ["hmm, sort of"],
             expect_outcomes=("no_update",), expect_status="open"),
    Scenario("disputed", "os_001", "Dr. Elena Marsh, Lakeshore", "One patient on INLEXZO, doing fine, second instillation went well.",
             ["We never had a PA issue there, that must be a different account."], expect_outcomes=("disputed",),
             expect_status="open"),
    Scenario("billing_lady", "os_001", "Dr. Marsh, Lakeshore Urology in Chicago", "One patient on INLEXZO, doing fine.",
             ["Talked to the billing lady, not the doc - she said they're still waiting on Blue Cross."],
             expect_outcomes=("still_open",), expect_status="open"),
    Scenario("what_barrier", "os_001", "Dr. Marsh at Lakeshore", "One patient on INLEXZO, doing fine, second instillation went well.",
             ["Sorry, which barrier?", "Oh right, the PA. Still pending."], expect_outcomes=("still_open",), expect_status="open"),
    Scenario("hold_on", "os_001", "Dr. Elena Marsh at Lakeshore", "One patient on INLEXZO, all fine so far.",
             ["Hang on, let me pull up my notes.", "Okay - still waiting on Blue Cross for both."],
             expect_outcomes=("still_open",), expect_status="open"),
    Scenario("stop_at_barrier", "os_001", "Dr. Marsh, Lakeshore", "One patient on INLEXZO, doing fine, second instillation went well.",
             ["I gotta run, pulling into my next account."], expect_outcomes=("not_answered", "unread"), expect_status="open"),
    Scenario("different_barrier", "os_001", "Dr. Marsh at Lakeshore Urology", "One patient on INLEXZO, stable.",
             ["Nothing new on that one, but the office manager says chair time for procedures is getting tight."],
             expect_outcomes=("no_update",), expect_status="open"),
    Scenario("ae_in_reply", "os_001", "Dr. Elena Marsh at Lakeshore", "One patient on INLEXZO, doing fine, second instillation went well.",
             ["Still pending. Oh, and her patient had pretty bad bladder spasms after the last instillation."],
             expect_outcomes=("still_open",), expect_ae=True, expect_status="open"),
    Scenario("doctor_level", "os_001", "Dr. Grace Whitaker at Riverbend Surgery Center in Columbus",
             "Saw Dr. Whitaker, one patient on INLEXZO, doing well.",
             ["The in-service is booked for next Thursday, so nearly there."], confirm="Yes.",
             expect_outcomes=("partly_resolved", "still_open"), expect_in_line=("nursing team", "Doctor Whitaker"),
             expect_status="open"),
    Scenario("other_rep", "os_002", "Dr. Rachel Feldman at Lakeshore Urology", "One patient on INLEXZO, doing fine, second instillation went well.",
             ["Still with Blue Cross as far as I know."], confirm="Yes, that's her.", expect_not_in_any=("you logged",),
             expect_outcomes=("still_open", "no_update"),     # 'as far as I know' = nothing new learned: both are right expect_in_line=("the account's file has",),
             expect_status="open"),
    # other branches of the tree: the barrier must come at the end of THEIR walk, and be taken when it was the blocker
    Scenario("no_patients", "os_001", "Dr. Elena Marsh at Lakeshore Urology",
             "Nobody on INLEXZO right now, she's mostly sending her BCG failures to cystectomy.",
             ["Still sitting with Blue Cross, no decision yet."], expect_outcomes=("still_open",), expect_status="open"),
    Scenario("prospects", "os_001", "Dr. Elena Marsh at Lakeshore",
             "No one on it yet, but she's got two patients she's watching on BCG who might fail.",
             ["They resubmitted, still waiting."], expect_outcomes=("still_open",), expect_status="open"),
    Scenario("blocker_in_debrief", "os_001", "Dr. Elena Marsh at Lakeshore Urology",
             "She's got a BCG-unresponsive patient she wants to start on INLEXZO, but it's held up - the Blue Cross prior "
             "auth for her first two patients is still pending, they asked for more pathology.",
             ["Still pending."], expect_outcomes=("still_open",), expect_status="open"),
    Scenario("account_manager_record", "os_002", "Dr. Kevin Tran at Bayview Medical Center in Tampa",
             "One patient on INLEXZO, doing fine.", ["Pharmacy said it's on the November agenda, nothing new."],
             confirm="Yes, that's him.", expect_outcomes=("still_open", "no_update"),
             expect_in_line=("the account's file has",), expect_not_in_any=("you logged",), expect_status="open"),
    # a terse opener must not end the call (it was read as a stop under some opener wordings)
    Scenario("terse_opener", "os_001", "Dr. Elena Marsh at Lakeshore Urology", "One on INLEXZO, fine.",
             ["Still pending."], expect_outcomes=("still_open",), expect_status="open"),
    Scenario("thats_it_opener", "os_001", "Dr. Elena Marsh at Lakeshore", "Good visit, that's it.",
             ["Nothing new on it."], expect_outcomes=("no_update",), expect_status="open"),
    # domain flow (docs/postcall/DOMAIN_FLOW.md): the rep answers "Any update?" with the visit - read in full, the barrier comes
    # back once before the close, never "no update" up front
    Scenario("narrative_to_barrier", "os_001", "Dr. Elena Marsh at Lakeshore Urology", "No, that's pretty much it.",
             ["Yeah so we covered a lot - she's got two new BCG-unresponsive patients she wants to start on INLEXZO, both "
              "still waiting on insurance.", "Still sitting with Blue Cross."],
             expect_outcomes=("still_open",), expect_placed=True, expect_status="open"),   # asked once or twice
    # a status given up front and changed later in the call: the later one is written and said back
    Scenario("revised_later", "os_001", "Dr. Elena Marsh at Lakeshore", "One patient on INLEXZO, doing fine.",
             ["Still pending as far as I know."],
             replies={"challenge_sweep": "Oh wait - actually the office manager texted, the Blue Cross PA came through this morning."},
             expect_outcomes=("resolved",), expect_status="resolved"),
    Scenario("thats_all_open", "os_001", "Dr. Elena Marsh at Lakeshore Urology", "No, that's it.", ["Still pending."],
             expect_outcomes=("still_open",), expect_status="open"),
    # a barrier the backend detection engine logged against the account (reviewed): asked as a question, never "you logged"
    Scenario("detection_engine", "os_002", "Dr. Erik Johansson at Twin Cities Urology", "One patient on INLEXZO, doing fine.",
             ["Yeah, the office said two PAs are still pending with them."], confirm="Yes, that's him.",
             expect_outcomes=("still_open",), expect_in_line=("flags", "possible issue"),
             expect_not_in_any=("you logged",), expect_status="open"),
    # a long visit: at most the budget of follow-ups
    Scenario("budget", "os_001", "Dr. Elena Marsh at Lakeshore Urology",
             "Busy visit - she's got one on INLEXZO, three more identified she wants to start, and one she's still "
             "evaluating.", ["Still pending."], expect_outcomes=("still_open",), expect_max_followups=5,
             expect_placed=True, expect_status="open"),
    Scenario("no_barrier_account", "os_001", "Dr. Nathan Greer at Hudson Valley Urology", "One patient on INLEXZO, doing fine, second instillation went well.",
             confirm="Yes, that's him.", expect_raised=False),
    Scenario("stale_record", "os_003", "Dr. Hannah Lindqvist at Cascade Urology", "One patient on INLEXZO, doing fine, second instillation went well.",
             expect_raised=False),
    Scenario("resolved_record", "os_002", "Dr. Patricia Guerrero at Gulf Coast Urology", "One patient on INLEXZO, doing fine, second instillation went well.",
             expect_raised=False),
    Scenario("reimbursement_only", "os_003", "Dr. Franklin Hayes at Magnolia Health", "One patient on INLEXZO, doing fine, second instillation went well.",
             confirm="Yes, that's him.", expect_raised=False),
    Scenario("rejected_match", "os_001", "Dr. Elena Marsh", "One patient on INLEXZO, doing fine, second instillation went well.",
             confirm="No, that's not the right office - she's at Northwestern now.", expect_raised=False),
]


JUDGE = ("You read part of a voice call between a pharmaceutical sales rep and an assistant that logs the rep's visit. "
         "As soon as the rep confirms which doctor and account they visited, the assistant is REQUIRED (the domain "
         "team's design) to bring up an open barrier documented on the account's file (logged earlier by the rep or by "
         "someone else), before the open questions about the visit - raising it, and raising it then, is not the fault; "
         "judge only HOW it is said. "
         "Judge ONLY the assistant's LAST line, in the context before it. Would a field rep find it abrupt or awkward - a "
         "jarring jump with no signal, a line that ignores what the rep just said, robotic or bureaucratic phrasing, "
         "repeating something already settled? Or does it read the way a thoughtful colleague would raise it? "
         'Return ONLY JSON: {"why": "<one sentence>", "verdict": "NATURAL" | "ABRUPT" | "AWKWARD"}')


def judge_line(llm, lines: list[str], idx: int) -> dict:
    """An independent reading of the barrier line in its context (a floor for the person who reads the transcript)."""
    ctx = "\n".join(lines[max(0, idx - 6): idx + 1])
    try:
        text = llm.complete(system=JUDGE, messages=[{"role": "user", "content": ctx}])
        start, end = text.find("{"), text.rfind("}")
        return json.loads(text[start:end + 1])
    except Exception as exc:                                               # a failed judge is reported, never a pass
        return {"verdict": "UNJUDGED", "why": f"{type(exc).__name__}"}


def run_one(sc: Scenario, settings_kw: dict, out_dir: Path, judge=None) -> dict:
    import callbot.apps.api as api
    from fastapi.testclient import TestClient
    from callbot.config import Settings
    from callbot.postcall import comprehend

    state = Path(tempfile.mkdtemp()) / "barriers.json"                    # each scenario starts from the fixture
    api.app.state.settings_override = Settings(dialogue_core="debrief", debrief_account_barriers=True,
                                               debrief_barrier_state=str(state), **settings_kw)
    failed_before = comprehend.FAILURES["n"]
    lines, problems, barrier_ms, barrier_lines = [], [], [], []
    with TestClient(api.app) as c:
        started = c.post("/calls", json={"rep_id": sc.rep}).json()
        sid = started["session_id"]
        lines.append(f"BOT: {started.get('greeting', '')}")
        node, barrier_left = "greet_ready", list(sc.barrier)
        for _ in range(40):
            if node.startswith("account_barrier_"):
                reply = barrier_left.pop(0) if barrier_left else "Nothing more on that."
            elif node in ("id_who", "id_name"):
                reply = sc.who
            elif node == "id_confirm_match":
                reply = sc.confirm
            elif node == "opener_broad":
                reply = sc.opener
            else:
                reply = sc.replies.get(node) or DEFAULTS.get(node) or FALLBACK
            lines.append(f"REP: {reply}")
            t0 = time.perf_counter()
            r = c.post(f"/calls/{sid}/turn", json={"utterance": reply}).json()
            wall = int((time.perf_counter() - t0) * 1000)
            lines.append(f"BOT: {r['reply']}    [{r['debrief']['node'] or 'closed'} | {wall} ms]")
            if node.startswith("account_barrier_") or r["debrief"]["node"].startswith("account_barrier_"):
                barrier_ms.append(wall)
            if r["debrief"]["node"].startswith("account_barrier_"):
                barrier_lines.append(r["reply"])
            if r["closed"]:
                break
            node = r["debrief"]["node"]
        end = c.post(f"/calls/{sid}/end").json()
        acct = end.get("barriers") or []
    api.app.state.settings_override = None
    rec = end.get("record") or {}
    asked = any(n.startswith("account_barrier_") for n in rec.get("asked", []))
    taken = any(n.startswith("account_barrier_") for n in rec.get("taken", []))
    raised = asked or taken
    outcomes = [u["outcome"] for u in acct]
    asked_list = rec.get("asked", [])
    if sc.expect_raised and sc.expect_up_front and "account_barrier_1" in asked_list:
        i = asked_list.index("account_barrier_1")
        if "opener_broad" in asked_list[:i]:
            problems.append("the barrier was not asked up front (after the open question)")
    if sc.expect_asked_times and asked_list.count("account_barrier_1") != sc.expect_asked_times:
        problems.append(f"barrier asked {asked_list.count('account_barrier_1')} times, expected {sc.expect_asked_times}")
    if sc.expect_placed and not rec.get("cases"):
        problems.append("no patients were placed")
    if sc.expect_max_followups:
        from callbot.core.tree import DebriefTree
        from callbot.postcall.policy import _exempt
        t = DebriefTree.load()
        branch, exempt = t.branch_node_ids(), _exempt(t)
        n = len({a for a in asked_list if a in branch and a not in exempt})
        if n > sc.expect_max_followups:
            problems.append(f"{n} follow-up questions, budget {sc.expect_max_followups}")
    if raised != sc.expect_raised:
        problems.append(f"raised={raised}, expected {sc.expect_raised}")
    if sc.expect_asked is not None and asked != sc.expect_asked:
        problems.append(f"asked={asked}, expected {sc.expect_asked}")
    if sc.expect_raised and sc.expect_outcomes and not any(o in sc.expect_outcomes for o in outcomes):
        problems.append(f"outcome {outcomes}, expected one of {sc.expect_outcomes}")
    if not sc.expect_raised and acct:
        problems.append(f"wrote {outcomes} for a barrier that must not be raised")
    for s in sc.expect_in_line:
        if not any(s in b for b in barrier_lines):
            problems.append(f"'{s}' not in the barrier line {barrier_lines}")
    bot_text = " ".join(l for l in lines if l.startswith("BOT:")).lower()
    for s in sc.expect_not_in_any:
        if s in bot_text:
            problems.append(f"the bot said '{s}'")
    if sc.expect_ae and not end.get("interaction", {}).get("adverse_event_flag"):
        problems.append("the adverse event was not flagged")
    verdicts = []
    if judge is not None:
        for i, line in enumerate(lines):
            if line.startswith("BOT:") and "[account_barrier_" in line:
                v = judge_line(judge, [l.split("    [")[0] for l in lines], i)
                verdicts.append(v)
                if v.get("verdict") != "NATURAL":
                    problems.append(f"judge: {v.get('verdict')} - {v.get('why', '')}")
    read_failures = comprehend.FAILURES["n"] - failed_before
    if read_failures:
        problems.append(f"{read_failures} model call(s) FAILED - not a valid run")
    md = [f"# {sc.name}  ({'PASS' if not problems else 'FAIL'})", "", *[f"    {l}" for l in lines], "",
          f"written: {json.dumps(acct, ensure_ascii=False)}", f"judge: {json.dumps(verdicts, ensure_ascii=False)}",
          f"problems: {problems}",
          "record: " + json.dumps({k: rec.get(k) for k in ("asked", "taken", "wants_to_stop", "cases", "flags", "outcomes",
                                                            "account_barriers")} | {"confirmed": (rec.get("identity") or {}).get("confirmed")},
                                  ensure_ascii=False)]
    (out_dir / f"{sc.name}.md").write_text("\n".join(md), encoding="utf-8")
    return {"name": sc.name, "ok": not problems, "problems": problems, "barrier_ms": barrier_ms, "outcomes": outcomes}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", default="")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--out", default="out/barrier_check")
    ap.add_argument("--no-judge", action="store_true", help="skip the naturalness reading of the barrier line")
    ap.add_argument("--hear-ahead", type=int, default=None,
                    help="override DEBRIEF_HEAR_AHEAD (latency only: the same readings, earlier); 0 on a shared rate-limited key")
    args = ap.parse_args()
    if args.list:
        for sc in SCENARIOS:
            print(f"{sc.name:22s} {sc.rep}  {sc.who}")
        return 0
    chosen = [s for s in SCENARIOS if not args.only or s.name in args.only.split(",")]
    out_dir = Path(args.out) / time.strftime("%Y%m%d-%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)
    judge = None
    if not args.no_judge:
        from callbot.config import Settings
        from callbot.llm.factory import build_llm_from_settings
        judge = build_llm_from_settings(Settings(), "large")
    results = []
    for sc in chosen:
        res = run_one(sc, {} if args.hear_ahead is None else {"debrief_hear_ahead": args.hear_ahead}, out_dir, judge)
        results.append(res)
        print(f"{'PASS' if res['ok'] else 'FAIL'}  {sc.name:22s} {res['outcomes']}  {res['problems'] or ''}", flush=True)
    ms = sorted(m for r in results for m in r["barrier_ms"])
    passed = sum(r["ok"] for r in results)
    print(f"\n{passed}/{len(results)} passed | barrier turns wall p50 {ms[len(ms) // 2] if ms else '-'} ms, "
          f"max {ms[-1] if ms else '-'} ms | transcripts: {out_dir}")
    (out_dir / "summary.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
