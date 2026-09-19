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
    assert len(hold) == 2 and all(tree.node("ae_reported").builds_on[w]["needs"] == ["unverifiable"] for w in hold)
    assert all(inv.match(w)[0] == "ae_reported" for w in hold)          # the domain scripts still match
    r = identified([M(1)])
    r.events_seen.append("adverse_event")
    live = tree.wordings("ae_reported", r.present(), r)
    assert live and not set(live) & set(hold)
    for seed in range(40):
        assert "hold" not in inv.render("ae_reported", {}, rng=random.Random(seed), only=live)
    separate = "Was that general AE education separate from the AE you already mentioned?"
    assert separate not in tree.wordings("ae_education_clarify", set(), identified([M(1)]))
    assert tree.wordings("ae_education_clarify", r.present(), r) == [separate]      # the most specific that holds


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



# ---- never blindly followed: a question or a wording is only used when the record vouches for what it assumes ----
# (domain review 2026-09-19: "Outside of that access step and the staff training you mentioned ..." was said to a
#  rep who had never mentioned staff training - a false claim about the call)

BESIDES = "challenge_sweep_besides"


def test_besides_access_and_staff_training_is_only_said_when_the_rep_raised_both(tree):
    asked_only = run(identified([B(1)]), tree, {"decision_status": "delaying"})
    assert asked_only[-1] == "challenge_sweep" and BESIDES not in asked_only      # asking about access is not the rep raising it
    r = identified([B(1)])
    r.facts = {"access_issue_raised": ["coverage changed recently"]}
    assert run(r, tree, {"decision_status": "delaying"})[-1] == "challenge_sweep"  # access alone: every wording also says 'training'
    r = identified([B(1)])
    r.facts = {"access_issue_raised": ["coverage changed recently"], "staff_training_wanted": ["they want staff training first"]}
    assert run(r, tree, {"decision_status": "delaying"})[-1] == BESIDES


def test_the_blocker_question_follows_the_answer_and_never_assumes_an_access_problem(tree, inv):
    assert "access_blocker" not in run(identified([B(1)]), tree, {"decision_status": "proceeding"})
    r = identified([B(1)])
    ask(r, "decision_status", "delaying")
    assert next_node(r, tree) == "access_blocker"
    plain = tree.wordings("access_blocker", r.present(), r)
    assert plain == ["What is holding that case back right now?"]                  # nothing said about access yet
    r.facts["access_issue_raised"] = ["waiting on prior authorization"]
    assert tree.wordings("access_blocker", r.present(), r) == ["What is the specific access or approval blocker right now?"]


def test_the_site_question_is_worded_from_the_answer_about_scheduling(tree):
    r = identified([B(1)])
    once = "Do you know the planned site location and what support the account may want once it is scheduled?"
    where = "Where will that take place, and is any day-of or prep support needed?"
    assert tree.wordings("site_and_support", r.present(), r) == ["Do you know the planned site, and is any day-of or prep support needed?"]
    r.outcomes["insertion_scheduled"] = "not_scheduled"
    assert tree.wordings("site_and_support", r.present(), r) == [once]
    r.outcomes["insertion_scheduled"] = "scheduled"
    assert tree.wordings("site_and_support", r.present(), r) == [where]


def test_the_next_insertion_is_only_spoken_of_when_a_patient_is_moving(tree):
    r = identified([M(1), B(3)])
    calendar = "Is there a specific upcoming insertion timing already on the calendar, and where does the insertion take place?"
    assert tree.wordings("insertion_timing_site", r.present(), r) == [calendar]
    r.outcomes["pipeline_next_status"] = "none_moving"
    assert tree.wordings("insertion_timing_site", r.present(), r) == [calendar]
    assert all("that insertion" not in w for w in tree.wordings("insertion_support", r.present(), r))
    r.outcomes["pipeline_next_status"] = "moving"
    assert calendar not in tree.wordings("insertion_timing_site", r.present(), r)
    assert any("that insertion" in w for w in tree.wordings("insertion_support", r.present(), r))


def test_ordinals_are_only_said_when_they_name_exactly_the_patients_not_started(tree, inv):
    from callbot.debrief.engine import DebriefEngine
    e = DebriefEngine(tree, inv, _Reads(None), rep_name="Lauren Reyes")
    e.record.identified, e.record.started = 4, 1                # domain review: 'the 2nd or 4th patient'
    assert e._slots()["nth"] == "2nd" and e._slots()["nth2"] == ""
    e.record.identified, e.record.started = 3, 1
    assert (e._slots()["nth"], e._slots()["nth2"]) == ("2nd", "3rd")


def test_render_never_falls_back_to_a_wording_the_record_does_not_license(inv):
    with pytest.raises(KeyError):
        inv.render("challenge_sweep_besides", {}, only=[])
    line = inv.render("access_blocker", {}, rng=random.Random(1), only=["What is holding that case back right now?"])
    assert line == "What is holding that case back right now?"


def test_a_cut_off_reply_is_only_clarified_after_a_challenges_question(tree):
    assert tree.events["fragment"].only_after == ["challenge_sweep", "challenge_sweep_besides", "account_challenges"]


def test_every_question_can_be_asked_without_assuming_anything_and_every_condition_is_sound(tree):
    """THE AUTHORING CHECK. Extending the tree makes the talk richer, never blinder: a question either has a wording
    that stands on its own (or whose assumption the walk's position guarantees), or states its own `needs`."""
    from callbot.debrief.conditions import problems
    bad = []
    for n in tree.nodes():
        groups = [(n.id, n.ask, n.builds_on, n.needs)]
        if n.besides:
            groups.append((n.besides["id"], n.besides["ask"], n.besides.get("builds_on") or {}, n.besides.get("needs") or []))
        for nid, asks, builds_on, needs in groups:
            bad += [f"{nid}: {p}" for c in needs for p in problems(c, tree)]
            for w, entry in builds_on.items():
                if w not in asks:
                    bad.append(f"{nid}: builds_on names a wording that is not on the node: {w[:50]}")
                bad += [f"{nid}: {p}" for c in entry.get("needs") or [] for p in problems(c, tree)]
            free = [w for w in asks if not (builds_on.get(w) or {}).get("needs")]
            if not free and not needs:
                bad.append(f"{nid}: every wording builds on something and the question states no `needs`")
    assert not bad, "\n".join(bad)



# ---- identity: the rep's word wins ----

def _at_the_roster_match() -> VisitRecord:
    r = VisitRecord(rep_name="Lauren Reyes", ready=True)
    for n in ("greet_ready", "id_who", "id_lookup"):
        r.asked.append(n)
    i = r.identity
    i.hcp_name, i.last_name, i.has_first_and_last_name = "Dr. Matthew Fulton", "Fulton", True
    i.account, i.location = "The Uro Group", "Cincinnati, OH"
    return r


def test_a_rep_who_names_another_account_is_never_asked_the_same_confirmation_again(tree):
    from callbot.debrief.engine import fold
    from callbot.debrief.record import MatchReading, TurnReading
    r = _at_the_roster_match()
    reading = TurnReading(outcome="no", match=MatchReading(verdict="SAME_DOCTOR_OTHER_PLACE", account="boston medical center"))
    fold(r, tree, _Reads(reading), "id_confirm_match", "I found Dr. Matthew Fulton ...", "no account is boston medical center")
    i = r.identity
    assert i.match_rejected and i.gave_detail and not i.doctor_changed and not i.confirmed
    assert (i.account, i.location) == ("boston medical center", "")            # the roster's city went with the roster's account
    assert "The Uro Group" in i.roster and i.where() == "Boston Medical Center"
    env = Env(roster_match=True)
    assert next_node(r, tree, env) == "id_city_state"
    r.asked.append("id_city_state")
    assert next_node(r, tree, env) == "id_confirm_as_provided"


def test_a_bare_no_to_the_roster_match_asks_what_is_different(tree):
    from callbot.debrief.engine import fold
    from callbot.debrief.record import MatchReading, TurnReading
    r = _at_the_roster_match()
    fold(r, tree, _Reads(TurnReading(outcome="no", match=MatchReading(verdict="REJECTS_NO_DETAIL"))), "id_confirm_match", "I found ...", "no")
    assert r.identity.match_rejected and not r.identity.gave_detail
    assert next_node(r, tree, Env(roster_match=True)) == "id_what_differs"
    told = TurnReading(match=MatchReading(verdict="SAME_DOCTOR_OTHER_PLACE", account="Boston Medical Center"))
    fold(r, tree, _Reads(told), "id_what_differs", "What should I change?", "the account - it is Boston Medical Center")
    assert r.identity.gave_detail and r.identity.account == "Boston Medical Center" and not r.identity.doctor_changed
    assert next_node(r, tree, Env(roster_match=True)) == "id_city_state"


def test_a_spelled_last_name_settles_how_the_doctor_is_addressed(tree, inv):
    from callbot.debrief.engine import DebriefEngine, fold
    from callbot.debrief.record import IdentityReading, TurnReading
    e = DebriefEngine(tree, inv, _Reads(None), rep_name="Carlos Diaz")
    r = e.record
    r.asked += ["greet_ready", "id_who", "id_name", "id_lookup"]
    r.identity.hcp_name, r.identity.last_name = "shah gouse", "shah"          # 'I met dr shah', then 'shah gouse'
    # the READING understands a spelled name ('s-h-a-h', 'F as in Frank, U, L, T, O, N'); no letter pattern does
    fold(r, tree, _Reads(TurnReading(identity=IdentityReading(last_name="Shah"))), "id_spell_last", "Can you spell the last name?", "s-h-a-h")
    assert r.identity.last_name == "Shah"
    assert e._slots()["dr"] == "Doctor Shah" and e._slots()["dr_full"] == "Dr. Shah Gouse"


def test_the_recap_reads_back_what_the_rep_first_said_unless_it_was_corrected(tree):
    """'No other challenges.' was filed under the barriers question a second time and the recap read THAT back."""
    r = identified([M(1), B(3)])
    r.said["pipeline_barriers"] = ["The main barrier is that the ASC has no buy-and-bill process yet.", "No other challenges."]
    assert "Barriers: The main barrier is that the ASC has no buy-and-bill process yet" in r.recap(tree.recap)
    r.corrected.append("pipeline_barriers")
    assert "Barriers: No other challenges" in r.recap(tree.recap)



# ---- understand the MEANING of a reply; never flatten it into one slot ----
# (domain review 2026-09-19: "yes just a moment" was heard as a yes and the bot went straight on)

def _greeted() -> VisitRecord:
    return VisitRecord(rep_name="Lauren Reyes")


def test_yes_just_a_moment_is_ready_AND_wait(tree):
    from callbot.debrief.engine import fold
    from callbot.debrief.record import TurnReading
    r = _greeted()
    fold(r, tree, _Reads(TurnReading(waits=True, outcome="yes")), "greet_ready", "Ready to capture the call notes?", "yes just a moment")
    assert r.ready is True                                       # the yes was heard ...
    assert next_node(r, tree) == "pause"                         # ... and so was the wait
    fold(r, tree, _Reads(TurnReading(move="resume")), "pause", "No problem. Let me know when you are ready.", "okay go ahead")
    assert next_node(r, tree) == "id_who" and not r.closed       # the call goes on where it was


def test_what_the_rep_says_after_a_pause_is_read_against_the_question_that_comes_next(tree):
    from callbot.debrief.engine import fold
    from callbot.debrief.record import IdentityReading, TurnReading
    r = _greeted()
    fold(r, tree, _Reads(TurnReading(waits=True, outcome="yes")), "greet_ready", "Ready?", "yes just a moment")
    told = TurnReading(identity=IdentityReading(hcp_name="Dr. Matthew Fulton", last_name="Fulton", has_first_and_last_name=True))
    fold(r, tree, _Reads(told), "pause", "No problem. Let me know when you are ready.", "okay - I met Dr. Matthew Fulton")
    assert r.identity.hcp_name == "Dr. Matthew Fulton" and "id_who" in r.asked
    assert next_node(r, tree) == "id_lookup"                     # 'who did you meet?' is NOT asked: he just said


def test_hold_on_in_the_middle_of_the_call_keeps_the_question_open(tree):
    from callbot.debrief.engine import fold
    from callbot.debrief.record import TurnReading
    r = identified([M(1), B(3)])
    fold(r, tree, _Reads(TurnReading(waits=True, move="off_topic")), "pipeline_next_status", "What is the status of the next patients?", "hold on, let me check my notes")
    assert not r.wants_to_stop and "pipeline_next_status" not in r.said and r.unscripted == []
    assert next_node(r, tree) == "pause"
    fold(r, tree, _Reads(TurnReading(move="resume")), "pause", "We can pause here. Tell me when you are ready.", "ok I'm back")
    assert next_node(r, tree) == "pipeline_next_status" and "pipeline_next_status" not in r.reasked    # asked again, no re-ask used up
    assert tree.wordings("pause", r.present(), r) == ["We can pause here. Tell me when you are ready."]


def test_not_ready_still_ends_the_call_as_in_the_scripts(tree):
    from callbot.debrief.engine import fold
    from callbot.debrief.record import TurnReading
    r = _greeted()
    fold(r, tree, _Reads(TurnReading(outcome="no")), "greet_ready", "Ready?", "No, not right now.")
    assert next_node(r, tree) == "pause"
    r.asked.append("pause")
    assert next_node(r, tree) is None


def test_okay_after_a_line_that_asked_nothing_records_nothing_and_re_asks_nothing(tree):
    from callbot.debrief.engine import fold
    from callbot.debrief.record import TurnReading
    r = VisitRecord(rep_name="Lauren Reyes", ready=True)
    ask(r, "greet_ready", "yes")
    ask(r, "id_who", reply="Dr. Lawrence Kim at Temple Urology")
    before = {k: list(v) for k, v in r.said.items()}
    for move in ("answers", "resume"):
        fold(r, tree, _Reads(TurnReading(move=move)), "id_lookup", "Give me a second to check the roster.", "Okay.")
    assert r.said == before and r.reask == "" and r.unanswered == []


def test_a_yes_that_adds_something_closes_the_note_and_keeps_what_was_added(tree, inv):
    """'Yes, close it - and he also asked for the reimbursement guide': the addition used to be LOST. It is kept word for
    word and said back in the sign-off. (Re-reading the whole recap and asking again, tried first, was the robot: the rep
    had said yes - live-call gate.)"""
    from callbot.debrief.engine import DebriefEngine, fold
    from callbot.debrief.record import TurnReading
    e = DebriefEngine(tree, inv, _Reads(None), rep_name="Carlos Diaz")
    e.record = r = identified([M(1)])
    run(r, tree)                                                 # every question of the walk has been asked
    assert next_node(r, tree) == "close"
    words = "Yes - and he also asked for the reimbursement guide."
    e.last_reading = fold(r, tree, _Reads(TurnReading(outcome="yes", says_more=True, reflection="Noted - he asked for the reimbursement guide.")),
                          "close", "Should I close the note here?", words)
    assert r.closed and r.unscripted == [words]
    assert e.signoff() == "Noted - he asked for the reimbursement guide. Thanks Lauren. The note is closed."   # the record names the rep


def test_anything_but_a_yes_at_the_close_is_a_change_to_the_note(tree):
    from callbot.debrief.engine import fold
    from callbot.debrief.record import Filed, TurnReading
    r = identified([M(1), B(3)])
    ask(r, "pipeline_barriers", reply="There was a one-week delay due to travel.")
    run(r, tree)
    reading = TurnReading(outcome="", move="answers", filed=[Filed(node="pipeline_barriers", quote="The barrier was limited chair time on Thursdays")])
    fold(r, tree, _Reads(reading), "close", "Should I close the note here?", "Almost. The barrier was limited chair time on Thursdays.")
    assert not r.closed and r.reopen and r.corrected == ["pipeline_barriers"]
    assert "Barriers: The barrier was limited chair time on Thursdays" in r.recap(tree.recap)


def test_a_yes_that_names_another_account_is_not_a_confirmation(tree):
    """What the reply MEANS decides - a reading, never a name-similarity score ('Yes, UroGroup' scored 48 and was a
    rejection; 'no, Dr. Fulton is at Boston Medical' became a different doctor; 'yes, but at their Mason office' was
    confirmed at Cincinnati - independent review 2026-09-19)."""
    from callbot.debrief.engine import fold
    from callbot.debrief.record import MatchReading, TurnReading

    def reply(match, outcome):
        r = _at_the_roster_match()
        fold(r, tree, _Reads(TurnReading(outcome=outcome, match=match)), "id_confirm_match", "I found Dr. Matthew Fulton ...", "...")
        return r.identity

    moved = reply(MatchReading(verdict="SAME_DOCTOR_OTHER_PLACE", account="Boston Medical Center"), "no")
    assert moved.match_rejected and not moved.confirmed and not moved.doctor_changed          # the SAME doctor: still his record
    assert moved.hcp_name == "Dr. Matthew Fulton" and moved.account == "Boston Medical Center" and moved.location == ""
    office = reply(MatchReading(verdict="SAME_DOCTOR_OTHER_PLACE", location="Mason"), "no")
    assert office.match_rejected and office.account == "The Uro Group" and office.location == "Mason"   # not logged at Cincinnati
    same = reply(MatchReading(verdict="CONFIRMS"), "yes")                                       # 'Yes, UroGroup'
    assert same.confirmed and not same.match_rejected
    other = reply(MatchReading(verdict="OTHER_DOCTOR", doctor="Dr. Amy Lee", account="Mercy Urology"), "no")
    assert other.doctor_changed and other.hcp_name == "Dr. Amy Lee" and other.account == "Mercy Urology" and other.location == ""


def test_a_cut_off_reply_read_as_resume_still_reaches_its_clarification(tree):
    """'Now,' was read as the new `resume` move and the rule that keeps a cut-off event only knew the older moves."""
    from callbot.debrief.engine import fold
    from callbot.debrief.record import TurnReading
    r = identified([M(1)])
    out = fold(r, tree, _Reads(TurnReading(events=["fragment"], move="resume")), "challenge_sweep", "Any challenges?", "Now,")
    assert out.acted == ["fragment"] and next_node(r, tree) == "truncated_clarify"


# ---- the recap: a long answer is RESTATED for what matters, never cut at N words ----

class _Restates:
    """Stands in for the model: a restatement per long answer, or "" when it failed its faithfulness checks."""

    def __init__(self, text):
        from concurrent.futures import ThreadPoolExecutor
        self._pool, self.text, self.calls = ThreadPoolExecutor(2), text, []

    def summarise(self, topic, words):
        self.calls.append(words)
        return self.text


LONG = ("He initially talked about 3 patients, then added that there is one more patient his team recently identified. So it is "
        "4 total now. One patient has already started INLEXZO, and the remaining 3 are not scheduled yet.")


def test_a_long_answer_is_read_back_as_a_faithful_restatement_and_a_short_one_in_the_reps_own_words(tree, inv):
    from callbot.debrief.engine import DebriefEngine
    e = DebriefEngine(tree, inv, _Restates("One patient has started INLEXZO and the remaining 3 are not scheduled yet"), rep_name="Carlos Diaz")
    e.record = identified([M(1), B(3)])
    ask(e.record, "pipeline_next_status", reply=LONG)
    ask(e.record, "insertion_timing_site", reply="No exact date yet. It will be at the ASC.")
    e._prepare_recap()
    recap = e.record.recap(tree.recap, e.summaries())
    assert "Next patient: One patient has started INLEXZO and the remaining 3 are not scheduled yet" in recap
    assert "He initially talked" not in recap                                  # not the first 28 words
    assert "Timing and site: No exact date yet. It will be at the ASC" in recap   # short: the rep's own words, never restated
    assert e.comprehender.calls == [LONG]


def test_a_restatement_that_failed_its_checks_is_never_read_back(tree, inv):
    from callbot.debrief.engine import DebriefEngine
    e = DebriefEngine(tree, inv, _Restates(""), rep_name="Carlos Diaz")
    e.record = identified([M(1), B(3)])
    ask(e.record, "pipeline_next_status", reply=LONG)
    e._prepare_recap()
    assert e.summaries() == {} and "Next patient: He initially talked about 3 patients" in e.record.recap(tree.recap, e.summaries())


def test_a_correction_is_never_covered_by_the_restatement_of_what_it_corrected(tree, inv):
    from callbot.debrief.engine import DebriefEngine
    e = DebriefEngine(tree, inv, _Restates("One patient has started INLEXZO and the remaining 3 are not scheduled yet"), rep_name="Carlos Diaz")
    e.record = identified([M(1), B(3)])
    ask(e.record, "pipeline_next_status", reply=LONG)
    e._prepare_recap()
    e.record.said["pipeline_next_status"].append("Actually two of the three are now scheduled.")
    e.record.corrected.append("pipeline_next_status")
    assert e.summaries() == {}                                                 # the old restatement is for the old words
    assert "Next patient: Actually two of the three are now scheduled" in e.record.recap(tree.recap, e.summaries())


def test_having_to_go_ends_the_call_even_when_the_words_sound_like_wait_a_minute(tree):
    """'Let me end the note there, I have another meeting starting in a minute' was heard as 'wait a minute'."""
    from callbot.debrief.engine import fold
    from callbot.debrief.record import TurnReading
    r = identified([M(1), B(3)])
    out = fold(r, tree, _Reads(TurnReading(waits=True, move="stop")), "pipeline_next_status", "What is the status?",
               "Let me end the note there because I've got another meeting starting in a minute.")
    assert r.wants_to_stop and out.acted == [] and next_node(r, tree) == "close"


# ---- a question can ALWAYS be asked (independent review 2026-09-19: strict rendering silently lost a question whose
#      only wording needed a pronoun the bot never has, and the log said 'not answered') ----

ALWAYS_KNOWN = {"rep", "dr", "dr_full", "account"}


def test_every_question_in_every_branch_has_a_wording_that_can_always_be_said(tree):
    raw = json.loads(Path(DEFAULT_PATH).read_text(encoding="utf-8"))
    bad = []

    def walk(nodes, branch):
        for n in nodes:
            free = [w for w in n["ask"] if not ((n.get("builds_on") or {}).get(w) or {}).get("needs")]
            sayable = [w for w in free if set(__import__("re").findall(r"\{(\w+)\}", w)) <= ALWAYS_KNOWN]
            if not sayable and not n.get("needs"):
                bad.append(f"{branch}/{n['id']}: no wording that stands on its own AND needs no optional slot")
            walk(n.get("children") or [], branch)

    for b in raw["branches"]:
        walk(b["nodes"], b["id"])
    assert not bad, "\n".join(bad)


def test_a_tier_nobody_can_fill_does_not_lose_the_question(tree, inv):
    from callbot.debrief.engine import DebriefEngine
    e = DebriefEngine(tree, inv, _Reads(None), rep_name="Carlos Diaz")
    e.record = identified([M(1)])
    e.record.identity.hcp_name, e.record.identity.last_name = "Dr. Lawrence Kim", "Kim"
    ask(e.record, "current_patient_status")
    ask(e.record, "other_patients", "none")
    assert next_node(e.record, tree) == "no_candidate_barrier"
    line, _ = e._say("no_candidate_barrier")                     # its first wording needs {he}; the bot has no pronoun
    assert "Doctor Kim" in line and "{he}" not in line
    assert e.record.not_asked == [] and e.record.unanswered == []



# ---- independent review 2026-09-19: QUESTIONS are gated by what was said, and no prose 'guarantee' licenses a wording ----

def test_no_wording_rests_on_a_prose_guarantee_or_an_open_note(tree):
    raw = json.loads(Path(DEFAULT_PATH).read_text(encoding="utf-8"))
    loose = []

    def walk(nodes):
        for n in nodes:
            for w, e in (n.get("builds_on") or {}).items():
                if not e.get("needs"):
                    loose.append(f"{n['id']}: '{w[:50]}' declares an assumption and checks nothing")
                if "guaranteed_by" in e or "open" in e:
                    loose.append(f"{n['id']}: '{w[:50]}' still carries a prose guarantee / open note")
            walk(n.get("children") or [])

    walk(raw["frame"])
    for b in raw["branches"]:
        walk(b["nodes"])
    assert not loose, "\n".join(loose)


def test_a_doctor_who_decided_against_is_not_walked_through_scheduling(tree, inv):
    """Reviewer's call: 'he chose cystectomy, that is final' - and the bot still asked about the insertion and its site."""
    r = identified([B(1)])
    order = run(r, tree, {"decision_status": "not_starting"})
    assert "insertion_scheduled" not in order and "site_and_support" not in order
    assert "access_blocker" in order and "profile_criteria" in order          # the reason and the HCP profile are still asked
    at_reason = identified([B(1)])
    ask(at_reason, "decision_status", "not_starting")
    assert tree.wordings("access_blocker", at_reason.present(), at_reason) == ["What is the main reason {dr} is not starting INLEXZO for that case?"]
    sweep = tree.wordings("challenge_sweep", r.present(), r)
    assert sweep == ["Any other challenges or concerns to note for this account?"]   # no 'upcoming insertion'


def test_the_outcome_of_a_volunteered_decision_is_on_record(tree):
    from callbot.debrief.engine import fold
    from callbot.debrief.record import Filed, PlacementReading, TurnReading
    r = VisitRecord(rep_name="Lauren Reyes", ready=True)
    for n in ("greet_ready", "id_who", "id_lookup", "id_confirm_match"):
        ask(r, n)
    r.identity.confirmed = True
    reading = TurnReading(placement=PlacementReading(cases=[B(1)]),
                          filed=[Filed(node="decision_status", quote="he chose cystectomy, that is final")],
                          filed_outcomes={"decision_status": "not_starting"})
    fold(r, tree, _Reads(reading), "opener_broad", "What came up?", "One eligible patient, but he chose cystectomy, that is final.")
    assert r.outcomes["decision_status"] == "not_starting"
    assert "insertion_scheduled" not in run(r, tree)


def test_that_current_patient_is_only_said_of_ONE_patient(tree):
    one, five = identified([M(1)]), identified([M(5)])
    singular = "Is that current patient continuing INLEXZO as planned, or is anything still on hold?"
    assert singular in tree.wordings("current_patient_status", one.present(), one)
    assert tree.wordings("current_patient_status", five.present(), five) == ["Are the patients on INLEXZO continuing as planned, or is anything on hold?"]


def test_the_earlier_count_is_only_mentioned_when_a_count_is_on_record(tree):
    r = identified([M(1), B(2)])
    assert "What changed since the earlier count?" not in tree.wordings("pipeline_next_status", r.present(), r)
    r.identified, r.started = 3, 1
    assert "What changed since the earlier count?" in tree.wordings("pipeline_next_status", r.present(), r)


def test_matches_for_other_physicians_are_only_claimed_after_a_lookup_found_them(tree):
    from callbot.debrief.engine import fold
    from callbot.debrief.record import IdentityReading, TurnReading
    r = identified([], flags=["no_current_patients", "rep_unsure"])      # the branch where the scripts ask for closing insights
    visited = r.identity.hcp_name
    for _ in range(12):
        if (n := next_node(r, tree)) == "closing_insights":
            break
        ask(r, n)
    assert next_node(r, tree) == "closing_insights"
    told = TurnReading(outcome="other_physicians", identity=IdentityReading(other_names=["Dr. Amy Lee"]))
    fold(r, tree, _Reads(told), "closing_insights", "Any additional insights?", "One of his partners, Dr. Amy Lee, also has a patient.")
    assert r.identity.hcp_name == visited and [o["name"] for o in r.others] == ["Dr. Amy Lee"]   # never merged into who was visited
    assert next_node(r, tree) == "id_lookup"                       # her name was given: it is not asked for again
    ask(r, "id_lookup")
    r.others[0]["matched"] = False
    assert next_node(r, tree) != "other_hcps_confirm"              # not found: nothing is claimed
    r.others[0]["matched"] = True
    assert next_node(r, tree) == "other_hcps_confirm"
    assert tree.wordings("other_hcps_confirm", r.present(), r) == ["I found them in the roster - are those the physicians you meant?"]
    r.others.append({"name": "Dr. Raj Patel", "matched": True})
    assert "I found matches for both physicians - are those the same two physicians you meant?" in tree.wordings("other_hcps_confirm", r.present(), r)


def test_a_rep_who_asks_for_a_moment_is_never_treated_as_not_ready(tree):
    """'Yep, give me one sec to park' may be read 'not yet' - which used to END the call."""
    from callbot.debrief.engine import fold
    from callbot.debrief.record import TurnReading
    r = VisitRecord(rep_name="Lauren Reyes")
    fold(r, tree, _Reads(TurnReading(waits=True, outcome="no")), "greet_ready", "Ready to capture the call notes?", "Yep, give me one sec to park.")
    assert r.ready is None and next_node(r, tree) == "pause"
    fold(r, tree, _Reads(TurnReading(move="resume")), "pause", "No problem. Let me know when you are ready.", "okay, parked")
    assert next_node(r, tree) == "id_who"


def test_a_question_to_the_assistant_is_answered_not_paused(tree):
    from callbot.debrief.engine import fold
    from callbot.debrief.record import TurnReading
    r = identified([M(1), B(3)])
    out = fold(r, tree, _Reads(TurnReading(waits=True, move="question")), "pipeline_next_status", "What is the status?", "Wait, repeat that for me, please.")
    assert out.acted == [] and next_node(r, tree) == "pipeline_next_status"
