"""The domain team's first live feedback (2026-09-17, three calls) - each finding as a test that
fails on the defect.

  1. the debrief went on without ever checking WHO the visit was with
  2. "Not at the moment" to the ready-check was taken as a go-ahead
  3. an HCP with patients already ON treatment was walked through "has he decided?"
  4. "yes he is aware" did not count as the answer to an open question
  6. "no new patient opportunities" did not also close "any upcoming patients?"
  8. the next open question was asked although the previous reply had answered it
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from callbot.legacy.dialogue_manager import _mentions_person, _new_clause, signal_hint, usable_ahead
from callbot.models import Phase, TurnAnalysis
from callbot.legacy.query_graph import QueryGraph
from tests.legacy.test_dialogue_graph import FakeClassifier, FakeSurfacer, _dm, _session

TREE = Path("fixtures/jnj/query_graphs/inlexzo_os.json")


@pytest.fixture(scope="module")
def qg() -> QueryGraph:
    return QueryGraph.load(TREE)


class _Surfacer(FakeSurfacer):
    def products_for_hcp(self, session):
        return [{"name": "INLEXZO", "followups": [], "stage": session.qg_stage or "unknown",
                 "query_graph": json.loads(TREE.read_text(encoding="utf-8"))}]

    def hcp_name(self, session):
        return "Dr. Matthew Fulton"


def _a(**kw):
    return TurnAnalysis(**kw)


# ---- 1. the HCP is checked by name ------------------------------------------------------

def test_naming_only_the_account_gets_a_confirmation_of_the_hcp():
    surf = _Surfacer()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info"),
                             TurnAnalysis(intent="affirm")]), surf)
    sess = _session()
    action = dm.process_turn(sess, "I have met at boston medical center")
    assert action.kind == "ASK" and action.category == "confirm_hcp" and "Fulton" in action.text
    assert not sess.hcp_confirmed
    action = dm.process_turn(sess, "yes")
    assert sess.hcp_confirmed and action.node_id == "g_patient_identified"


def test_naming_the_hcp_needs_no_confirmation():
    surf = _Surfacer()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info")]), surf)
    sess = _session()
    action = dm.process_turn(sess, "I met Dr. Matthew at the Uro Group")
    assert sess.hcp_confirmed and action.node_id == "g_patient_identified"


def test_the_confirmation_is_asked_at_most_once():
    surf = _Surfacer()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info"),
                             TurnAnalysis(intent="provide_info")]), surf)
    sess = _session()
    dm.process_turn(sess, "boston medical center")
    action = dm.process_turn(sess, "the urology group downtown")
    assert sess.hcp_confirmed and action.category != "confirm_hcp"


def test_person_matching_is_fuzzy_on_either_name():
    assert _mentions_person("Dr. Matthew Fulton", "I met Dr.Matthew")
    assert _mentions_person("Dr. Matthew Fulton", "back from Fulton's")
    assert not _mentions_person("Dr. Matthew Fulton", "I have met at boston medical center")


# ---- 2. declining the ready-check postpones -----------------------------------------------

def test_declining_the_ready_check_closes_without_asking_anything():
    surf = _Surfacer()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="end_call")]), surf)
    sess = _session()
    action = dm.process_turn(sess, "Not at the moment")
    assert action.kind == "WRAP_UP" and action.final and action.category == "postpone"
    assert sess.phase == Phase.CLOSED and not sess.qg_asked


# ---- 3. patients already on treatment: the signal jump ------------------------------------

def test_the_tree_offers_the_on_treatment_signal_at_first_contact(qg):
    assert qg.signal_target("g_patient_identified", "patients_on_treatment") == "g_treatment_ongoing"
    assert "patients_on_treatment" in signal_hint(qg, "g_patient_identified")
    assert signal_hint(qg, "g_access_complete") == ""          # no transitions there


def test_a_stated_signal_jumps_the_walk_and_is_said_back():
    surf = _Surfacer()
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),
        TurnAnalysis(intent="provide_info", gate_answer="yes", gate_quote="3 active patients",
                     signal="patients_on_treatment",
                     ahead_answers=["g_hcp_prescribing=no | put on hold for a two week break"]),
    ]), surf)
    sess = _session()
    dm.process_turn(sess, "I met Dr. Fulton")
    action = dm.process_turn(sess, "Doctor has 3 active patients on INLEXZO right now. One was put on hold for a two week break.")
    assert action.node_id == "g_treatment_ongoing"
    assert sess.qg_stage == "monitoring" and ("INLEXZO", "monitoring") in surf.stages
    assert sess.qg_jumps and sess.qg_jumps[-1]["signal"] == "patients_on_treatment"
    assert "patients on INLEXZO treatment" in action.confirmed_line
    assert "(" not in action.confirmed_line                 # spoken, not written
    assert "g_hcp_prescribing:no" not in sess.qg_path      # ahead answers dropped on a jump
    assert sess.qg_known == {}


def test_the_jump_applies_on_an_adverse_event_turn_too():
    surf = _Surfacer()
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),
        TurnAnalysis(intent="provide_info", gate_answer="yes", gate_quote="3 active patients",
                     signal="patients_on_treatment", adverse_event=True),
    ]), surf)
    sess = _session()
    dm.process_turn(sess, "I met Dr. Fulton")
    action = dm.process_turn(sess, "Doctor has 3 active patients on INLEXZO; one had an AE-type concern.")
    assert action.kind == "AE_ACK" and action.node_id == "g_treatment_ongoing"
    assert sess.qg_stage == "monitoring"


def test_a_signal_the_pending_node_has_no_transition_for_is_ignored():
    surf = _Surfacer()
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),
        TurnAnalysis(intent="provide_info", gate_answer="yes"),
        TurnAnalysis(intent="provide_info", gate_answer="yes"),
        TurnAnalysis(intent="provide_info", gate_answer="no", signal="patients_on_treatment"),
    ]), surf)
    sess = _session()
    dm.process_turn(sess, "I met Dr. Fulton")
    dm.process_turn(sess, "there's a patient")
    dm.process_turn(sess, "he's going ahead")
    action = dm.process_turn(sess, "nothing on the patient side")
    assert action.node_id == "g_workflow_barrier" and not sess.qg_jumps


# ---- 3b. the clause locator matches the quote's lead, not its first two words ----------

def test_the_quote_is_located_by_its_lead_not_two_words():
    utt = ("Doctor has 3 active patients on INLEXZO right now. One of those patients was put on "
           "hold for a two week break because of tolerability concerns, but the patient has resumed.")
    assert not _new_clause(utt, "the patient was put on hold for a two week break")
    assert _new_clause(utt, "the patient has resumed")


# ---- 4. an affirmation answers an open question ------------------------------------------

def test_yes_he_is_aware_answers_the_awareness_topic():
    surf = _Surfacer()
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),
        TurnAnalysis(intent="provide_info", gate_answer="no", gate_quote="no new patients"),
        TurnAnalysis(intent="affirm"),
    ]), surf)
    sess = _session()
    dm.process_turn(sess, "I met Dr. Fulton")
    dm.process_turn(sess, "no new patients for it")
    action = dm.process_turn(sess, "yes He is aware of Inlexzo")
    assert "t_awareness:answered" in sess.qg_path and action.node_id == "t_eligible_profile"


# ---- 6. a discovery topic may share the gate's evidence ----------------------------------

def test_no_new_patient_opportunities_also_closes_future_patients(qg):
    utt = "He does not have any new patient opportunities for INLEXZO, but there was no active case today."
    offered = qg.ahead_with_topics("g_patient_identified", 3)
    assert "t_future_patient" in offered                   # the whole discovery chain is offered
    kept = usable_ahead(qg, offered, "g_patient_identified",
                        _a(intent="provide_info", gate_answer="no", gate_quote=utt,
                           ahead_answers=["t_future_patient=answered | does not have any new patient opportunities"]),
                        utt)
    assert kept == {"t_future_patient": "answered"}


# ---- 8. the next open question may take part of an open question's reply -----------------

def test_the_drill_down_reply_can_answer_the_next_action_too(qg):
    utt = ("The practice manager and billing team are handling it. They are waiting on the "
           "payer response before scheduling.")
    kept = usable_ahead(qg, qg.ahead("c_np_drilldown", 3), "c_np_drilldown",
                        _a(intent="provide_info",
                           ahead_answers=["c_np_next_action=answered | The practice manager and billing team are handling it"]),
                        utt)
    assert kept == {"c_np_next_action": "answered"}


def test_but_only_the_immediate_next_open_question_and_never_a_gate(qg):
    utt = "Mostly scared it'll be uncomfortable going in."
    kept = usable_ahead(qg, qg.ahead("c_patient_barrier_action", 3), "c_patient_barrier_action",
                        _a(intent="provide_info",
                           ahead_answers=["g_patient_barrier_resolved=no | scared it'll be uncomfortable"]),
                        utt)
    assert kept == {}
