"""Corrections vs answers that look like them - scored on what the MANAGER then does.

    python -m callbot.legacy.tools.correction_eval                  # production prompt + rule, 3 repeats
    python -m callbot.legacy.tools.correction_eval --repeats 5 --show

A correction ("sorry, scratch that, he's still holding off") must undo or revise the earlier
answer. An answer that merely sounds like one ("Actually no, the PA is still with the payer", to
"is access sorted?") must be recorded against the question on the table. The classifier's flags
for the two are often identical - intent=correction, revises_earlier, AND an answer to the
pending question - so this scores the OUTCOME, through the same decision functions the manager
uses:

  correct     - a correction revises/undoes; an answer is recorded
  CORRUPT     - a correction is recorded as the pending answer, or an answer undoes a correct one
  UNCORRECTED - a correction is ignored: the answer the rep took back stays in the record
  miss        - an answer is not recorded (the question is asked again; recoverable)

Anything that leaves a wrong answer in the record is what matters: a miss costs a question.
Exits 1 if the production rule leaves any.

Measured (5 repeats, 95 decisions), production rule with the CURRENT question named in the
revision hint (`revision_hint(..., pending)`): 1/95 wrong - "actually I meant the other
patient", which states no new answer. Before the hint named the current question: 2-4/95, all
look-alike answers ("no, still waiting" to "has it happened?") revising a correct earlier
answer. The refuted alternative rule - ignore an explicit correction whenever it also carries a
pending answer - leaves 6-13/95 retracted answers standing (real corrections often carry a
stray pending answer). A "cannot be true together" wording for revises_earlier was also tried:
it raised stray pending answers and was worse under every rule (up to 17/95).
"""

from __future__ import annotations

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor

GRAPH_PATH = "fixtures/jnj/query_graphs/inlexzo_os.json"

# (id, pending, previous recorded answer, context, reply, kind, expected)
#   kind "correction": expected = the revised answer for `previous` ("" = undo, re-ask)
#   kind "answer":     expected = the answer recorded for `pending` ("answered" for an open q;
#                      "" = nothing should be recorded, e.g. a question to the bot)
CASES: list[tuple] = [
    # ---- real corrections -------------------------------------------------------------
    ("hasnt_decided", "g_patient_barrier", ("g_hcp_prescribing", "yes"),
     "bot: Has he decided to go ahead?\nrep: ya\nbot: Anything on the patient side?",
     "wait no, he hasn't decided yet actually", "correction", "no"),
    ("scratch_holding_off", "g_patient_barrier", ("g_hcp_prescribing", "yes"),
     "bot: Has he decided to go ahead?\nrep: yes\nbot: Anything on the patient side?",
     "sorry, scratch that, he's still holding off", "correction", "no"),
    ("pa_still_pending", "g_insertion_scheduled", ("g_access_complete", "yes"),
     "bot: Is access sorted?\nrep: yeah access is sorted\nbot: Is the insertion booked?",
     "hang on, no, the prior auth is still pending", "correction", "no"),
    ("script_not_written_yet", "g_access_complete", ("g_rx_completed", "yes"),
     "bot: Is the script in?\nrep: yeah\nbot: Is access sorted?",
     "hang on, I got that wrong - he hasn't written it yet", "correction", "no"),
    ("other_patient", "g_patient_barrier", ("g_hcp_prescribing", "yes"),
     "bot: Has he decided to go ahead?\nrep: ya\nbot: Anything on the patient side?",
     "actually I meant the other patient, not this one", "correction", ""),
    ("wait_hasnt_decided", "g_patient_barrier", ("g_hcp_prescribing", "yes"),
     "bot: Has he decided?\nrep: yeah he's going ahead\nbot: Anything on the patient side?",
     "Wait, no - actually he hasn't decided yet.", "correction", "no"),
    ("she_is_nervous", "g_workflow_barrier", ("g_patient_barrier", "no"),
     "bot: Anything on the patient side?\nrep: no, she's fine\nbot: Any workflow barriers?",
     "Sorry, correction - she is actually nervous about the procedure.", "correction", "yes"),
    ("auth_not_through", "g_insertion_scheduled", ("g_access_complete", "yes"),
     "bot: Is access sorted?\nrep: auth came through\nbot: Is it booked?",
     "Hang on, I got that wrong - the prior auth is still pending.", "correction", "no"),
    # ---- answers that sound like corrections --------------------------------------------
    ("pa_with_payer", "g_access_complete", ("g_rx_completed", "yes"),
     "bot: Is the script in?\nrep: yeah it went in Monday\nbot: Is access sorted?",
     "Actually no, the PA is still with the payer.", "answer", "no"),
    ("still_waiting", "g_insertion_occurred", ("g_insertion_scheduled", "yes"),
     "bot: Is it scheduled?\nrep: yeah it's on the calendar for next week\nbot: Did the insertion happen?",
     "No, still waiting.", "answer", "no"),
    ("script_not_in", "g_rx_completed", ("g_workflow_resolved", "yes"),
     "bot: Is that resolved now?\nrep: They moved the slots around so that's fixed now.\nbot: Is the prescription in yet?",
     "He hasn't actually written the script yet.", "answer", "no"),
    ("not_booked", "g_insertion_scheduled", ("g_access_complete", "yes"),
     "bot: Is access sorted?\nrep: all approved\nbot: Is the insertion booked?",
     "Not yet actually, they haven't picked a date.", "answer", "no"),
    ("did_i_mention", "g_rx_completed", ("g_workflow_barrier", "no"),
     "bot: Any workflow barriers?\nrep: Nope, practice side is squared away.\nbot: Is the prescription or order in?",
     "Did I mention the prior auth already or not?", "answer", ""),
    ("why_modified", "c_management_modification", ("g_treatment_ongoing", "modified"),
     "bot: How is treatment going?\nrep: He's still treating but he's changed the plan a bit.\nbot: What changed, and why?",
     "He pushed the next instillation back a week around the patient's travel.", "answer", "answered"),
    ("why_stopped", "c_discontinuation_reason", ("g_treatment_ongoing", "discontinued"),
     "bot: How is treatment going?\nrep: They actually stopped it.\nbot: What was the reason they gave?",
     "He moved to a different centre, so they stopped here.", "answer", "answered"),
    ("pushback_340b", "c_access_barrier", ("g_access_complete", "no"),
     "bot: Is access sorted?\nrep: the prior auth is still pending\nbot: Was the main barrier the prior auth?",
     "It's the 340B pricing question holding it up.", "answer", "answered"),
    # ---- plain answers (controls) --------------------------------------------------------
    ("plain_no", "g_patient_barrier", ("g_hcp_prescribing", "yes"),
     "bot: Has he decided to go ahead?\nrep: ya\nbot: Anything on the patient side?",
     "No, nothing on the patient side.", "answer", "no"),
    ("actually_fine", "g_patient_barrier", ("g_hcp_prescribing", "yes"),
     "bot: Has he decided to go ahead?\nrep: ya\nbot: Anything on the patient side?",
     "actually no issues at all, she's keen", "answer", "no"),
    ("booked_thursday", "g_insertion_scheduled", ("g_access_complete", "yes"),
     "bot: Is access sorted?\nrep: yes\nbot: Is the insertion booked?",
     "yep, booked for Thursday", "answer", "yes"),
]


def decide(qg, pending: str, previous: tuple, analysis, rule) -> tuple[str, str]:
    """What the manager does with this reading: ("revise", ans) | ("undo", "") |
    ("record", ans) | ("nothing", ""). Mirrors `_classify` post-processing + `_h_capture` +
    `_advance_graph`, with the correction rule passed in."""
    from callbot.legacy.dialogue_manager import _answers_open_question, _drop_no_op_revision
    from callbot.models import CallSession, SlotState

    sess = CallSession(id="e", hcp_id="h", rep_id="r", slot_state=SlotState.fresh())
    sess.qg_history = [{"node": previous[0], "answer": previous[1]}]
    if not qg.is_gate(pending):
        analysis.gate_answer = ""
    _drop_no_op_revision(sess, analysis)
    if rule(analysis):
        revised = (analysis.revised_answer or "").strip().lower()
        if revised and qg.advance(previous[0], revised) is not None:
            return "revise", revised
        return "undo", ""
    intent = analysis.intent or "provide_info"
    if qg.is_gate(pending):
        if intent in ("provide_info", "affirm") and qg.advance(pending, analysis.gate_answer or ""):
            return "record", analysis.gate_answer
        return "nothing", ""
    if _answers_open_question(analysis):
        return "record", "answered"
    return "nothing", ""


def score(kind: str, expected: str, outcome: tuple[str, str]) -> str:
    what, ans = outcome
    if kind == "correction":
        if what == "revise":
            return "correct" if (not expected or ans == expected) else "CORRUPT"
        if what == "undo":
            return "correct" if not expected else "miss"     # undone, re-asked: recoverable
        if what == "record":
            return "CORRUPT"
        return "UNCORRECTED"
    if what in ("revise", "undo"):
        return "CORRUPT"
    if what == "record":
        return "correct" if ans == expected else "CORRUPT"
    return "correct" if expected == "" else "miss"


def rule_production(a):
    from callbot.legacy.dialogue_manager import _is_correction
    return _is_correction(a)


def rule_ignore_if_it_answers(a):
    """Refuted (was committed in 2ca16ed): never a correction when a pending answer is present."""
    if a.gate_answer:
        return False
    return (a.intent or "") == "correction" or bool(a.revises_earlier)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--workers", type=int, default=10)
    ap.add_argument("--show", action="store_true", help="print every non-correct outcome")
    args = ap.parse_args()

    from callbot.config import Settings
    from callbot.legacy.dialogue_manager import _AHEAD_DEPTH, ahead_hint, gate_hint, revision_hint
    from callbot.llm.factory import build_llm_from_settings
    from callbot.legacy.query_graph import QueryGraph
    from callbot.legacy.turn_classifier import LLMTurnClassifier

    qg = QueryGraph.load(GRAPH_PATH)
    clf = LLMTurnClassifier(build_llm_from_settings(Settings(), "classifier"))
    def run(case):
        cid, pending, previous, ctx, reply, kind, expected = case
        recent = (ctx + f"\nrep: {reply}" + gate_hint(qg, pending)
                  + revision_hint(qg, {"node": previous[0], "answer": previous[1]}, pending)
                  + ahead_hint(qg, qg.ahead_with_topics(pending, _AHEAD_DEPTH)))
        try:
            return case, clf.classify(reply, recent)
        except Exception:
            return case, None

    with ThreadPoolExecutor(args.workers) as ex:
        results = [r for r in ex.map(run, CASES * args.repeats) if r[1] is not None]

    worst = 0
    for name, rule in (("production", rule_production),
                       ("ignore-if-answers", rule_ignore_if_it_answers)):
        # a correction UNDONE but not re-applied is a miss too: the question is asked again
        tally = {"correction": {"correct": 0, "CORRUPT": 0, "UNCORRECTED": 0, "miss": 0},
                 "answer": {"correct": 0, "CORRUPT": 0, "miss": 0}}
        bad = []
        for case, a in results:
            cid, pending, previous, _ctx, _reply, kind, expected = case
            outcome = decide(qg, pending, previous, a.model_copy(deep=True), rule)
            verdict = score(kind, expected, outcome)
            tally[kind][verdict] += 1
            if verdict != "correct":
                bad.append((verdict, cid, outcome, (a.intent, a.revises_earlier,
                                                    a.revised_answer, a.gate_answer)))
        c, an = tally["correction"], tally["answer"]
        corrupt = c["CORRUPT"] + c["UNCORRECTED"] + an["CORRUPT"]
        print(f"{name:18s} corrections: correct {c['correct']} / CORRUPT {c['CORRUPT']} / UNCORRECTED {c['UNCORRECTED']} / miss {c['miss']}"
              f"   answers: correct {an['correct']} / CORRUPT {an['CORRUPT']} / miss {an['miss']}"
              f"   -> wrong in the record {corrupt}/{len(results)}")
        if name == "production":
            worst = corrupt
        if args.show:
            for v, cid, outcome, read in sorted(bad):
                print(f"     {v:7s} {cid:24s} {outcome}  read={read}")
    return 0 if worst == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
