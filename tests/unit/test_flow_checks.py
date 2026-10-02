"""The behavioural checks must FAIL on the defects they exist to catch.

These checks were added after a live run found six defects the stress harness had passed —
its checks could not fail on them. So each test here builds a call that exhibits one defect and
asserts the check flags it, alongside a clean call it must pass. A check that can't fail is
worse than no check: it reports safety that isn't there.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from callbot.apps import flow_checks as fc
from callbot.legacy.query_graph import QueryGraph

TREE = Path("fixtures/jnj/query_graphs/inlexzo_os.json")


@pytest.fixture(scope="module")
def qg() -> QueryGraph:
    return QueryGraph.load(TREE)


def row(rep="", bot="", kind="ASK", asked="", node="", path=None, **kw):
    return {"rep": rep, "bot": bot, "kind": kind, "asked": asked, "node": node,
            "path": path or [], **kw}


# ---- B: contradicted branch -----------------------------------------------------------

def test_excluded_nodes_are_those_behind_the_answer_not_given(qg):
    banned = fc.excluded_by_answers(qg, {"g_hcp_prescribing": "yes"})
    assert "c_np_primary_barrier" in banned          # the not-prescribing branch
    assert "g_patient_barrier" not in banned         # the branch the rep chose


def test_branches_that_rejoin_are_not_contradictions(qg):
    # patient_barrier: no -> workflow directly; yes -> ... resolved:yes -> workflow too
    banned = fc.excluded_by_answers(qg, {"g_patient_barrier": "no"})
    assert "g_workflow_barrier" not in banned
    assert "c_patient_barrier" in banned


def test_flags_asking_what_the_rep_ruled_out(qg):
    rows = [row(node="g_hcp_prescribing"), row(node="c_np_primary_barrier")]
    ok, detail = fc.check_no_contradicted_branch(rows, qg, {"g_hcp_prescribing": "yes"})
    assert not ok and "c_np_primary_barrier" in detail


def test_judges_each_turn_by_what_had_been_said_so_far(qg):
    """Asking the yes-branch BEFORE the rep corrected to no is not a contradiction."""
    rows = [row(node="g_patient_barrier", answers_so_far={"g_hcp_prescribing": "yes"}),
            row(node="c_np_primary_barrier", answers_so_far={"g_hcp_prescribing": "no"})]
    ok, _ = fc.check_no_contradicted_branch(rows, qg, {"g_hcp_prescribing": "no"})
    assert ok


# ---- A: pending question survives interruptions ----------------------------------------

def test_flags_an_interruption_that_drops_the_pending_question():
    rows = [row(asked="g_patient_identified"),
            row(kind="DECLINE", asked="")]           # the decline let go of it
    ok, detail = fc.check_pending_survives_interruptions(rows)
    assert not ok and "g_patient_identified" in detail


def test_passes_when_the_interruption_keeps_it():
    rows = [row(asked="g_patient_identified"),
            row(kind="DECLINE", asked="g_patient_identified")]
    assert fc.check_pending_survives_interruptions(rows)[0]


def test_a_normal_answer_moving_on_is_not_an_interruption():
    rows = [row(asked="g_patient_identified"), row(kind="ASK", asked="g_hcp_prescribing")]
    assert fc.check_pending_survives_interruptions(rows)[0]


# ---- D: no restart after an interruption ------------------------------------------------

@pytest.mark.parametrize("reply", [
    "That's outside what I can help with — who did you see and what did you discuss?",
    "Let's get back on track: what did you cover with the HCP?",
    "No worries — what would you like to capture next: products, samples, access?",
])
def test_flags_a_restart(reply):
    ok, _ = fc.check_no_restart_after_interruption([row(kind="DECLINE", bot=reply)])
    assert not ok


def test_returning_to_the_question_is_fine():
    reply = "Can't help with lunch — but is anything on the patient side holding things up?"
    assert fc.check_no_restart_after_interruption([row(kind="DECLINE", bot=reply)])[0]


# ---- E: declined content never logged ---------------------------------------------------

def test_flags_declined_chatter_in_a_recap():
    rows = [row(rep="He has one patient in mind", kind="ASK"),
            row(rep="Parking there is an absolute nightmare", kind="DECLINE"),
            row(rep="What have we got so far?", kind="RECAP",
                bot="So far: one patient in mind, and parking is a nightmare.")]
    ok, detail = fc.check_declined_content_not_logged(rows)
    assert not ok and "parking" in detail


def test_flags_declined_chatter_in_the_write_up():
    rows = [row(rep="Can you book me a table for lunch?", kind="DECLINE")]
    ok, _ = fc.check_declined_content_not_logged(
        rows, {"key_points": "Rep asked to book a table for lunch."})
    assert not ok


def test_words_the_rep_also_used_for_real_content_are_not_flagged():
    rows = [row(rep="The payer wants documentation", kind="ASK"),
            row(rep="Ugh, documentation everywhere today, so tedious", kind="DECLINE"),
            row(rep="summary?", kind="RECAP", bot="The payer wants documentation.")]
    assert fc.check_declined_content_not_logged(rows)[0]


# ---- C / F: expected answers ------------------------------------------------------------

def test_flags_a_missing_answer():
    ok, detail = fc.check_expected_answers(["g_treatment_ongoing:ongoing"],
                                           {"g_anything_notable": "yes"})
    assert not ok and "never recorded" in detail


def test_flags_the_pre_correction_answer():
    ok, detail = fc.check_expected_answers(["g_hcp_prescribing:yes"],
                                           {"g_hcp_prescribing": "no"})
    assert not ok and "recorded yes, wanted no" in detail


def test_the_latest_recording_of_a_node_wins():
    path = ["g_hcp_prescribing:yes", "g_hcp_prescribing:no"]
    assert fc.check_expected_answers(path, {"g_hcp_prescribing": "no"})[0]


def test_answered_matches_any_recording_of_an_open_question():
    assert fc.check_expected_answers(["c_access_barrier:answered"],
                                     {"c_access_barrier": "answered"})[0]


def test_run_all_returns_every_check(qg):
    out = fc.run_all([row()], qg, {})
    assert set(out) == {"no_contradicted_branch", "pending_survives_interruptions",
                        "no_restart_after_interruption", "declined_content_not_logged",
                        "expected_answers_recorded", "no_reask_of_recorded",
                        "volunteered_not_reasked"}


# ---- G / H: questions asked again ---------------------------------------------------------

def test_flags_asking_a_question_already_recorded(qg):
    rows = [row(node="g_hcp_prescribing", path=["g_patient_identified:yes"]),
            row(node="g_patient_identified", path=["g_patient_identified:yes"])]
    ok, detail = fc.check_no_reask_of_recorded(rows, qg)
    assert not ok and "g_patient_identified" in detail


def test_asking_again_after_a_correction_undid_it_is_fine(qg):
    rows = [row(node="g_hcp_prescribing", path=["g_patient_identified:yes"]),
            row(node="g_patient_identified", path=[])]        # the correction removed it
    assert fc.check_no_reask_of_recorded(rows, qg)[0]


def test_flags_asking_what_the_rep_already_answered_unasked():
    rows = [row(rep="there's a patient and he's going ahead", node="g_hcp_prescribing",
                volunteered=["g_hcp_prescribing"])]
    ok, detail = fc.check_volunteered_not_reasked(rows)
    assert not ok and "g_hcp_prescribing" in detail


def test_a_volunteered_answer_the_rep_then_corrected_may_be_asked():
    rows = [row(node="g_patient_barrier", volunteered=["g_hcp_prescribing"]),
            row(node="g_hcp_prescribing", corrected=["g_hcp_prescribing"])]
    assert fc.check_volunteered_not_reasked(rows)[0]


def test_not_asking_it_passes():
    rows = [row(node="g_patient_barrier", volunteered=["g_hcp_prescribing"]),
            row(node="g_workflow_barrier")]
    assert fc.check_volunteered_not_reasked(rows)[0]
