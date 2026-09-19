"""The debrief core offline: the tree file is the ONLY thing that decides what is asked.

No model is called - what a reply was read as is written into the record by hand.
"""

from __future__ import annotations

import copy
import json
import random
from pathlib import Path

import pytest

from callbot.debrief.inventory import Inventory, strip_ack
from callbot.debrief.policy import Env, applies, next_node, pending_question
from callbot.debrief.record import Case, PlacementReading, VisitRecord
from callbot.debrief.tree import DEFAULT_PATH, DebriefTree, Node

FLOW_NBQ = "fixtures/jnj/query_graphs/inlexzo_os.json"


@pytest.fixture(scope="module")
def tree() -> DebriefTree:
    return DebriefTree.load()


@pytest.fixture(scope="module")
def inv() -> Inventory:
    return Inventory.load()


def M(n=1): return Case(who="on treatment", phase="M", count=n)
def C(n=1): return Case(who="being scheduled", phase="C", count=n)
def B(n=1): return Case(who="identified", phase="B", count=n)
def U(n=1): return Case(who="being evaluated", phase="U", count=n)


def ask(record: VisitRecord, node: str, outcome: str = "", reply: str = "ok") -> None:
    record.asked.append(node)
    record.events_open.clear()
    record.said.setdefault(node, []).append(reply)
    if outcome:
        record.outcomes[node] = outcome


def identified(cases=(), flags=()) -> VisitRecord:
    r = VisitRecord(rep_name="Lauren Reyes", ready=True)
    for n in ("greet_ready", "id_who", "id_lookup", "id_confirm_match", "opener_broad"):
        ask(r, n)
    r.identity.hcp_name, r.identity.has_first_and_last_name, r.identity.confirmed = "Dr. Lawrence Kim", True, True
    r.cases, r.flags = list(cases), list(flags)
    return r


def run(r: VisitRecord, tree: DebriefTree, outcomes: dict | None = None, richness=None) -> list[str]:
    order = []
    while (nxt := next_node(r, tree, richness=richness)) and nxt != "close":
        order.append(nxt)
        ask(r, nxt, (outcomes or {}).get(nxt, ""))
    return order


# ---- the wording is the domain team's, indexed from the tree's nodes ----

def test_every_wording_on_the_tree_is_matched_back_to_its_own_node(inv):
    slots = {"rep": "Lauren", "dr": "Doctor Kim", "dr_full": "Dr. Lawrence Kim",
             "account": "Temple Urology Clinic in Princeton, New Jersey", "nth": "2nd", "nth2": "3rd",
             "when": "next week", "he": "he", "his": "his",
             "pending_question": "Who did you meet with, and what was the account name and location?"}
    for it in inv.intents.values():
        for i in range(len(it.variants)):
            assert inv.match(inv.render(it.id, slots, variant=i))[0] == it.id


def test_an_acknowledgement_is_not_part_of_the_question(inv):
    assert strip_ack("Okay, thanks. Do they have any INLEXZO insertion procedure scheduled right now?") == \
        "Do they have any INLEXZO insertion procedure scheduled right now?"


def test_a_question_is_never_rendered_with_a_hole_in_it(inv):
    for _ in range(20):
        assert "{" not in inv.render("insertion_support", {"when": ""}, rng=random.Random())
    with pytest.raises(KeyError):
        inv.render("profile_criteria", {})            # every wording names the doctor


def test_every_node_traces_to_real_flow_nbq_nodes(tree):
    flow = json.loads(Path(FLOW_NBQ).read_text(encoding="utf-8"))["nodes"]
    for n in tree.nodes():
        assert all(i in flow for i in n.informs), n.id
    assert tree.node("decision_status").informs == ["g_hcp_prescribing"]
    assert tree.node("id_who").informs == []          # identity is outside Flow NBQ


# ---- frame: ready-check, identity, events ----

def test_the_call_opens_with_the_ready_check_and_pauses_on_a_no(tree):
    r = VisitRecord()
    assert next_node(r, tree) == "greet_ready"
    ask(r, "greet_ready", "no")
    r.ready = False
    assert next_node(r, tree) == "pause"


def test_an_account_alone_is_followed_by_the_doctors_name_then_the_roster(tree):
    r = VisitRecord(ready=True)
    ask(r, "greet_ready", "yes")
    ask(r, "id_who", reply="It was Valley Urology Specialists in Phoenix, Arizona.")
    assert next_node(r, tree) == "id_name"
    ask(r, "id_name", reply="Michael Patel")
    r.identity.has_first_and_last_name = True
    assert next_node(r, tree) == "id_lookup"
    ask(r, "id_lookup")
    assert next_node(r, tree, Env(roster_match=True)) == "id_confirm_match"
    assert next_node(r, tree, Env(roster_match=False)) == "id_spell_last"


def test_are_you_there_repeats_the_pending_question(tree):
    r = VisitRecord(ready=True)
    ask(r, "greet_ready", "yes")
    ask(r, "id_who", reply="Hello, are you there?")
    r.events_open = ["presence_check"]
    assert next_node(r, tree) == "presence_repeat"
    r.asked.append("presence_repeat")
    assert pending_question(r) == "id_who"


def test_an_adverse_event_is_followed_up_before_the_walk_goes_on(tree):
    r = identified([M(3), U(1)])
    r.events_open = ["adverse_event"]
    assert next_node(r, tree) == "ae_reported"
    ask(r, "ae_reported")
    assert next_node(r, tree) == "addl_patient_bcg_status"


# ---- the walk: which branch applies follows from where the patients are on the tree ----

def test_applies_is_has_any_lacks_over_phases_and_flags():
    assert applies({"has": ["M"], "any": ["B", "C"]}, {"M", "B"})
    assert not applies({"has": ["M"], "any": ["B", "C"]}, {"M"})
    assert not applies({"any": ["B", "C"], "lacks": ["M"]}, {"M", "B"})
    assert applies({"has": ["no_current_patients"], "lacks": ["prospects"]}, {"no_current_patients"})


def test_a_ramping_practice_walks_the_pipeline_then_the_hcp_then_the_sweep(tree):
    assert run(identified([M(1), B(3)]), tree) == [
        "pipeline_next_status", "insertion_timing_site", "insertion_support", "pipeline_barriers",
        "profile_criteria", "profile_post_bcg", "challenge_sweep"]


def test_a_blocked_case_gets_the_four_way_decision_and_its_child(tree, inv):
    order = run(identified([B(1)]), tree, {"decision_status": "delaying"})
    assert order[:4] == ["decision_status", "access_blocker", "insertion_scheduled", "site_and_support"]
    assert order[-1] == "challenge_sweep_besides"      # names access + training instead of re-asking them
    assert "proceeding with INLEXZO, delaying, not starting, or still undecided" in \
        inv.render("decision_status", {"dr": "Doctor Veith"})


def test_the_hcp_profile_is_asked_even_when_patients_are_on_treatment(tree):
    order = run(identified([M(3), U(1)]), tree)
    assert order.index("addl_patient_bcg_status") < order.index("profile_criteria") < order.index("insertion_scheduled")


def test_depth_a_child_is_asked_only_after_the_answer_that_opens_it(tree):
    none = run(identified([M(1)]), tree, {"other_patients": "none"})
    later = run(identified([M(1)]), tree, {"other_patients": "not_ready"})
    assert "no_candidate_barrier" in none and "future_barrier" not in none
    assert "future_barrier" in later and "no_candidate_barrier" not in later


def test_several_situations_in_one_narrative_walk_every_branch_and_ask_nothing_twice(tree):
    order = run(identified([M(2), C(1), U(1)]), tree)
    assert "addl_patient_bcg_status" in order and "pipeline_next_status" in order
    assert len(order) == len(set(order))


def test_stated_counts_place_patients_on_the_tree(tree):
    r = identified()
    r.place(PlacementReading(identified=6, started=1), tree.flags)
    assert sorted(c.phase for c in r.cases) == ["B", "M"]
    r2 = identified()
    r2.place(PlacementReading(cases=[M(6), U(1)], identified=7, started=6), tree.flags)
    assert sorted(c.phase for c in r2.cases) == ["M", "U"]      # a placed patient is never overwritten


# ---- THE REQUIREMENT: the tree is the authoring surface ----

def _edited(path=DEFAULT_PATH):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _load(data: dict, tmp_path) -> DebriefTree:
    p = tmp_path / "tree.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    return DebriefTree.load(p)


def test_adding_a_child_node_makes_the_conversation_deeper_with_no_code_change(tmp_path):
    data = _edited()
    pipeline = next(b for b in data["branches"] if b["id"] == "pipeline")
    support = next(n for n in pipeline["nodes"] if n["id"] == "insertion_support")
    support["outcomes"] = {"needed": "support or training is needed", "none": "the team is set"}
    support["children"] = [{"id": "support_roles", "level": 3, "topic": "which staff roles need the training",
                            "ask": ["Which staff roles need that training?"], "when": ["needed"]}]
    deeper = _load(data, tmp_path)
    assert "support_roles" in run(identified([M(1), B(2)]), deeper, {"insertion_support": "needed"})
    assert "support_roles" not in run(identified([M(1), B(2)]), deeper, {"insertion_support": "none"})
    assert Inventory.load(tmp_path / "tree.json").render("support_roles") == "Which staff roles need that training?"


def test_adding_a_sibling_node_makes_the_conversation_broader(tmp_path):
    data = _edited()
    profile = next(b for b in data["branches"] if b["id"] == "profile")
    profile["nodes"].append({"id": "profile_referrals", "level": 3, "topic": "where the HCP's patients are referred from",
                             "ask": ["Where do {dr}'s INLEXZO candidates usually come from?"]})
    assert run(identified([B(1)]), _load(data, tmp_path)).count("profile_referrals") == 1


def test_lower_richness_makes_the_same_tree_thinner(tree):
    full = run(identified([M(1), B(3)]), tree, richness=3)
    thin = run(identified([M(1), B(3)]), tree, richness=1)
    assert thin == ["pipeline_next_status"] and len(full) > len(thin)


# ---- the note the rep confirms: corrections land on the question they correct ----

class _Reads:
    """Stands in for the model: hands fold() one prepared reading."""

    def __init__(self, reading):
        self.reading = reading

    def read(self, node_id, question, reply, record):
        return self.reading


def test_a_correction_lands_on_the_question_it_corrects_and_the_recap_reads_it_back(tree):
    from callbot.debrief.engine import fold
    from callbot.debrief.record import Filed, TurnReading
    r = identified([M(1), B(3)])
    ask(r, "insertion_timing_site", reply="No exact date yet. It will be at the hospital outpatient department.")
    r.asked.append("close")
    reading = TurnReading(move="correction", filed=[Filed(node="insertion_timing_site", quote="the insertion will be at the ASC")])
    out = fold(r, tree, _Reads(reading), "close", "Should I close the note here?", "Actually the insertion will be at the ASC.")
    assert out.changed_record and r.corrected == ["insertion_timing_site"]
    assert r.said["insertion_timing_site"][-1] == "the insertion will be at the ASC"
    assert r.reopen and not r.closed                      # the close is offered again, with the corrected recap
    recap = r.recap(tree.recap)
    assert "Timing and site: the insertion will be at the ASC" in recap and "hospital" not in recap


def test_a_correction_that_changed_nothing_is_never_claimed(tree):
    from callbot.debrief.engine import fold
    from callbot.debrief.record import TurnReading
    r = identified([M(1)])
    out = fold(r, tree, _Reads(TurnReading(move="correction")), "challenge_sweep", "Any challenges?", "Actually, never mind.")
    assert not out.changed_record and r.corrected == []


def test_the_recap_keeps_a_short_answer_whole_and_a_long_one_to_its_first_sentences(tree):
    r = identified([M(1), B(3)])
    ask(r, "insertion_timing_site", reply="No exact date yet. It will be at the hospital outpatient department.")
    ask(r, "pipeline_next_status", reply="One sentence here. " + " ".join(["word"] * 40) + ".")
    recap = r.recap(tree.recap)
    assert "Timing and site: No exact date yet. It will be at the hospital outpatient department." in recap
    assert "Next patient: One sentence here." in recap and "word word" not in recap


def test_only_the_events_acted_on_are_reported(tree):
    from callbot.debrief.engine import fold
    from callbot.debrief.record import IdentityReading, TurnReading
    r = VisitRecord(rep_name="Lauren Reyes", ready=True)
    r.asked += ["greet_ready", "id_who"]
    reading = TurnReading(events=["patient_identifier"], identity=IdentityReading(hcp_name="Matthew Fulton", has_first_and_last_name=True))
    out = fold(r, tree, _Reads(reading), "id_who", "Who did you meet with?", "Matthew Fulton.")
    assert out.acted == [] and r.identity.hcp_name == "Matthew Fulton"      # a doctor is not a patient identifier


def test_the_call_does_not_end_in_silence(tree, inv):
    from callbot.debrief.engine import DebriefEngine
    e = DebriefEngine(tree, inv, _Reads(None), rep_name="Lauren Reyes")
    assert e.signoff() == "Thanks Lauren. The note is closed."


def test_a_wording_that_presupposes_a_situation_is_only_said_when_the_record_can_vouch_for_it(tree, inv):
    hold = [w for w in tree.node("ae_reported").ask if "put on hold" in w or "treatment hold" in w]
    assert len(hold) == 2 and all(w in tree.node("ae_reported").situational for w in hold)
    assert all(inv.match(w)[0] == "ae_reported" for w in hold)          # the domain scripts still match
    live = tree.wordings("ae_reported", set(), ["adverse_event"])
    assert live and not set(live) & set(hold)
    for seed in range(40):
        line = inv.render("ae_reported", {}, rng=random.Random(seed), only=live)
        assert "hold" not in line
    separate = "Was that general AE education separate from the AE you already mentioned?"
    assert separate not in tree.wordings("ae_education_clarify", set(), [])
    assert separate in tree.wordings("ae_education_clarify", set(), ["adverse_event"])


def test_a_cut_off_reply_still_reaches_its_clarification_though_it_answers_nothing(tree):
    """The does-it-answer check must not cancel a control event: 'Now,' answers nothing BY DEFINITION."""
    from callbot.debrief.engine import fold
    from callbot.debrief.record import TurnReading
    r = identified([M(1)])
    r.asked.append("challenge_sweep")
    reading = TurnReading(events=["fragment"], move="answers", addresses_asked=False)
    out = fold(r, tree, _Reads(reading), "challenge_sweep", "Any challenges that could affect that upcoming dose?", "Now,")
    assert out.acted == ["fragment"] and "challenge_sweep" not in r.said
    assert next_node(r, tree) == "truncated_clarify"


def test_a_reply_about_another_subject_is_kept_but_the_question_stays_open(tree):
    from callbot.debrief.engine import fold
    from callbot.debrief.record import TurnReading
    r = identified([M(1), B(3)])
    r.asked.append("insertion_timing_site")
    reading = TurnReading(move="answers", addresses_asked=False)
    out = fold(r, tree, _Reads(reading), "insertion_timing_site", "Where and roughly when?", "He goes by the label and NCCN guidance.")
    assert out.move == "more_info" and r.unscripted == ["He goes by the label and NCCN guidance."]
    assert "insertion_timing_site" not in r.said and r.reask == "insertion_timing_site"
