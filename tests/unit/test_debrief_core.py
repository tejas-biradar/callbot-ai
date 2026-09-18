"""The debrief core offline: the domain question inventory, the policy, and how a reading is
folded into the visit record. No model is called - readings are constructed by hand."""

from __future__ import annotations

import random

import pytest

from callbot.debrief.inventory import Inventory, strip_ack
from callbot.debrief.policy import Env, Playbook, next_intent, pending_question
from callbot.debrief.record import ReplyReading, VisitRecord


@pytest.fixture(scope="module")
def inv() -> Inventory:
    return Inventory.load()


@pytest.fixture(scope="module")
def pb() -> Playbook:
    return Playbook.load()


def answer(record: VisitRecord, pb: Playbook, intent: str, reply: str = "ok", **reading) -> None:
    """The bot asked `intent`; the rep's reply was read as `reading`."""
    record.asked.append(intent)
    record.events_open.clear()
    record.apply(intent, reply, ReplyReading(**reading), pb.needs)


def identified(pb: Playbook) -> VisitRecord:
    r = VisitRecord(rep_name="Lauren Reyes")
    answer(r, pb, "greet_ready", answer="yes")
    answer(r, pb, "id_who", hcp_name="Dr. Lawrence Kim", has_first_and_last_name=True,
           account="Temple Urology Clinic", location="Princeton, New Jersey")
    answer(r, pb, "id_lookup")
    answer(r, pb, "id_confirm_match", answer="yes")
    return r


# ---- the inventory: the domain team's words, never a model's ----

def test_every_variant_is_matched_back_to_its_own_intent(inv):
    slots = {"rep": "Lauren", "dr": "Doctor Kim", "dr_full": "Dr. Lawrence Kim",
             "account": "Temple Urology Clinic in Princeton, New Jersey", "nth": "2nd", "nth2": "3rd",
             "when": "next week", "he": "he", "his": "his",
             "pending_question": "Who did you meet with, and what was the account name and location?"}
    for it in inv.intents.values():
        for i in range(len(it.variants)):
            line = inv.render(it.id, slots, variant=i)
            assert inv.match(line)[0] == it.id, line


def test_an_acknowledgement_is_not_part_of_the_question(inv):
    assert strip_ack("Okay, thanks. Do they have any INLEXZO insertion procedure scheduled right now?") == \
        "Do they have any INLEXZO insertion procedure scheduled right now?"
    assert inv.match("Got it - is there a specific upcoming insertion timing already on the calendar, "
                     "and where does the insertion take place?")[0] == "insertion_timing_site"


def test_a_question_is_never_rendered_with_a_hole_in_it(inv):
    # no doctor name known: only the variants that do not need one may be used
    for _ in range(20):
        line = inv.render("insertion_support", {"when": ""}, rng=random.Random())
        assert "{" not in line and "Doctor" not in line
    with pytest.raises(KeyError):
        inv.render("profile_criteria", {})        # every variant names the doctor


# ---- the policy: a pure function of the record ----

def test_the_call_opens_with_the_ready_check_and_pauses_on_not_yet(pb):
    r = VisitRecord()
    assert next_intent(r, pb) == "greet_ready"
    answer(r, pb, "greet_ready", "Not yet.", events=["not_ready"])
    assert next_intent(r, pb) == "pause"


def test_a_plain_yes_wins_over_a_stray_not_ready_flag(pb):
    r = VisitRecord()
    answer(r, pb, "greet_ready", "Yes, I can capture it now.", answer="yes", events=["not_ready"])
    assert next_intent(r, pb) == "id_who"


def test_an_account_alone_is_followed_by_the_doctors_name_then_the_roster(pb):
    r = VisitRecord()
    answer(r, pb, "greet_ready", answer="yes")
    answer(r, pb, "id_who", "It was Valley Urology Specialists in Phoenix, Arizona.",
           account="Valley Urology Specialists", location="Phoenix, Arizona")
    assert next_intent(r, pb) == "id_name"
    answer(r, pb, "id_name", "Michael Patel", hcp_name="Michael Patel", has_first_and_last_name=True)
    assert next_intent(r, pb) == "id_lookup"
    answer(r, pb, "id_lookup")
    assert next_intent(r, pb, Env(roster_match=True)) == "id_confirm_match"
    assert next_intent(r, pb, Env(roster_match=False)) == "id_spell_last"


def test_are_you_there_repeats_the_pending_question_and_loses_nothing(pb):
    r = VisitRecord()
    answer(r, pb, "greet_ready", answer="yes")
    answer(r, pb, "id_who", "Hello, are you there?", events=["presence_check"])
    assert next_intent(r, pb) == "presence_repeat"
    r.asked.append("presence_repeat")
    assert pending_question(r) == "id_who"


def test_the_doctors_name_is_never_a_patient_identifier(pb):
    r = VisitRecord()
    answer(r, pb, "greet_ready", answer="yes")
    answer(r, pb, "id_who", "Todd Block", events=["patient_identifier"], hcp_name="Todd Block",
           has_first_and_last_name=True)
    assert next_intent(r, pb) == "id_lookup"


def test_a_ramping_practice_gets_the_pipeline_agenda_then_the_profile_then_the_sweep(pb):
    r = identified(pb)
    assert next_intent(r, pb) == "opener_broad"
    answer(r, pb, "opener_broad", "He has 4 identified and 1 started.", situations=["ramping"],
           identified=4, started=1)
    order = []
    while (nxt := next_intent(r, pb)) and nxt != "close":
        order.append(nxt)
        answer(r, pb, nxt)
    assert order == ["pipeline_next_status", "insertion_timing_site", "insertion_support", "pipeline_barriers",
                     "profile_criteria", "profile_post_bcg", "challenge_sweep"]


def test_a_blocked_case_is_asked_the_four_way_decision_not_a_yes_no(pb, inv):
    r = identified(pb)
    answer(r, pb, "opener_broad", "One possible patient; the main issue is formulary approval review.",
           situations=["possible_case"], covered=["blocker_detail", "decision"])
    # the narrative touched both - the domain scripts still go one level deeper
    assert next_intent(r, pb) == "decision_status"
    assert "proceeding with INLEXZO, delaying, not starting, or still undecided" in \
        inv.render("decision_status", {"dr": "Doctor Veith"})
    answer(r, pb, "decision_status")
    assert next_intent(r, pb) == "access_blocker"


def test_an_adverse_event_is_followed_up_at_once_unless_the_rep_already_said_it_will_be_reported(pb):
    r = identified(pb)
    answer(r, pb, "opener_broad", "One patient was put on hold for tolerability and an AE-type concern.",
           situations=["active_with_additional"], events=["adverse_event"])
    assert next_intent(r, pb) == "ae_reported"
    r2 = identified(pb)
    answer(r2, pb, "opener_broad", "One patient had an AE; I will report it after this note.",
           situations=["active_with_additional"], events=["adverse_event"], covered=["ae_reporting"])
    assert next_intent(r2, pb) == "addl_patient_bcg_status"


def test_the_profile_questions_are_asked_even_when_patients_are_on_treatment(pb):
    r = identified(pb)
    answer(r, pb, "opener_broad", situations=["active_with_additional"])
    asked = []
    while (nxt := next_intent(r, pb)) and nxt != "close":
        asked.append(nxt)
        answer(r, pb, nxt)
    assert "profile_criteria" in asked and "profile_post_bcg" in asked


def test_a_situation_is_taken_from_the_narrative_not_from_a_later_aside(pb):
    r = identified(pb)
    answer(r, pb, "opener_broad", situations=["ramping"])
    answer(r, pb, "insertion_support", "The current patient is dosed every three weeks.",
           situations=["current_patient_only"])
    assert r.situations == ["ramping"]


def test_two_situations_in_one_narrative_merge_their_agendas_and_ask_nothing_twice(pb):
    r = identified(pb)
    answer(r, pb, "opener_broad", situations=["possible_case", "ramping"])
    asked = []
    while (nxt := next_intent(r, pb)) and nxt != "close":
        asked.append(nxt)
        answer(r, pb, nxt)
    assert asked[0] == "decision_status" and "pipeline_next_status" in asked
    assert len(asked) == len(set(asked))


def test_the_record_keeps_the_reps_own_words_for_every_topic(pb):
    r = identified(pb)
    answer(r, pb, "opener_broad", situations=["ramping"])
    answer(r, pb, "pipeline_next_status")
    answer(r, pb, "insertion_timing_site", "I don't know the exact date. It will occur at the ASC in Princeton.")
    assert r.covered["site"] == ["I don't know the exact date. It will occur at the ASC in Princeton."]
    assert r.covered["timing"] == r.covered["site"]
