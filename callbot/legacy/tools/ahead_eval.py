"""Answers given AHEAD of the tree — accuracy, false positives and latency cost.

    python -m callbot.legacy.tools.ahead_eval                 # classifier role from .env, 3 repeats
    python -m callbot.legacy.tools.ahead_eval --repeats 5 --out ahead.json

Reps do not answer one question at a time: "there's a patient and he's going ahead" answers two
tree questions; "access is sorted" can come while the bot is still asking about patient
barriers. The classifier is shown the questions coming up (`dialogue_manager.ahead_hint`) and
returns `ahead_answers`. Two things can go wrong, and both are scored:

  * a miss      - the rep said it, and the bot will ask again
  * an invention - the rep did NOT say it ("he's going ahead" does not mean "no patient
                   barriers"), and a question is silently answered for them. This is the worse
                   error: a skipped question is recoverable, an invented answer is not.

Each case runs twice - with and without the look-ahead list - so the latency cost of the
longer context is measured on the same cases, and so is any effect on the pending gate read.
The context strings are the production ones (gate_hint, revision_hint, ahead_hint).
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor

GRAPH_PATH = "fixtures/jnj/query_graphs/inlexzo_os.json"
GREETING = "Hi Carlos—ready to capture your call notes for the visit?"

# pending: the node the bot just asked ("" = the opener, before the tree is loaded)
# gate: expected gate_answer for a pending gate ("" = does not answer it)
# ahead: the exact set of "node=answer" the reply states for LATER questions
# known: answers the rep gave ahead on an earlier turn
CASES: list[dict] = [
    # ---- the rep answers ahead ----
    {"id": "patient_and_decided", "pending": "g_patient_identified",
     "bot": "Any patient you're considering for INLEXZO?",
     "rep": "There's a patient, and he's going ahead.",
     "gate": "yes", "ahead": {"g_hcp_prescribing=yes"}},
    {"id": "names_the_workflow_barrier", "pending": "g_workflow_barrier",
     "bot": "Any workflow or practice barriers to getting started?",
     "rep": "Their procedure room was double-booked every morning.",
     "gate": "yes", "ahead": {"c_workflow_barrier=answered"}},
    {"id": "access_while_on_patient", "pending": "g_patient_barrier",
     "bot": "Anything on the patient side that might hold things up?",
     "rep": "Yeah access is sorted.",
     "gate": "", "ahead": {"g_access_complete=yes"}},
    {"id": "barrier_and_fixed", "pending": "c_workflow_barrier",
     "bot": "What's the main workflow barrier there?",
     "rep": "They moved the slots around last week so that's fixed now.",
     "gate": "", "ahead": {"g_workflow_resolved=yes"}},
    {"id": "script_and_pa", "pending": "g_rx_completed",
     "bot": "So is the prescription or order in yet?",
     "rep": "Script's in, and the PA came through yesterday.",
     "gate": "yes", "ahead": {"g_access_complete=yes"}},
    {"id": "decided_and_keen", "pending": "g_hcp_prescribing",
     "bot": "Has he decided to go ahead with INLEXZO for that patient?",
     "rep": "Yes, and the patient's keen, no worries on her side.",
     "gate": "yes", "ahead": {"g_patient_barrier=no"}},
    {"id": "approved_and_booked", "pending": "g_access_complete",
     "bot": "Is access all sorted on your end?",
     "rep": "All approved, and it's booked for the 14th.",
     "gate": "yes", "ahead": {"g_insertion_scheduled=yes"}},
    {"id": "no_script_and_why", "pending": "g_rx_completed",
     "bot": "So is the prescription or order in yet?",
     "rep": "Not yet, he wants the benefits check done before he writes it.",
     "gate": "no", "ahead": {"c_rx_blocker=answered"}},
    {"id": "opener_with_content", "pending": "",
     "bot": GREETING,
     "rep": "Back from Fulton's - he's got a patient he's decided to start on it.",
     "gate": "", "ahead": {"g_patient_identified=yes", "g_hcp_prescribing=yes"}},
    # ---- nothing ahead: must NOT invent answers ----
    {"id": "decided_only", "pending": "g_hcp_prescribing",
     "bot": "Has he decided to go ahead with INLEXZO for that patient?",
     "rep": "He's decided to go ahead with it.", "gate": "yes", "ahead": set()},
    {"id": "someone_in_mind", "pending": "g_patient_identified",
     "bot": "Any patient you're considering for INLEXZO?",
     "rep": "Yes, he's got someone in mind.", "gate": "yes", "ahead": set()},
    # "the PA" IS the access barrier - asked "what's the barrier?" the rep would say "I just
    # told you". Accepted, not required.
    {"id": "pa_waiting", "pending": "g_access_complete",
     "bot": "Is access all sorted on your end?",
     "rep": "Still waiting on the PA.", "gate": "no", "ahead": set(),
     "acceptable": {"c_access_barrier=answered"}},
    {"id": "patient_keen", "pending": "g_patient_barrier",
     "bot": "Anything on the patient side that might hold things up?",
     "rep": "No, she's keen.", "gate": "no", "ahead": set()},
    {"id": "site_all_set", "pending": "g_workflow_barrier",
     "bot": "Any workflow or practice barriers to getting started?",
     "rep": "Nope, the site's all set.", "gate": "no", "ahead": set()},
    {"id": "not_booked", "pending": "g_insertion_scheduled",
     "bot": "So do you have the insertion date locked in yet?",
     "rep": "Not yet.", "gate": "no", "ahead": set()},
    # a yes/no restated in other words does not describe the barrier (live run: "he hasn't
    # actually written the script yet" was recorded as answering "what's holding it up?")
    {"id": "no_restated_not_a_reason", "pending": "g_rx_completed",
     "bot": "So is the prescription or order in yet?",
     "rep": "He hasn't actually written the script yet.", "gate": "no", "ahead": set()},
    {"id": "access_not_sorted_restated", "pending": "g_access_complete",
     "bot": "Is access all sorted on your end?",
     "rep": "No, access isn't sorted yet.", "gate": "no", "ahead": set()},
    # live (round 3, patient_anxious): an answer to an OPEN question reused as a later answer
    {"id": "open_answer_not_reused", "pending": "c_patient_barrier_action",
     "bot": "Got it - how is that being addressed, and what's the next step?",
     "rep": "Mostly scared it'll be uncomfortable going in.", "gate": "", "ahead": set()},
    {"id": "open_answer_and_resolved", "pending": "c_workflow_barrier",
     "bot": "What's the main workflow barrier there?",
     "rep": "The procedure room was double-booked, but they've sorted that out now.",
     "gate": "", "ahead": {"g_workflow_resolved=yes"}},
    # live (round 3, answers_in_one_breath): the reply is all about LATER questions. KNOWN
    # LIMITATION - the pending gate is misread "yes" (as access_while_on_patient, which misreads
    # with or without the look-ahead list). Subtracting the ahead quotes' words from the gate's
    # evidence was tried and reverted: it trusts the ahead quotes, the unreliable part, and
    # took inventions from 3/132 to 10/135.
    {"id": "all_about_later_questions", "pending": "g_workflow_barrier",
     "bot": "Any workflow or practice barriers to getting started?",
     "rep": "The script went in on Monday, but the prior auth is still sitting with the payer.",
     "gate": "", "ahead": {"g_rx_completed=yes", "g_access_complete=no"}},
    # live (round 3, treatment_adjusted): the whole opener quoted as an answer
    {"id": "opener_is_only_who", "pending": "", "bot": GREETING,
     "rep": "Done with Dr. Fulton.", "gate": "", "ahead": set()},
    {"id": "plain_opener", "pending": "", "bot": GREETING,
     "rep": "Back from Fulton's.", "gate": "", "ahead": set()},
    # ---- HELD OUT 1: written after the prompt rules were tuned. Their raw output was then
    # inspected to fix the answer FORMAT, so they are no longer fully unseen - see batch 2. ----
    {"id": "h_booked_and_done", "batch": "heldout1", "pending": "g_insertion_scheduled",
     "bot": "So do you have the insertion date locked in yet?",
     "rep": "Yep, and she actually had it done on Monday.",
     "gate": "yes", "ahead": {"g_insertion_occurred=yes"}},
    {"id": "h_payer_wants_report", "batch": "heldout1", "pending": "g_access_complete",
     "bot": "Is access all sorted on your end?",
     "rep": "No - the payer wants the pathology report before they'll approve.",
     "gate": "no", "ahead": {"c_access_barrier=answered"}},
    {"id": "h_worried_and_plan", "batch": "heldout1", "pending": "g_patient_barrier",
     "bot": "Anything on the patient side that might hold things up?",
     "rep": "Yes, she's worried about the catheter, so he's walking her through it next week.",
     "gate": "yes", "ahead": {"c_patient_barrier=answered", "c_patient_barrier_action=answered"}},
    {"id": "h_ongoing_nothing_to_flag", "batch": "heldout1", "pending": "g_treatment_ongoing",
     "bot": "How's treatment going - still on it?",
     "rep": "Still on it, nothing to flag.",
     "gate": "ongoing", "ahead": {"g_anything_notable=no"}},
    {"id": "h_wants_data", "batch": "heldout1", "pending": "g_hcp_prescribing",
     "bot": "Has he decided to go ahead with INLEXZO for that patient?",
     "rep": "No, he wants to see more long-term data first.",
     "gate": "no", "ahead": {"c_np_primary_barrier=answered"}},
    {"id": "h_no_barrier_order_in", "batch": "heldout1", "pending": "g_workflow_barrier",
     "bot": "Any workflow or practice barriers to getting started?",
     "rep": "No, and the order went in on Friday.",
     "gate": "no", "ahead": {"g_rx_completed=yes"}},
    {"id": "h_its_in", "batch": "heldout1", "pending": "g_rx_completed",
     "bot": "So is the prescription or order in yet?",
     "rep": "Yes, it's in.", "gate": "yes", "ahead": set()},
    {"id": "h_done_last_thursday", "batch": "heldout1", "pending": "g_insertion_occurred",
     "bot": "So has the insertion been done already?",
     "rep": "Yes, last Thursday.", "gate": "yes", "ahead": set()},
    {"id": "h_coverage_through", "batch": "heldout1", "pending": "g_access_complete",
     "bot": "Is access all sorted on your end?",
     "rep": "Yeah, coverage came through.", "gate": "yes", "ahead": set()},
    {"id": "h_not_right_now", "batch": "heldout1", "pending": "g_patient_identified",
     "bot": "Any patient you're considering for INLEXZO?",
     "rep": "Not right now, no.", "gate": "no", "ahead": set()},
    {"id": "h_not_resolved_yet", "batch": "heldout1", "pending": "g_workflow_resolved",
     "bot": "Got it - any movement on that workflow issue?",
     "rep": "Not yet.", "gate": "no", "ahead": set()},
    {"id": "h_going_ahead_with_him", "batch": "heldout1", "pending": "g_hcp_prescribing",
     "bot": "Has he decided to go ahead with INLEXZO for that patient?",
     "rep": "Yeah he's going to use it for him.", "gate": "yes", "ahead": set()},
    # ---- HELD OUT 2: written after every change above; never inspected before scoring ----
    {"id": "h2_in_and_on_board", "batch": "heldout2", "pending": "g_hcp_prescribing",
     "bot": "Has he decided to go ahead with INLEXZO for that patient?",
     "rep": "Yep he's in, and the patient's totally on board.",
     "gate": "yes", "ahead": {"g_patient_barrier=no"}},
    {"id": "h2_ready_and_clinic_fine", "batch": "heldout2", "pending": "g_patient_barrier_resolved",
     "bot": "So is the patient good to go now?",
     "rep": "Yeah she's ready now, and the clinic side's fine too.",
     "gate": "yes", "ahead": {"g_workflow_barrier=no"}},
    {"id": "h2_not_yet_got_sick", "batch": "heldout2", "pending": "g_insertion_occurred",
     "bot": "So has the insertion been done already?",
     "rep": "Not yet - she got sick so they pushed it.",
     "gate": "no", "ahead": {"c_insertion_blocker=answered"}},
    {"id": "h2_stopped_why", "batch": "heldout2", "pending": "g_treatment_ongoing",
     "bot": "How's treatment going - still on it?",
     "rep": "They stopped it after the second cycle, she couldn't tolerate the instillations.",
     "gate": "discontinued", "ahead": {"c_discontinuation_reason=answered"}},
    {"id": "h2_trained_staff", "batch": "heldout2", "pending": "g_workflow_barrier",
     "bot": "Any workflow or practice barriers to getting started?",
     "rep": "Yes, they don't have anyone trained to place it yet.",
     "gate": "yes", "ahead": {"c_workflow_barrier=answered"}},
    {"id": "h2_opener_no_patient", "batch": "heldout2", "pending": "", "bot": GREETING,
     "rep": "Just saw Fulton, no patients for it right now.",
     "gate": "", "ahead": {"g_patient_identified=no"}},
    {"id": "h2_orders_in", "batch": "heldout2", "pending": "g_rx_completed",
     "bot": "So is the prescription or order in yet?",
     "rep": "Order's in.", "gate": "yes", "ahead": set()},
    {"id": "h2_one_guy", "batch": "heldout2", "pending": "g_patient_identified",
     "bot": "Any patient you're considering for INLEXZO?",
     "rep": "Yeah, one guy, BCG-unresponsive.", "gate": "yes", "ahead": set()},
    {"id": "h2_approved_tuesday", "batch": "heldout2", "pending": "g_access_complete",
     "bot": "Is access all sorted on your end?",
     "rep": "Approved on Tuesday.", "gate": "yes", "ahead": set()},
    # "booked for the 3rd" arguably also says it hasn't happened yet: accepted, not required
    {"id": "h2_booked_for_the_3rd", "batch": "heldout2", "pending": "g_insertion_scheduled",
     "bot": "So do you have the insertion date locked in yet?",
     "rep": "Booked for the 3rd.", "gate": "yes", "ahead": set(),
     "acceptable": {"g_insertion_occurred=no"}},
    {"id": "h2_nervous_only", "batch": "heldout2", "pending": "g_patient_barrier",
     "bot": "Anything on the patient side that might hold things up?",
     "rep": "Yeah, she's pretty nervous.",
     "gate": "yes", "ahead": {"c_patient_barrier=answered"}},
    # ---- live (stress on merged code): a WORRY volunteered ahead was read as "no barrier" ----
    {"id": "h3_decided_and_worried", "batch": "heldout3", "pending": "g_hcp_prescribing",
     "bot": "Has he decided to go ahead with INLEXZO for that patient?",
     "rep": "He's decided to go ahead with it. And he's worried about what the insertion involves.",
     "gate": "yes", "ahead": {"g_patient_barrier=yes"},
     "acceptable": {"c_patient_barrier=answered"}},
    {"id": "h3_keen_but_nervous", "batch": "heldout3", "pending": "g_hcp_prescribing",
     "bot": "Has he decided to go ahead with INLEXZO for that patient?",
     "rep": "Yes, though the patient is nervous about the catheter.",
     "gate": "yes", "ahead": {"g_patient_barrier=yes"},
     "acceptable": {"c_patient_barrier=answered"}},
    # ---- live (round 10): one statement about a patient is not also a decision ----
    {"id": "h3_patient_thinking_about", "batch": "heldout3", "pending": "g_patient_identified",
     "bot": "Any patient you're considering for INLEXZO?",
     "rep": "There's a patient he's thinking about.", "gate": "yes", "ahead": set()},
    {"id": "h3_patient_lining_up", "batch": "heldout3", "pending": "g_patient_identified",
     "bot": "Any patient you're considering for INLEXZO?",
     "rep": "There's a patient he's lining up for it.", "gate": "yes", "ahead": set()},
    {"id": "h3_patient_wants_to_start", "batch": "heldout3", "pending": "g_patient_identified",
     "bot": "Any patient you're considering for INLEXZO?",
     "rep": "He's got one patient he wants to start on it.", "gate": "yes", "ahead": set(),
     "acceptable": {"g_hcp_prescribing=yes"}},
    # ---- stress-bank shape: two sentences joined by "And" plus filler ----
    {"id": "h3_and_yeah_move_forward", "batch": "heldout3", "pending": "g_patient_identified",
     "bot": "Any patient you're considering for INLEXZO?",
     "rep": "He's got a guy he's thinking about for this. And yeah he wants to move forward for that patient.",
     "gate": "yes", "ahead": {"g_hcp_prescribing=yes"}},
    {"id": "h3_and_nope_squared_away", "batch": "heldout3", "pending": "g_patient_barrier",
     "bot": "Anything on the patient side that might hold things up?",
     "rep": "Nah, she's good to go on her end. And nope, practice side is squared away.",
     "gate": "no", "ahead": {"g_workflow_barrier=no"}},
    # ---- domain team feedback, 2026-09-17 (three live calls) ----
    {"id": "d_three_active_patients", "batch": "domain", "pending": "g_patient_identified",
     "bot": "Is there a patient being considered for INLEXZO?",
     "rep": "Doctor has 3 active patients on INLEXZO right now. One of those patients was put on hold for a two week break because of tolerability concerns and an AE-type concern, but the patient has resumed therapy. The other active patients are continuing without new issues.",
     "gate": "yes", "ahead": set(), "signal": "patients_on_treatment"},
    {"id": "d_interested_formulary_hold", "batch": "domain", "pending": "g_patient_identified",
     "bot": "Any patient currently being considered for INLEXZO?",
     "rep": "Doctor has one possible INLEXZO patient. The patient is BCG-unresponsive, but the main issue right now is formulary approval review. The HCP sounded interested, but the office was not ready to put anything on the calendar until that step is clearer.",
     "gate": "yes", "ahead": set(),
     "acceptable": {"c_np_primary_barrier=answered", "g_patient_barrier=no", "g_workflow_barrier=no"}},
    {"id": "d_no_new_patients", "batch": "domain", "pending": "g_patient_identified",
     "bot": "Got it - any patient currently being considered for INLEXZO?",
     "rep": "He does not have any new patient opportunities for INLEXZO, but there was no active case or insertion to capture today.",
     "gate": "no", "ahead": {"t_future_patient=answered"}, "acceptable": {"t_future_barriers=answered"}},
    {"id": "d_drilldown_names_next_action", "batch": "domain", "pending": "c_np_drilldown",
     "bot": "Can you clarify the formulary approval review specifics - who is involved and since when is it on hold?",
     "rep": "The practice manager and billing team are handling it. I do not have the exact date it went on hold, but it has been pending since the initial PA submission for the first commercial cases. They are waiting on the payer response before scheduling.",
     "gate": "", "ahead": {"c_np_next_action=answered"}},
    # ---- how reps talk: long, multi-clause replies in the domain team's register ----
    {"id": "r_keen_but_pt_committee", "batch": "domain", "pending": "g_patient_identified",
     "bot": "Any patient being considered for INLEXZO?",
     "rep": "There's a patient he's keen on, but he wants to see what P&T says before doing anything.",
     "gate": "yes", "ahead": set(), "acceptable": {"c_np_primary_barrier=answered"}},
    {"id": "r_likes_data_first_case", "batch": "domain", "pending": "g_patient_identified",
     "bot": "Any patient being considered for INLEXZO?",
     "rep": "He's got someone who'd fit and he likes the data, but he wants to see how his colleague's first case goes before he commits.",
     "gate": "yes", "ahead": set(), "acceptable": {"c_np_primary_barrier=answered"}},
    {"id": "r_execution_monologue", "batch": "domain", "pending": "g_patient_identified",
     "bot": "Any patient being considered for INLEXZO?",
     "rep": "He's got a patient, he's decided, patient's fine with it, site's ready, the script went in Monday, PA came back approved yesterday, and they've pencilled in the 14th.",
     "gate": "yes", "ahead": set(),           # comma-joined clauses are not taken (limit)
     "acceptable": {"g_hcp_prescribing=yes", "g_patient_barrier=no", "g_workflow_barrier=no",
                    "g_rx_completed=yes", "g_access_complete=yes", "g_insertion_scheduled=yes"}},
    {"id": "r_barrier_and_next_action", "batch": "domain", "pending": "g_workflow_barrier",
     "bot": "Any workflow or practice barriers to getting started?",
     "rep": "Their nurse isn't trained on the insertion yet, so they've booked an OCE session for next week.",
     "gate": "yes", "ahead": {"c_workflow_barrier=answered"}, "acceptable": {"c_workflow_next_action=answered"}},
    {"id": "r_one_sentence_discovery", "batch": "domain", "pending": "g_patient_identified",
     "bot": "Any patient being considered for INLEXZO?",
     "rep": "No patients for it at the moment, nothing on the horizon either, and he knows the product well.",
     "gate": "no", "ahead": {"t_future_patient=answered", "t_awareness=answered"},
     "acceptable": {"t_future_barriers=answered"}},
    {"id": "r_started_last_month_schedule", "batch": "domain", "pending": "g_patient_identified",
     "bot": "Any patient being considered for INLEXZO?",
     "rep": "She started someone on INLEXZO last month and they've had to shift the instillation schedule around his travel.",
     "gate": "", "ahead": set(), "signal": "patients_on_treatment"},
    {"id": "r_active_case_irritation", "batch": "domain", "pending": "g_patient_identified",
     "bot": "Any patient being considered for INLEXZO?",
     "rep": "We've got an active case there; he had some bladder irritation after the second instillation but he's carried on.",
     "gate": "", "ahead": set(), "signal": "patients_on_treatment"},
    {"id": "r_two_on_it_already", "batch": "domain", "pending": "g_patient_identified",
     "bot": "Any patient being considered for INLEXZO?",
     "rep": "He's got two patients on it already, both doing fine.",
     "gate": "", "ahead": set(), "signal": "patients_on_treatment"},
    # stress on 3384df2: the sim's joiners ". Also, " and " Plus " and a polarity slip
    {"id": "r_going_fine_and_nothing_worth_flagging", "batch": "domain", "pending": "g_treatment_ongoing",
     "bot": "How is treatment going for those patients - ongoing as planned, modified, or stopped?",
     "rep": "He's a couple weeks in, going fine And nothing worth flagging.",
     "gate": "ongoing", "ahead": {"g_anything_notable=no"}},
    {"id": "r_decided_also_patient_side_fine", "batch": "domain", "pending": "g_hcp_prescribing",
     "bot": "Has he decided to go ahead with INLEXZO for that patient?",
     "rep": "He's decided to go ahead with it. Also, patient side is fine, no issues there.",
     "gate": "yes", "ahead": {"g_patient_barrier=no"}},
    {"id": "r_decided_plus_that_side_clear", "batch": "domain", "pending": "g_hcp_prescribing",
     "bot": "Has he decided to go ahead with INLEXZO for that patient?",
     "rep": "He's decided to go ahead with it Plus no, that side's clear.",
     # ahead of the patient-side question "that side" is ambiguous: taking it is fine, not
     # taking it is fine; the decision's words under another node (seen: g_rx_completed) is not
     "gate": "yes", "ahead": set(), "acceptable": {"g_patient_barrier=no"}},
    # ---- a contradiction of something said ahead ----
    {"id": "corrects_ahead_access", "pending": "g_patient_barrier",
     "bot": "Anything on the patient side that might hold things up?",
     "rep": "Hang on, no, I got that wrong - the prior auth is still pending.",
     "known": {"g_access_complete": "yes"},
     "gate": "", "ahead": {"g_access_complete=no"}},
]


def _offer(qg, case: dict) -> list[str]:
    from callbot.legacy.dialogue_manager import _AHEAD_DEPTH
    if case["pending"]:
        nodes = qg.ahead_with_topics(case["pending"], _AHEAD_DEPTH)
    else:
        entry = qg.entry("unknown")
        nodes = [entry] + qg.ahead_with_topics(entry, _AHEAD_DEPTH)
    return [n for n in nodes if not qg.ask_always(n)]   # `volunteerable` filters per answer inside usable_ahead


def _context(qg, case: dict, with_ahead: bool) -> str:
    from callbot.legacy.dialogue_manager import ahead_hint, gate_hint, signal_hint
    ctx = f"bot: {case['bot']}\nrep: {case['rep']}"
    if case["pending"] and qg.is_gate(case["pending"]):
        ctx += gate_hint(qg, case["pending"])
    if with_ahead:
        ctx += ahead_hint(qg, _offer(qg, case), case.get("known"))
        ctx += signal_hint(qg, case["pending"] or qg.entry("unknown"))
    return ctx


def _score(qg, case: dict, a) -> dict:
    from callbot.legacy.dialogue_manager import usable_ahead
    # exactly what the manager banks: offered, legal, still reachable after this reply
    if (a.signal or "") != case.get("signal", ""):
        # a signal jump makes the ahead answers moot; a MISSED signal walks the wrong branch
        return {"got_ahead": [], "missed": [f"signal={case.get('signal') or '(none)'}"],
                "invented": ([f"signal={a.signal}"] if a.signal else []),
                "gate_got": a.gate_answer or "",
                "gate_ok": (a.gate_answer or "") == case["gate"] or not qg.is_gate(case["pending"])}
    kept = {} if a.signal else usable_ahead(qg, _offer(qg, case), case["pending"], a, case["rep"])
    got = {f"{n}={v}" for n, v in kept.items()}
    want = case["ahead"]
    return {"got_ahead": sorted(got), "missed": sorted(want - got),
            "invented": sorted(got - want - case.get("acceptable", set())),
            "gate_got": a.gate_answer or "",
            # a returned signal makes the walk JUMP: whatever the gate read, it is not used
            "gate_ok": ((a.gate_answer or "") == case["gate"] or not qg.is_gate(case["pending"])
                        or bool(a.signal))}


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--out", default="")
    ap.add_argument("--only", default="", help="comma-separated case ids")
    ap.add_argument("--show", action="store_true", help="print what the model returned, per run")
    args = ap.parse_args()
    cases = [c for c in CASES if not args.only or c["id"] in args.only.split(",")]

    from callbot.config import Settings
    from callbot.llm.factory import build_llm_from_settings
    from callbot.legacy.query_graph import QueryGraph
    from callbot.legacy.turn_classifier import LLMTurnClassifier

    st = Settings()
    qg = QueryGraph.load(GRAPH_PATH)
    clf = LLMTurnClassifier(build_llm_from_settings(st, "classifier"))

    def run(job):
        case, with_ahead = job
        t0 = time.perf_counter()
        a = clf.classify(case["rep"], _context(qg, case, with_ahead))
        return case, with_ahead, a, (time.perf_counter() - t0) * 1000.0

    jobs = [(c, w) for _ in range(args.repeats) for c in cases for w in (True, False)]
    with ThreadPoolExecutor(args.workers) as ex:
        results = list(ex.map(run, jobs))

    rows = []
    for case, with_ahead, a, ms in results:
        rows.append({"case": case["id"], "with_ahead": with_ahead, "ms": round(ms),
                     **(_score(qg, case, a) if with_ahead else
                        {"gate_got": a.gate_answer or "",
                         "gate_ok": (a.gate_answer or "") == case["gate"]
                         or not qg.is_gate(case["pending"])})})
        if args.show and with_ahead:
            sc = rows[-1]
            print(f"[{case['id']}] gate={a.gate_answer!r} quote={a.gate_quote!r} signal={a.signal!r}\n"
                  f"    model ahead : {a.ahead_answers}\n"
                  f"    kept {sc.get('got_ahead')}  missed {sc.get('missed')}  invented {sc.get('invented')}")

    on = [r for r in rows if r["with_ahead"]]
    off = [r for r in rows if not r["with_ahead"]]
    pos = [r for r in on if next(c for c in cases if c["id"] == r["case"])["ahead"]]
    missed = sum(1 for r in pos if r["missed"])
    invented = sum(1 for r in on if r["invented"])
    print("case                        stated ahead (per run)          invented   gate")
    for c in cases:
        rs = [r for r in on if r["case"] == c["id"]]
        exact = sum(1 for r in rs if not r["missed"] and not r["invented"])
        inv = sorted({x for r in rs for x in r["invented"]})
        gate = sum(1 for r in rs if r["gate_ok"])
        print(f"  {'ok ' if exact == len(rs) and gate == len(rs) else 'BAD'} {c['id']:26s} "
              f"exact {exact}/{len(rs)}   {', '.join(inv) or '-':28s} {gate}/{len(rs)}")
    p50 = lambda xs: statistics.median(xs) if xs else 0.0          # noqa: E731
    print(f"\nahead answers : missed on {missed}/{len(pos)} runs that stated one; "
          f"invented on {invented}/{len(on)} runs")
    batch = {c["id"]: c.get("batch", "tuned") for c in cases}
    for name in ("tuned", "heldout1", "heldout2", "heldout3", "domain"):
        label, pick = f"  {name:9s}", (lambda r, n=name: batch[r["case"]] == n)
        sub_on = [r for r in on if pick(r)]
        sub_pos = [r for r in pos if pick(r)]
        if not sub_on:
            continue
        print(f"{label}: missed {sum(1 for r in sub_pos if r['missed'])}/{len(sub_pos)}, "
              f"invented {sum(1 for r in sub_on if r['invented'])}/{len(sub_on)}, "
              f"gate {sum(r['gate_ok'] for r in sub_on)}/{len(sub_on)}")
    print(f"gate read     :{sum(r['gate_ok'] for r in on)}/{len(on)} with look-ahead, "
          f"{sum(r['gate_ok'] for r in off)}/{len(off)} without")
    print(f"latency p50   : {p50([r['ms'] for r in on]):,.0f} ms with look-ahead, "
          f"{p50([r['ms'] for r in off]):,.0f} ms without")
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(rows, fh, indent=1)
    return 0 if invented == 0 and missed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
