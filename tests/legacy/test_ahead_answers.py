"""Answers the rep gives BEFORE the tree asks.

Live runs of the new scenarios: "there's a patient, and he's going ahead" answers two questions
and the bot re-asked the second; "access is sorted", said while the bot asked about patient
barriers, was recorded as "no patient barrier". The classifier now returns `ahead_answers` for
the upcoming questions; the manager keeps only those backed by the rep's own words, banks them,
records them when the walk reaches them - and says them back so a misreading can be corrected.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from callbot.legacy.dialogue_manager import ahead_hint, usable_ahead
from callbot.models import TurnAnalysis
from callbot.legacy.query_graph import QueryGraph
from tests.legacy.test_dialogue_graph import FakeClassifier, FakeSurfacer, _dm, _identify, _session

TREE = Path("fixtures/jnj/query_graphs/inlexzo_os.json")


@pytest.fixture(scope="module")
def qg() -> QueryGraph:
    return QueryGraph.load(TREE)


class _InlexzoSurfacer(FakeSurfacer):
    """The real INLEXZO/OS tree - the mini test tree is too shallow for answers given ahead."""

    def products_for_hcp(self, session):
        import json
        return [{"name": "INLEXZO", "followups": [], "stage": session.qg_stage or "unknown",
                 "query_graph": json.loads(TREE.read_text(encoding="utf-8"))}]


# ---- graph helpers ------------------------------------------------------------------------

def test_ahead_lists_every_branch_nearest_first(qg):
    out = qg.ahead("g_hcp_prescribing", 2)
    assert out[:2] == ["c_np_primary_barrier", "g_patient_barrier"] or \
        set(out[:2]) == {"c_np_primary_barrier", "g_patient_barrier"}
    assert "g_hcp_prescribing" not in out
    assert "g_workflow_barrier" in out and "c_patient_barrier" in out   # depth 2, both branches


def test_excluded_by_is_what_only_the_other_answers_lead_to(qg):
    banned = qg.excluded_by("g_patient_barrier", "no")
    assert "c_patient_barrier" in banned and "g_patient_barrier_resolved" in banned
    assert "g_workflow_barrier" not in banned                            # both branches rejoin


def test_the_inlexzo_tree_has_no_cycles(qg):
    assert not any(qg.on_cycle(n) for n in ("g_patient_identified", "g_workflow_barrier",
                                             "g_access_complete", "g_treatment_ongoing"))


# ---- which ahead answers are kept ---------------------------------------------------------

def _a(gate="", gate_quote="", ahead=(), intent="provide_info"):
    return TurnAnalysis(intent=intent, gate_answer=gate, gate_quote=gate_quote,
                        ahead_answers=list(ahead))


def test_an_answer_backed_by_the_reps_words_is_kept(qg):
    kept = usable_ahead(qg, qg.ahead("g_patient_identified", 3), "g_patient_identified",
                        _a("yes", "There's a patient", ["g_hcp_prescribing=yes | he's going ahead"]),
                        "There's a patient, and he's going ahead.")
    assert kept == {"g_hcp_prescribing": "yes"}


def test_no_quote_or_a_quote_not_in_the_reply_is_dropped(qg):
    offered = qg.ahead("g_patient_identified", 3)
    utt = "There's a patient, and he's going ahead."
    assert usable_ahead(qg, offered, "g_patient_identified",
                        _a("yes", "There's a patient", ["g_hcp_prescribing=yes"]), utt) == {}
    assert usable_ahead(qg, offered, "g_patient_identified",
                        _a("yes", "There's a patient", ["g_hcp_prescribing=yes | the script is written"]),
                        utt) == {}


def test_the_same_words_cannot_answer_two_questions(qg):
    """ "Yes, it's in" answered "is the script in?" and, invented, "is access sorted?" too."""
    kept = usable_ahead(qg, qg.ahead("g_rx_completed", 3), "g_rx_completed",
                        _a("yes", "Yes, it's in", ["g_access_complete=yes | it's in"]),
                        "Yes, it's in.")
    assert kept == {}


def test_a_gate_and_the_open_question_it_leads_to_may_share_words(qg):
    utt = "Their procedure room was double-booked every morning."
    kept = usable_ahead(qg, qg.ahead("g_workflow_barrier", 3), "g_workflow_barrier",
                        _a("yes", utt, ["c_workflow_barrier=answered | " + utt]), utt)
    assert kept == {"c_workflow_barrier": "answered"}


def test_no_quote_for_the_gate_means_the_whole_reply_is_its_evidence(qg):
    kept = usable_ahead(qg, qg.ahead("g_hcp_prescribing", 3), "g_hcp_prescribing",
                        _a("yes", "", ["g_rx_completed=yes | decided to go ahead with it"]),
                        "He's decided to go ahead with it.")
    assert kept == {}


def test_a_branch_the_reply_itself_ruled_out_is_dropped(qg):
    kept = usable_ahead(qg, qg.ahead("g_patient_barrier", 3), "g_patient_barrier",
                        _a("no", "No", ["g_patient_barrier_resolved=yes | she's keen"]),
                        "No, she's keen.")
    assert kept == {}


def test_an_accepted_ahead_answer_rules_out_what_lies_behind_its_other_answer(qg):
    utt = "Yes, the room was double-booked, and they've fixed that, and next step is the rota."
    kept = usable_ahead(qg, qg.ahead("g_workflow_barrier", 3), "g_workflow_barrier",
                        _a("yes", "the room was double-booked",
                           ["c_workflow_barrier=answered | the room was double-booked",
                            "g_workflow_resolved=yes | they've fixed that",
                            "c_workflow_next_action=answered | next step is the rota"]), utt)
    # "resolved: yes" rules out "next action on the barrier that stays open"
    assert kept == {"c_workflow_barrier": "answered", "g_workflow_resolved": "yes"}


def test_unoffered_nodes_and_illegal_answers_are_dropped(qg):
    utt = "Yeah, and it's booked."
    kept = usable_ahead(qg, qg.ahead("g_patient_identified", 3), "g_patient_identified",
                        _a("yes", "Yeah", ["g_insertion_scheduled=yes | it's booked",
                                           "g_hcp_prescribing=maybe | it's booked"]), utt)
    assert kept == {}


def test_the_hint_lists_upcoming_questions_and_what_the_rep_already_said(qg):
    h = ahead_hint(qg, ["g_hcp_prescribing", "c_np_primary_barrier"], {"g_hcp_prescribing": "yes"})
    assert "g_hcp_prescribing" in h and "c_np_primary_barrier" in h
    assert "rep already said: yes" in h and "ahead_answers" in h


# ---- the manager ---------------------------------------------------------------------------

def test_an_answer_given_ahead_is_recorded_without_asking_and_said_back():
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),
        TurnAnalysis(intent="provide_info", gate_answer="no", gate_quote="nothing blocking",
                     ahead_answers=["g_second=yes | the date is set"]),
    ]), surf)
    sess = _session()
    _identify(dm, sess, surf)
    action = dm.process_turn(sess, "nothing blocking, and the date is set")
    assert sess.qg_path == ["g_start:no", "g_second:yes"]
    assert sess.qg_history[-1].get("volunteered") is True
    assert action.node_id != "g_second"                   # never asked what was just said
    assert sess.qg_volunteered_now == [{"node": "g_second", "answer": "yes"}]


def test_a_banked_answer_waits_until_the_walk_reaches_it():
    """ "Access is sorted" while the bot is still on patient barriers: banked, applied when the
    walk reaches access - never asked."""
    surf = _InlexzoSurfacer()
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),
        TurnAnalysis(intent="provide_info", gate_answer="yes", gate_quote="a patient"),
        TurnAnalysis(intent="provide_info", gate_answer="yes", gate_quote="going ahead"),
        TurnAnalysis(intent="provide_info",
                     ahead_answers=["g_access_complete=yes | access is sorted"]),
        TurnAnalysis(intent="provide_info", gate_answer="no", gate_quote="no"),
        TurnAnalysis(intent="provide_info", gate_answer="no", gate_quote="no"),
        TurnAnalysis(intent="provide_info", gate_answer="yes", gate_quote="yes"),
    ]), surf)
    sess = _session()
    _identify(dm, sess, surf)
    dm.process_turn(sess, "a patient")
    dm.process_turn(sess, "going ahead")
    action = dm.process_turn(sess, "access is sorted")
    assert sess.qg_known == {"g_access_complete": "yes"}
    assert action.node_id == "g_patient_barrier"          # still asks what is pending
    dm.process_turn(sess, "no")
    dm.process_turn(sess, "no")
    action = dm.process_turn(sess, "yes")
    assert "g_access_complete:yes" in sess.qg_path
    assert action.node_id == "g_insertion_scheduled"


def test_nothing_is_banked_behind_a_pending_question_that_went_unanswered(qg):
    """Stress round 3: "he mentioned one patient who'd fit" got NO answer to "is there a
    patient?" but banked "has he decided = no" - a question that exists only behind "yes"."""
    kept = usable_ahead(qg, qg.ahead("g_patient_identified", 3), "g_patient_identified",
                        _a(ahead=["g_hcp_prescribing=no | one patient who'd fit"]),
                        "He mentioned one patient who'd fit.")
    assert kept == {}


def test_the_next_question_says_the_volunteered_answer_back():
    """A skipped question is said back ("Got it - access is sorted") so that if the bot
    misheard, the rep hears it and can correct it."""
    surf = _InlexzoSurfacer()
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),
        TurnAnalysis(intent="provide_info", gate_answer="yes", gate_quote="a patient"),
        TurnAnalysis(intent="provide_info", gate_answer="yes", gate_quote="decided"),
        TurnAnalysis(intent="provide_info", gate_answer="no", gate_quote="no"),
        TurnAnalysis(intent="provide_info", gate_answer="no", gate_quote="no"),
        TurnAnalysis(intent="provide_info", gate_answer="yes", gate_quote="Script's in",
                     ahead_answers=["g_access_complete=yes | the PA came through"]),
    ]), surf)
    sess = _session()
    _identify(dm, sess, surf)
    for line in ("a patient", "decided", "no", "no"):
        dm.process_turn(sess, line)
    action = dm.process_turn(sess, "Script's in, and the PA came through.")
    assert action.node_id == "g_insertion_scheduled"
    assert action.confirmed_line.endswith(QueryGraph.load(TREE).say("g_access_complete", "yes") + ".")
    assert action.confirmed == ""


def test_without_a_spoken_form_the_model_words_the_say_back():
    """A tree without `say` (the mini test tree): no ready line, the model says it back."""
    from callbot.legacy.dialogue_manager import sayback_line, said_back
    from tests.legacy.test_dialogue_graph import GRAPH
    mini = QueryGraph(GRAPH)
    assert sayback_line(mini, [{"node": "g_second", "answer": "yes"}], 0) == ""
    assert said_back(mini, "g_second", "yes")


def test_the_ready_line_varies_its_opener_and_joins_two_answers(qg):
    from callbot.legacy.dialogue_manager import sayback_line
    one = sayback_line(qg, [{"node": "g_rx_completed", "answer": "yes"}], 0)
    two = sayback_line(qg, [{"node": "g_patient_identified", "answer": "yes"},
                            {"node": "g_hcp_prescribing", "answer": "yes"}], 1)
    assert one == "Got it — the script's in."
    assert two.startswith("Okay — ") and ", and " in two and two.endswith(".")
    # one answer without a spoken form -> no ready line at all (never half-said)
    assert sayback_line(qg, [{"node": "g_rx_completed", "answer": "yes"},
                             {"node": "c_rx_blocker", "answer": "answered"}], 0) == ""


def test_a_ready_say_back_is_prefixed_and_the_questions_own_opener_dropped():
    from callbot.apps.api import _actions_match, _with_sayback
    from callbot.models import BotAction
    assert _with_sayback("Got it — the script's in.", "Got it—is access sorted?") ==         "Got it — the script's in. Is access sorted?"
    assert _with_sayback("Okay — the site's all set.", "is the prescription in yet?") ==         "Okay — the site's all set. Is the prescription in yet?"
    assert _with_sayback("", "Any workflow barriers?") == "Any workflow barriers?"
    plain = BotAction(kind="ASK", topic="whether access is sorted", node_id="g_access_complete")
    said = plain.model_copy(update={"confirmed_line": "Got it — the script's in."})
    assert _actions_match(said, plain)            # same pre-phrased question is reusable


def test_the_phrasing_prompt_says_it_back_and_does_not_ask_it():
    from callbot.legacy.tools.qa_cli import _bot_prompt
    sysp, _user = _bot_prompt("ASK", "he's going ahead", "", topic="patient barriers",
                              fixed_topic=True, confirmed="the HCP has decided to go ahead")
    assert "ALREADY told you" in sysp and "the HCP has decided to go ahead" in sysp


def test_correcting_an_answer_given_ahead_does_not_undo_an_unrelated_recorded_one():
    """ "Access is sorted" (banked, not yet asked), then "hang on, the PA is still pending": the
    correction is about the banked answer. Undoing the last RECORDED answer - "he has decided" -
    would take back something the rep never retracted."""
    surf = _InlexzoSurfacer()
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),
        TurnAnalysis(intent="provide_info", gate_answer="yes", gate_quote="there's a patient"),
        TurnAnalysis(intent="provide_info", gate_answer="yes", gate_quote="he's going ahead"),
        TurnAnalysis(intent="provide_info",
                     ahead_answers=["g_access_complete=yes | access is sorted"]),
        TurnAnalysis(intent="correction", revises_earlier=True, revised_answer="no",
                     ahead_answers=["g_access_complete=no | the PA is still pending"]),
    ]), surf)
    sess = _session()
    _identify(dm, sess, surf)
    dm.process_turn(sess, "there's a patient")
    dm.process_turn(sess, "he's going ahead")
    dm.process_turn(sess, "access is sorted")
    assert sess.qg_known == {"g_access_complete": "yes"}
    recorded = list(sess.qg_path)
    dm.process_turn(sess, "hang on, the PA is still pending")
    assert sess.qg_known == {"g_access_complete": "no"}
    assert sess.qg_path == recorded == ["g_patient_identified:yes", "g_hcp_prescribing:yes"]


def test_the_opener_can_carry_answers_before_the_tree_is_loaded():
    surf = FakeSurfacer()
    clf = FakeClassifier([
        TurnAnalysis(intent="provide_info", ahead_answers=["g_start=no | nothing is blocking"]),
    ])
    dm = _dm(clf, surf)
    sess = _session()
    action = dm.process_turn(sess, "Saw Dr. Smith, nothing is blocking it")
    assert "g_start" in clf.contexts[0]                   # the entry question was offered
    assert sess.qg_path == ["g_start:no"]
    assert action.node_id == "g_second"


def test_speculative_candidates_never_persist_a_stage():
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info")]), surf)
    sess = _session()
    _identify(dm, sess, surf)
    sess.qg_known = {"g_second": "yes"}
    before = list(surf.stages)
    dm.gate_candidates(sess)
    assert surf.stages == before


def test_after_a_no_restating_it_is_not_the_reason(qg):
    utt = "He hasn't actually written the script yet."
    kept = usable_ahead(qg, qg.ahead("g_rx_completed", 3), "g_rx_completed",
                        _a("no", utt, ["c_rx_blocker=answered | " + utt]), utt)
    assert kept == {}


def test_after_a_no_a_reason_in_its_own_words_is_kept(qg):
    utt = "No - the payer wants the pathology report before they'll approve."
    kept = usable_ahead(qg, qg.ahead("g_access_complete", 3), "g_access_complete",
                        _a("no", "No", ["c_access_barrier=answered | the payer wants the pathology report"]),
                        utt)
    assert kept == {"c_access_barrier": "answered"}


def test_words_answering_an_open_question_cannot_also_answer_a_later_one(qg):
    """Round 3 live: "mostly scared it'll be uncomfortable" answered "how is it being
    addressed?" and was ALSO banked as "barrier resolved: no" - ending the branch unasked."""
    utt = "Mostly scared it'll be uncomfortable going in."
    kept = usable_ahead(qg, qg.ahead("c_patient_barrier_action", 3), "c_patient_barrier_action",
                        _a(ahead=["g_patient_barrier_resolved=no | scared it'll be uncomfortable"]),
                        utt)
    assert kept == {}


def test_after_an_open_answer_nothing_else_is_taken_from_the_same_reply(qg):
    """Asked which words answered an OPEN question, the model quoted the wrong part (6/6 runs),
    so the open answer claims the whole reply. Cost: one extra question."""
    utt = "The procedure room was double-booked, but they've sorted that out now."
    kept = usable_ahead(qg, qg.ahead("c_workflow_barrier", 3), "c_workflow_barrier",
                        _a(gate_quote="they've sorted that out now",
                           ahead=["g_workflow_resolved=yes | they've sorted that out now",
                                  "c_workflow_next_action=answered | The procedure room was double-booked"]),
                        utt)
    assert kept == {}


def test_the_whole_opener_is_who_they_saw_not_an_answer(qg):
    """Round 3 live: "Done with Dr. Fulton." was banked as "treatment ongoing"."""
    entry = qg.entry("unknown")
    offered = [entry] + qg.ahead(entry, 3)
    utt = "Done with Dr. Fulton."
    assert usable_ahead(qg, offered, "", _a(ahead=[f"{entry}=yes | Done with Dr. Fulton"]), utt) == {}
    utt = "Back from Fulton's - he's got a patient and he's decided to go ahead with it."
    kept = usable_ahead(qg, offered, "", _a(ahead=[f"{entry}=yes | he's got a patient"]), utt)
    assert kept == {entry: "yes"}


def test_a_whole_reply_quoted_for_the_gate_does_not_swallow_a_distinct_ahead_answer(qg):
    """Round 8 live: gate_quote was the whole reply, so "he's going ahead" looked like the
    gate's own evidence and was dropped - and "has he decided?" was asked again."""
    utt = "There's a patient, and he's going ahead."
    kept = usable_ahead(qg, qg.ahead("g_patient_identified", 3), "g_patient_identified",
                        _a("yes", utt, ["g_hcp_prescribing=yes | he's going ahead"]), utt)
    assert kept == {"g_hcp_prescribing": "yes"}


def test_but_a_gate_quote_with_nothing_of_its_own_still_refuses_the_reuse(qg):
    kept = usable_ahead(qg, qg.ahead("g_rx_completed", 3), "g_rx_completed",
                        _a("yes", "Yes, it's in", ["g_access_complete=yes | it's in"]),
                        "Yes, it's in.")
    assert kept == {}


def test_a_second_answer_must_start_its_own_clause(qg):
    """Round 10 live: "There's a patient he's thinking about" was recorded as "holding off on
    prescribing" - one statement, not two. "There's a patient, AND he's going ahead" is two."""
    from callbot.legacy.dialogue_manager import _new_clause
    assert _new_clause("There's a patient, and he's going ahead.", "he's going ahead")
    assert _new_clause("Patient's keen, no concerns, and the site's all set up for it.",
                       "the site's all set up for it")
    assert not _new_clause("There's a patient he's thinking about.", "he's thinking about")
    utt = "There's a patient he's thinking about."
    kept = usable_ahead(qg, qg.ahead("g_patient_identified", 3), "g_patient_identified",
                        _a("yes", utt, ["g_hcp_prescribing=no | he's thinking about"]), utt)
    assert kept == {}


def test_a_bare_polarity_plus_comma_is_not_a_second_statement(qg):
    from callbot.legacy.dialogue_manager import _new_clause
    assert not _new_clause("Yes, he's got someone in mind.", "he's got someone in mind")
    assert not _new_clause("Yeah, one guy, BCG-unresponsive.", "one guy, BCG-unresponsive")
    assert _new_clause("No, and the order went in on Friday.", "the order went in on Friday")
    # a comma alone is not enough: "He's decided, he's going ahead" restates one answer, and
    # its second clause was recorded as "the script's in" (live, round 11) - so the price is
    # a genuine second fact after a bare comma, which is asked for instead
    assert not _new_clause("Script's in, the PA came through yesterday.", "the PA came through")
    assert not _new_clause("Still on it, nothing to flag.", "nothing to flag")
    assert not _new_clause("He's decided, he's going ahead.", "he's going ahead")
    # however the model splits its quotes, an inferred second gate answer is refused
    utt = "Yes, he's got someone in mind."
    kept = usable_ahead(qg, qg.ahead("g_patient_identified", 3), "g_patient_identified",
                        _a("yes", "Yes", ["g_hcp_prescribing=no | he's got someone in mind"]), utt)
    assert kept == {}
    utt = "No, and the order went in on Friday."
    kept = usable_ahead(qg, qg.ahead("g_workflow_barrier", 3), "g_workflow_barrier",
                        _a("no", "No", ["g_rx_completed=yes | the order went in on Friday"]), utt)
    assert kept == {"g_rx_completed": "yes"}


def test_filler_between_the_conjunction_and_the_quote_does_not_hide_it():
    from callbot.legacy.dialogue_manager import _new_clause
    utt = "He's got a guy he's thinking about for this. And yeah he wants to move forward for that patient."
    assert _new_clause(utt, "wants to move forward for that patient")
    assert _new_clause("Nah, she's good to go on her end. And nope, practice side is squared away.",
                       "practice side is squared away")
    assert not _new_clause("He's decided, he's going ahead.", "going ahead")
    assert not _new_clause("Yes, he's got someone in mind.", "someone in mind")


def test_when_the_quoted_words_come_first_the_rest_must_start_with_the_conjunction(qg):
    """Round 13 live: "He's got one patient he wants to start on it" - the first half was
    banked as "no patient barrier" because a quote at the start of the reply counted as its
    own statement. It is one statement; only "..., AND ..." makes two."""
    from callbot.legacy.dialogue_manager import _new_clause
    assert not _new_clause("He's got one patient he wants to start on it.", "He's got one patient")
    assert _new_clause("Access is sorted, and there's a patient he's keen on.", "Access is sorted")
    assert _new_clause("The script's in. And access is sorted.", "The script's in")
    utt = "He's got one patient he wants to start on it."
    kept = usable_ahead(qg, qg.ahead("g_patient_identified", 3), "g_patient_identified",
                        _a("yes", utt, ["g_patient_barrier=no | He's got one patient",
                                        "g_hcp_prescribing=yes | wants to start on it"]), utt)
    assert kept == {}


def test_a_comma_after_the_conjunction_is_still_the_conjunction():
    from callbot.legacy.dialogue_manager import _new_clause
    assert _new_clause("He's decided to go ahead with it. Also, patient side is fine, no issues there.",
                       "patient side is fine, no issues there")
    assert _new_clause("Nope, practice side is squared away. Also, script is done, went in yesterday.",
                       "script is done, went in yesterday")


def test_a_quote_that_begins_with_the_conjunction_is_its_own_statement():
    from callbot.legacy.dialogue_manager import _new_clause
    assert _new_clause("He's decided to go ahead with it Plus no, that side's clear.",
                       "Plus no, that side's clear")
    # a conjunction at the very start of the reply joins nothing
    assert not _new_clause("And he's going ahead with it", "And he's going ahead")


def test_an_answer_joined_with_also_is_taken(qg):
    from callbot.legacy.dialogue_manager import usable_ahead
    from callbot.models import TurnAnalysis
    utt = "He's decided to go ahead with it. Also, patient side is fine, no issues there."
    kept = usable_ahead(qg, qg.ahead("g_hcp_prescribing", 3), "g_hcp_prescribing",
                        TurnAnalysis(intent="provide_info", gate_answer="yes",
                                     gate_quote="He's decided to go ahead with it",
                                     ahead_answers=["g_patient_barrier=no | patient side is fine, no issues there"]),
                        utt)
    assert kept == {"g_patient_barrier": "no"}


def test_a_topic_may_say_what_counts_as_answered(qg):
    from callbot.legacy.dialogue_manager import ahead_hint
    assert "none" in qg.answered_gloss("t_future_patient").lower()
    assert qg.answered_gloss("c_np_primary_barrier") == ""
    h = ahead_hint(qg, ["t_future_patient", "c_np_primary_barrier"])
    fut = next(line for line in h.splitlines() if "t_future_patient" in line)
    bar = next(line for line in h.splitlines() if "c_np_primary_barrier" in line)
    # an ADDITION to the strict rule, never a replacement (a softer gloss loosened neighbours)
    assert ("for this one question only" in fut and "nothing on the horizon" in fut
            and "yes/no in other words is not it" in fut)
    assert "yes/no in other words is not it" in bar and "for this one question only" not in bar

