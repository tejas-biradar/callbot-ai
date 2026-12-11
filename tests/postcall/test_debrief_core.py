"""The debrief core offline: the tree file is the ONLY thing that decides what is asked.

No model is called - what a reply was read as is written into the record by hand.
"""

from __future__ import annotations

import copy
import json
import random
from pathlib import Path

import pytest

from callbot.postcall.inventory import Inventory, strip_ack
from callbot.postcall.policy import Env, applies, next_node, pending_question
from callbot.core.record import Case, PlacementReading, VisitRecord
from callbot.core.tree import DEFAULT_PATH, DebriefTree, Node
from datetime import date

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
             "pending_question": "Who did you meet with, and what was the account name and location?",
             "barrier_1": "the prior authorization still pending", "barrier_2": "cystoscopy slots booked out"}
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
    # the sweep is not asked once the pipeline's own barriers question was answered: it asked the same thing again
    # ('Anything that could slow down the next insertion?' right after 'Any barriers or delays ...', demo 2026-10-13)
    assert run(identified([M(1), B(3)]), tree) == [
        "pipeline_next_status", "insertion_timing_site", "insertion_support", "pipeline_barriers",
        "profile_criteria", "profile_post_bcg"]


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
    from callbot.postcall.engine import fold
    from callbot.core.record import Filed, TurnReading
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
    from callbot.postcall.engine import fold
    from callbot.core.record import TurnReading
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
    from callbot.postcall.engine import fold
    from callbot.core.record import IdentityReading, TurnReading
    r = VisitRecord(rep_name="Lauren Reyes", ready=True)
    r.asked += ["greet_ready", "id_who"]
    reading = TurnReading(events=["patient_identifier"], identity=IdentityReading(hcp_name="Matthew Fulton", has_first_and_last_name=True))
    out = fold(r, tree, _Reads(reading), "id_who", "Who did you meet with?", "Matthew Fulton.")
    assert out.acted == [] and r.identity.hcp_name == "Matthew Fulton"      # a doctor is not a patient identifier


def test_the_call_does_not_end_in_silence(tree, inv):
    from callbot.postcall.engine import DebriefEngine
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
    from callbot.postcall.engine import fold
    from callbot.core.record import TurnReading
    r = identified([M(1)])
    r.asked.append("challenge_sweep")
    reading = TurnReading(events=["fragment"], move="answers", addresses_asked=False)
    out = fold(r, tree, _Reads(reading), "challenge_sweep", "Any challenges that could affect that upcoming dose?", "Now,")
    assert out.acted == ["fragment"] and "challenge_sweep" not in r.said
    assert next_node(r, tree) == "truncated_clarify"


def test_a_reply_about_another_subject_is_kept_but_the_question_stays_open(tree):
    from callbot.postcall.engine import fold
    from callbot.core.record import TurnReading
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
    from callbot.postcall.engine import DebriefEngine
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
    assert tree.events["fragment"].only_after == ["challenge_sweep", "challenge_sweep_besides", "account_challenges",
                                                  "account_barrier_1", "account_barrier_2"]      # 'any update on that?'  'Now,


def test_every_question_can_be_asked_without_assuming_anything_and_every_condition_is_sound(tree):
    """THE AUTHORING CHECK. Extending the tree makes the talk richer, never blinder: a question either has a wording
    that stands on its own (or whose assumption the walk's position guarantees), or states its own `needs`."""
    from callbot.core.conditions import problems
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
    from callbot.postcall.engine import fold
    from callbot.core.record import MatchReading, TurnReading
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
    assert next_node(r, tree, env) == "id_city_state"              # nothing was heard: once more (never a third time)
    r.identity.location = "Boston, MA"
    assert next_node(r, tree, env) == "id_confirm_as_provided"     # known now: the confirmation says it back


def test_a_bare_no_to_the_roster_match_asks_what_is_different(tree):
    from callbot.postcall.engine import fold
    from callbot.core.record import MatchReading, TurnReading
    r = _at_the_roster_match()
    fold(r, tree, _Reads(TurnReading(outcome="no", match=MatchReading(verdict="REJECTS_NO_DETAIL"))), "id_confirm_match", "I found ...", "no")
    assert r.identity.match_rejected and not r.identity.gave_detail
    assert next_node(r, tree, Env(roster_match=True)) == "id_what_differs"
    told = TurnReading(match=MatchReading(verdict="SAME_DOCTOR_OTHER_PLACE", account="Boston Medical Center"))
    fold(r, tree, _Reads(told), "id_what_differs", "What should I change?", "the account - it is Boston Medical Center")
    assert r.identity.gave_detail and r.identity.account == "Boston Medical Center" and not r.identity.doctor_changed
    assert next_node(r, tree, Env(roster_match=True)) == "id_city_state"


def test_a_spelled_last_name_settles_how_the_doctor_is_addressed(tree, inv):
    from callbot.postcall.engine import DebriefEngine, fold
    from callbot.core.record import IdentityReading, TurnReading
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
    from callbot.postcall.engine import fold
    from callbot.core.record import TurnReading
    r = _greeted()
    fold(r, tree, _Reads(TurnReading(waits=True, outcome="yes")), "greet_ready", "Ready to capture the call notes?", "yes just a moment")
    assert r.ready is True                                       # the yes was heard ...
    assert next_node(r, tree) == "pause"                         # ... and so was the wait
    fold(r, tree, _Reads(TurnReading(move="resume")), "pause", "No problem. Let me know when you are ready.", "okay go ahead")
    assert next_node(r, tree) == "id_who" and not r.closed       # the call goes on where it was


def test_what_the_rep_says_after_a_pause_is_read_against_the_question_that_comes_next(tree):
    from callbot.postcall.engine import fold
    from callbot.core.record import IdentityReading, TurnReading
    r = _greeted()
    fold(r, tree, _Reads(TurnReading(waits=True, outcome="yes")), "greet_ready", "Ready?", "yes just a moment")
    told = TurnReading(identity=IdentityReading(hcp_name="Dr. Matthew Fulton", last_name="Fulton", has_first_and_last_name=True))
    fold(r, tree, _Reads(told), "pause", "No problem. Let me know when you are ready.", "okay - I met Dr. Matthew Fulton")
    assert r.identity.hcp_name == "Dr. Matthew Fulton" and "id_who" in r.asked
    assert next_node(r, tree) == "id_lookup"                     # 'who did you meet?' is NOT asked: he just said


def test_hold_on_in_the_middle_of_the_call_keeps_the_question_open(tree):
    from callbot.postcall.engine import fold
    from callbot.core.record import TurnReading
    r = identified([M(1), B(3)])
    fold(r, tree, _Reads(TurnReading(waits=True, move="off_topic")), "pipeline_next_status", "What is the status of the next patients?", "hold on, let me check my notes")
    assert not r.wants_to_stop and "pipeline_next_status" not in r.said and r.unscripted == []
    assert next_node(r, tree) == "pause"
    fold(r, tree, _Reads(TurnReading(move="resume")), "pause", "We can pause here. Tell me when you are ready.", "ok I'm back")
    assert next_node(r, tree) == "pipeline_next_status" and "pipeline_next_status" not in r.reasked    # asked again, no re-ask used up
    assert tree.wordings("pause", r.present(), r) == ["We can pause here. Tell me when you are ready."]


def test_not_ready_still_ends_the_call_as_in_the_scripts(tree):
    from callbot.postcall.engine import fold
    from callbot.core.record import TurnReading
    r = _greeted()
    fold(r, tree, _Reads(TurnReading(outcome="no")), "greet_ready", "Ready?", "No, not right now.")
    assert next_node(r, tree) == "pause"
    r.asked.append("pause")
    assert next_node(r, tree) is None


def test_okay_after_a_line_that_asked_nothing_records_nothing_and_re_asks_nothing(tree):
    from callbot.postcall.engine import fold
    from callbot.core.record import TurnReading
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
    from callbot.postcall.engine import DebriefEngine, fold
    from callbot.core.record import TurnReading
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
    from callbot.postcall.engine import fold
    from callbot.core.record import Filed, TurnReading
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
    from callbot.postcall.engine import fold
    from callbot.core.record import MatchReading, TurnReading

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
    from callbot.postcall.engine import fold
    from callbot.core.record import TurnReading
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
    from callbot.postcall.engine import DebriefEngine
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
    from callbot.postcall.engine import DebriefEngine
    e = DebriefEngine(tree, inv, _Restates(""), rep_name="Carlos Diaz")
    e.record = identified([M(1), B(3)])
    ask(e.record, "pipeline_next_status", reply=LONG)
    e._prepare_recap()
    assert e.summaries() == {} and "Next patient: He initially talked about 3 patients" in e.record.recap(tree.recap, e.summaries())


def test_a_correction_is_never_covered_by_the_restatement_of_what_it_corrected(tree, inv):
    from callbot.postcall.engine import DebriefEngine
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
    from callbot.postcall.engine import fold
    from callbot.core.record import TurnReading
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
    from callbot.postcall.engine import DebriefEngine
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
    from callbot.postcall.engine import fold
    from callbot.core.record import Filed, PlacementReading, TurnReading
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
    # a count given in THIS call is not an 'earlier count' - the hand suite showed the line after 'He has 4 identified and
    # 1 started'. The domain's wording presumes a count from the LAST visit: it is licensed by the file, nothing else.
    assert "What changed since the earlier count?" not in tree.wordings("pipeline_next_status", r.present(), r)
    from callbot.core.record import OnFile
    r.on_file = OnFile(as_of="2026-09-01", identified=3, started=1)
    assert "What changed since the earlier count?" in tree.wordings("pipeline_next_status", r.present(), r)
    r.on_file = OnFile(as_of="2026-09-01")                                          # a file with no count licenses nothing
    assert "What changed since the earlier count?" not in tree.wordings("pipeline_next_status", r.present(), r)


def test_matches_for_other_physicians_are_only_claimed_after_a_lookup_found_them(tree):
    from callbot.postcall.engine import fold
    from callbot.core.record import IdentityReading, TurnReading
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
    from callbot.postcall.engine import fold
    from callbot.core.record import TurnReading
    r = VisitRecord(rep_name="Lauren Reyes")
    fold(r, tree, _Reads(TurnReading(waits=True, outcome="no")), "greet_ready", "Ready to capture the call notes?", "Yep, give me one sec to park.")
    assert r.ready is None and next_node(r, tree) == "pause"
    fold(r, tree, _Reads(TurnReading(move="resume")), "pause", "No problem. Let me know when you are ready.", "okay, parked")
    assert next_node(r, tree) == "id_who"


def test_a_question_to_the_assistant_is_answered_not_paused(tree):
    from callbot.postcall.engine import fold
    from callbot.core.record import TurnReading
    r = identified([M(1), B(3)])
    out = fold(r, tree, _Reads(TurnReading(waits=True, move="question")), "pipeline_next_status", "What is the status?", "Wait, repeat that for me, please.")
    assert out.acted == [] and next_node(r, tree) == "pipeline_next_status"


def test_a_reading_is_cached_under_the_model_that_made_it(tmp_path, tree):
    """One shared cache file replayed the PREVIOUS model's readings after a provider switch in .env: every gate then
    reported the old model's numbers under the new model's name."""
    from callbot.core.comprehend import Comprehender, cache_file
    from callbot.core.record import MoveReading

    class Model:
        def __init__(self, model_id):
            self.model_id = model_id

        def complete(self, system, messages, response_model=None):
            return json.dumps({"move": "answers"})

    base = str(tmp_path / "readings.jsonl")
    a, b = Model("gpt-5.4-mini"), Model("MiniMax-M3")
    assert cache_file(base, a) != cache_file(base, b)
    assert cache_file(base, a).name == "readings.gpt-5.4-mini.jsonl"
    assert cache_file(None, a) is None
    assert cache_file(base, Model("vendor/some model:v1")).name == "readings.vendor_some_model_v1.jsonl"

    first = Comprehender(a, tree, cache_path=base)
    first._call("system", "user", MoveReading)
    assert cache_file(base, a).exists() and not cache_file(base, b).exists()
    other = Comprehender(b, tree, cache_path=base)
    assert other._cache == {}                       # the other model starts with nothing of the first model's
    again = Comprehender(Model("gpt-5.4-mini"), tree, cache_path=base)
    assert len(again._cache) == 1                   # the same model finds its own reading again


# ---- the decision READS THE CONVERSATION (2026-09-19, domain review 4: "the bot is picking the questions directly from the
# ---- node id, due to this context is missing") ----

def _heard(gives="NOTHING", words="", restated="", ruled_out=None, missing=()):
    return {"words": words, "gives": gives, "restated": restated, "ruled_out": ruled_out, "missing": list(missing)}


def _memory(r: VisitRecord, *lines: str) -> VisitRecord:
    r.memory, r.convo = True, list(lines)
    return r


def test_every_question_the_tree_can_ask_states_what_it_asks_for(tree):
    """A question the bot cannot describe is a question it emits blindly. Identity and flow lines ask for nothing."""
    content = {n.id for b in tree.branches for top in b.nodes for n in top.walk()} | {"opener_broad", "ae_reported", "pqc_reported"}
    content -= {"id_lookup", "other_hcps_names", "other_hcps_confirm"}              # the identity flow has its own readings
    missing = sorted(n for n in content if not tree.asks_for(n))
    assert not missing, f"no `asks_for` in the tree's `questions` for: {missing}"
    unknown = sorted(q for q in tree.questions if tree.node(q) is None)
    assert not unknown, f"`questions` describes nodes that do not exist: {unknown}"
    slots = {"dr": "Doctor Kim", "he": "he", "his": "his", "rep": "Lauren"}
    for q in tree.questions:
        assert "{" not in tree.canonical(q), f"{q}: no wording a reading can be shown"
        for pid, part in tree.parts(q).items():
            assert part.get("asks_for") and part.get("ask"), f"{q}.{pid}: a part needs what it asks for and a wording"
            for wording in part["ask"]:
                wording.format(**slots)                                              # a part's wording needs no slot we may not have


def test_without_a_memory_the_decision_is_the_plain_walk(tree):
    from callbot.postcall.policy import decide
    r = identified([M(1), B(3)])
    assert decide(r, tree) == next_node(r, tree) == "pipeline_next_status"


def test_a_question_whose_premise_the_rep_ruled_out_is_not_asked_and_that_is_said_aloud(tree):
    """'No insertions scheduled right now - he wants the follow-up cystoscopy before deciding' was followed by 'is there a
    specific upcoming insertion timing already on the calendar?'."""
    from callbot.postcall.policy import decide
    r = _memory(identified([M(1), B(3)]), "AI : ...", "REP: No insertions are planned, he wants the cystoscopy first.")
    ask(r, "pipeline_next_status")

    def hear(node):
        if node == "insertion_timing_site":
            return _heard(ruled_out={"words": "No insertions are planned", "restated": "no insertions are planned for now"})
        return _heard()

    nxt = decide(r, tree, hear=hear)
    assert nxt != "insertion_timing_site" and "insertion_timing_site" in r.not_applicable
    assert r.not_applicable["insertion_timing_site"]["words"] == "No insertions are planned"      # the log keeps WHY
    assert r.say_back and r.say_back[0]["restated"] == "no insertions are planned for now"         # never skipped in silence
    assert next_node(r, tree) == nxt                                                               # and it stays dropped


def test_what_the_rep_already_gave_is_taken_filed_and_said_back(tree):
    from callbot.postcall.policy import decide
    r = _memory(identified([B(1)]), "AI : ...", "REP: The office wasn't ready to put anything on the calendar.")
    ask(r, "decision_status", "delaying")
    ask(r, "access_blocker")
    assert next_node(r, tree) == "insertion_scheduled"
    nxt = decide(r, tree, hear=lambda n: _heard("ALL", "wasn't ready to put anything on the calendar", "nothing is on the calendar yet")
                 if n == "insertion_scheduled" else _heard())
    assert nxt == "site_and_support" and r.taken == ["insertion_scheduled"]
    assert r.said["insertion_scheduled"] == ["wasn't ready to put anything on the calendar"]       # the rep's words ARE the answer
    assert r.say_back[0]["restated"] == "nothing is on the calendar yet"


def test_a_final_anything_else_is_never_answered_by_earlier_words(tree):
    from callbot.postcall.policy import decide
    r = _memory(identified([B(1)]), "AI : ...", "REP: The main issue is the coverage change.")
    for n in ("decision_status", "access_blocker", "insertion_scheduled", "site_and_support", "insertion_support",
              "profile_criteria", "profile_post_bcg"):
        ask(r, n, "delaying" if n == "decision_status" else "")
    assert next_node(r, tree) == "challenge_sweep"
    nxt = decide(r, tree, hear=lambda n: _heard("ALL", "The main issue is the coverage change", "coverage is the main issue"))
    assert nxt == "challenge_sweep" and not r.taken                                  # asked - building on what was heard
    assert r.heard["challenge_sweep"]["restated"] == "coverage is the main issue"


def test_that_did_not_come_up_is_an_answer_not_a_reason_to_ask_again(tree):
    """Live: 'That did not come up.' -> 'Coming back to my question - what does she usually do after BCG failure?'"""
    from callbot.postcall.policy import decide
    r = _memory(identified([M(1), B(3)]), "AI : What does he usually do after BCG failure?", "REP: That did not come up.")
    for n in ("pipeline_next_status", "insertion_timing_site", "insertion_support", "pipeline_barriers", "profile_criteria", "profile_post_bcg"):
        ask(r, n)
    r.reask = "profile_post_bcg"                                                      # the answers reading left it open
    nxt = decide(r, tree, hear=lambda n: _heard("ALL", "That did not come up", "that did not come up") if n == "profile_post_bcg" else _heard())
    assert nxt != "profile_post_bcg" and r.reask == "" and "profile_post_bcg" in r.taken


def test_words_that_are_not_the_reps_own_count_as_nothing_heard(tree):
    """PROOF, not trust: a reading that 'quotes' what the rep never said must not drop a question."""
    from callbot.core.comprehend import Comprehender, _all_in

    said = "the main issue right now is coverage change. They were not ready to lock procedure timing."
    assert _all_in("the main issue right now is coverage change ... not ready to lock procedure timing", said)
    assert not _all_in("the main issue right now is coverage change ... the doctor decided against it", said)

    class Model:
        model_id = "fake"

        def complete(self, system, messages, response_model=None):
            if response_model.__name__ == "HeardReading":
                return json.dumps({"rep_words": "nothing will ever be scheduled", "restated": "nothing will be scheduled", "gives": "ALL"})
            return json.dumps({"ruling_words": "the doctor decided against it", "premise": "RULED_OUT", "restated": "the doctor decided against it"})

    comp = Comprehender(Model(), tree, cache_path=None)
    h = comp.hear(["AI : ...", "REP: " + said], "insertion_timing_site", tree.canonical("insertion_timing_site"))
    assert h["gives"] == "NOTHING" and h["words"] == "" and h["ruled_out"] is None


def test_a_two_part_question_asks_only_for_the_part_still_missing(tree, inv):
    """'The remaining 3 are not scheduled yet' -> 'Is there a specific upcoming insertion timing already on the calendar, and
    where does the insertion take place?'. Now: what was heard is said back, and only the site is asked."""
    from callbot.postcall.engine import DebriefEngine

    class Hears:
        def hear(self, convo, node_id, question):
            if node_id == "insertion_timing_site":
                return _heard("PART", "the remaining 3 are not scheduled yet", "the remaining 3 are not scheduled yet", missing=["site"])
            return _heard()

        def outcome(self, *a, **k):
            return ""

    eng = DebriefEngine(tree, inv, Hears(), rep_name="Lauren Reyes", seed=1)
    eng.record = _memory(identified([M(1), B(3)]), "AI : ...",
                         "REP: He talked us through the week. The remaining 3 are not scheduled yet. He wants the tumour board first.")
    eng.record.identified, eng.record.started = 4, 1
    ask(eng.record, "pipeline_next_status", "none_moving")
    line = eng._next()
    assert eng._last[0] == "insertion_timing_site"
    assert line == "You mentioned the remaining 3 are not scheduled yet. Do you know where the insertion will take place?"


def test_whatever_is_taken_is_always_audible(tree, inv):
    from callbot.postcall.engine import DebriefEngine
    eng = DebriefEngine(tree, inv, _Reads(None), rep_name="Lauren Reyes", seed=1)
    assert eng._heard_line("heard_taken", {"restated": "nothing is on the calendar yet"}, always=True) == "Understood - nothing is on the calendar yet."
    assert eng._heard_line("heard_taken", {"restated": "", "words": "not at the moment"}, always=True) == 'You said: "not at the moment".'
    long_words = " ".join(["word"] * 30)
    assert eng._heard_line("heard_taken", {"restated": "", "words": long_words}, always=True) == "I have that from what you said earlier."
    assert eng._heard_line("heard_part", {"restated": "", "words": long_words}) == ""              # nothing HAS to be said before an asked question


def test_the_next_insertion_is_licensed_by_what_the_rep_said_never_by_position(tree):
    """Domain review 4, call 2: nothing was scheduled, yet 'is the next insertion clear?' - licensed by the patient's place
    on the pathway (C)."""
    r = identified([C(1)])
    r.outcomes["insertion_scheduled"] = "not_scheduled"
    allowed = tree.wordings("challenge_sweep", r.present(), r)
    assert allowed and not any("upcoming" in w or "next insertion" in w for w in allowed)
    r2 = identified([C(1)])
    r2.outcomes["insertion_scheduled"] = "scheduled"
    assert any("upcoming" in w or "next insertion" in w for w in tree.wordings("challenge_sweep", r2.present(), r2))


def test_the_recap_reads_everything_the_rep_said_on_a_question():
    r = VisitRecord(rep_name="x")
    # the fullest answer wins: the short fragment filed before the question was asked no longer hides it
    r.said["access_blocker"] = ["the main issue right now is coverage change",
                                "Coverage changed recently, so the office is rechecking what the patient responsibility will look like."]
    assert "rechecking" in r.recap_words("access_blocker")
    r.said["site"] = ["ASC Princeton", "ASC Princeton"]
    assert r.recap_words("site") == "ASC Princeton"


def test_a_memory_reading_started_ahead_is_joined_not_repeated(tree):
    """Latency: the reading for the likely next question starts while the reply is still being read. The decision must
    then FIND it (or wait for it) - never pay for the same reading twice."""
    import threading
    import time

    from callbot.core.comprehend import Comprehender

    calls, lock = [], threading.Lock()

    class Slow:
        model_id = "fake"

        def complete(self, system, messages, response_model=None):
            with lock:
                calls.append(response_model.__name__)
            time.sleep(0.15)
            if response_model.__name__ == "HeardReading":
                return json.dumps({"rep_words": "nothing is scheduled yet", "restated": "", "still_missing": "site", "gives": "PART"})
            return json.dumps({"ruling_words": "", "premise": "STANDS", "restated": ""})

    comp = Comprehender(Slow(), tree, cache_path=None)
    convo = ["AI : What is the status of the next identified patients?", "REP: nothing is scheduled yet"]
    question = tree.canonical("insertion_timing_site")
    comp.hear_ahead(convo, [("insertion_timing_site", question)])
    time.sleep(0.03)                                   # the guess is in flight
    h = comp.hear(convo, "insertion_timing_site", question)
    assert h["gives"] == "PART" and h["missing"] == ["site"]
    assert sorted(calls) == ["HeardReading", "PremiseReading"]          # each reading made ONCE


def test_a_guess_made_ahead_never_holds_the_workers_its_own_reading_needs(tree):
    """A guess made ahead WAITS on the readings it starts. In the shared reading pool, enough guesses at once held every
    worker waiting on readings that could never start - and `decide`, joining them, waited forever. Measured LIVE with no
    model (the real API, the real 32 workers, a fake model that sleeps like one): 16 calls at once and every call hung;
    with the guesses on workers of their own, 32 calls at once and none did. A busy pool is modelled with 2 workers."""
    import json
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from callbot.core.comprehend import Comprehender

    class Fast:
        model_id = "fake"

        def complete(self, system, messages, response_model=None):
            if response_model.__name__ == "HeardReading":
                return json.dumps({"rep_words": "", "restated": "", "still_missing": "", "gives": "NOTHING"})
            return json.dumps({"ruling_words": "", "premise": "STANDS", "restated": ""})

    comp = Comprehender(Fast(), tree, cache_path=None)
    comp._pool = ThreadPoolExecutor(max_workers=2)                 # every worker of the reading pool is taken
    convo = ["AI : What came up?", "REP: nothing is scheduled yet"]
    comp.hear_ahead(convo, [(n, tree.canonical(n)) for n in ("insertion_timing_site", "pipeline_barriers", "profile_criteria")])
    heard = {}
    t = threading.Thread(target=lambda: heard.update(h=comp.hear(convo, "access_blocker", tree.canonical("access_blocker"))),
                         daemon=True)
    t.start()
    t.join(timeout=10)
    stuck = t.is_alive()
    comp._pool.shutdown(wait=False, cancel_futures=True)           # a failing run must not leave a stuck pool behind
    assert not stuck, "decide never got its reading: the guesses hold the workers their own readings need"
    assert heard["h"]["gives"] == "NOTHING"


# ---- from READING the live gate's flagged lines (dev, 2026-09-19): the memory reaches identity, re-asks and the sweep ----

def test_a_question_is_asked_again_only_when_the_rep_said_nothing_to_it(tree):
    """Live: 'we didn't get deep into his algorithm ... he's moving directly to INLEXZO for the approved patient' ->
    'Coming back to my question - how does he think through options once BCG is no longer working?'"""
    from callbot.postcall.policy import decide
    r = _memory(identified([M(1), B(3)]), "AI : How does he think through options?", "REP: we didn't get deep into that, he goes straight to INLEXZO")
    for n in ("pipeline_next_status", "insertion_timing_site", "insertion_support", "pipeline_barriers", "profile_criteria", "profile_post_bcg"):
        ask(r, n)
    r.reask = "profile_post_bcg"
    nxt = decide(r, tree, hear=lambda n: _heard("ALL", "we didn't get deep into that", "that did not come up") if n == "profile_post_bcg" else _heard())
    assert nxt != "profile_post_bcg" and "profile_post_bcg" in r.taken and r.reask == ""
    assert r.say_back == []                                  # the reply was just given: no 'you mentioned' about it

    # 'partly' never closes a question: a tangent that merely sits near it must not let the rep walk past it
    r1 = _memory(identified([M(1), B(3)]), "AI : How does he think through options?", "REP: the hospital just switched GPO contracts")
    for n in ("pipeline_next_status", "insertion_timing_site", "insertion_support", "pipeline_barriers", "profile_criteria", "profile_post_bcg"):
        ask(r1, n)
    r1.reask = "profile_post_bcg"
    assert decide(r1, tree, hear=lambda n: _heard("PART", "the hospital just switched GPO contracts")) == "profile_post_bcg"
    assert "profile_post_bcg" not in r1.taken

    r2 = _memory(identified([M(1), B(3)]), "AI : How does he think through options?", "REP: sorry, one second")
    for n in ("pipeline_next_status", "insertion_timing_site", "insertion_support", "pipeline_barriers", "profile_criteria", "profile_post_bcg"):
        ask(r2, n)
    r2.reask = "profile_post_bcg"
    assert decide(r2, tree, hear=lambda n: _heard()) == "profile_post_bcg"            # nothing was said to it: once more


def test_a_sweep_that_was_asked_is_answered_by_its_reply(tree):
    """Live: 'Just the weather piece - no other concerns came up.' -> 'Coming back to my question - Any other challenges or
    concerns to note for this account?'. The sweep is protected from EARLIER words only until it has been asked."""
    from callbot.postcall.policy import decide
    r = _memory(identified([B(1)]), "AI : Any other challenges?", "REP: Just the weather piece - no other concerns came up.")
    for n in ("decision_status", "access_blocker", "insertion_scheduled", "site_and_support", "insertion_support",
              "profile_criteria", "profile_post_bcg", "challenge_sweep"):
        ask(r, n, "delaying" if n == "decision_status" else "")
    r.reask = "challenge_sweep"
    nxt = decide(r, tree, hear=lambda n: _heard("ALL", "no other concerns came up", "no other concerns came up"))
    assert nxt == "close" and r.reask == ""


def test_who_was_visited_is_heard_at_the_ready_check(tree):
    """Live, 6 of 12 flagged re-asks: 'Yeah, ready. Just saw Dr. Lauren Bishop at Metro Regional Urology in Atlanta.' ->
    'Who did you meet with, and what was the account name and location?'"""
    from callbot.postcall.engine import hear_for
    from callbot.postcall.policy import decide
    from callbot.core.record import IdentityReading

    class Hears:
        def hear(self, convo, node_id, question):
            return _heard("PART", "Just saw Dr. Lauren Bishop at Metro Regional Urology in Atlanta") if node_id == "id_who" else _heard()

        def identity(self, question, words):
            return IdentityReading(hcp_name="Dr. Lauren Bishop", last_name="Bishop", account="Metro Regional Urology",
                                   location="Atlanta", has_first_and_last_name=True)

        def outcome(self, *a, **k):
            return ""

    r = _memory(VisitRecord(rep_name="Carlos Diaz", ready=True), "AI : Ready to capture the call notes?",
                "REP: Yeah, ready. Just saw Dr. Lauren Bishop at Metro Regional Urology in Atlanta.")
    ask(r, "greet_ready", "yes")
    comp = Hears()
    nxt = decide(r, tree, hear=lambda n: hear_for(r, tree, comp, n))
    assert nxt == "id_lookup" and "id_who" in r.taken                      # neither who, nor the full name, is asked again
    assert r.identity.hcp_name == "Dr. Lauren Bishop" and r.identity.account == "Metro Regional Urology"
    assert r.say_back == []                                                 # the roster confirmation says the identity back


def test_the_label_follows_what_the_reading_itself_says_is_missing(tree):
    """Live: 'You mentioned she is proceeding with INLEXZO ... is Doctor O'Dell proceeding, delaying, not starting, or still
    undecided?' - the reading said PART while naming nothing that was missing."""
    from callbot.core.comprehend import Comprehender

    def model(still_missing):
        class Model:
            model_id = "fake"

            def complete(self, system, messages, response_model=None):
                if response_model.__name__ == "HeardReading":
                    return json.dumps({"rep_words": "she decided to start INLEXZO", "restated": "", "still_missing": still_missing, "gives": "PART"})
                if response_model.__name__ == "PremiseReading":
                    return json.dumps({"ruling_words": "", "premise": "STANDS"})
                if response_model.__name__ == "NothingLeftReading":
                    return json.dumps({"would_say": "", "verdict": "NOTHING_NEW"})
                return json.dumps({})
        return Model()

    convo = ["AI : What came up?", "REP: she decided to start INLEXZO for the one patient"]
    q = tree.canonical("decision_status")
    assert Comprehender(model(""), tree, cache_path=None).hear(convo, "decision_status", q)["gives"] == "ALL"
    assert Comprehender(model("whether she is delaying"), tree, cache_path=None).hear(convo, "decision_status", q)["gives"] == "PART"


def test_a_whether_question_is_answered_when_the_reps_words_state_one_of_its_outcomes(tree):
    """The memory reading flipped between PART and ALL on "the office wasn't ready to put anything on the calendar". The
    outcome reading (the rep's words as proof) decides: a stated outcome IS the answer to a 'whether' question."""
    from callbot.postcall.engine import hear_for

    class Hears:
        def __init__(self, stated):
            self.stated = stated

        def hear(self, convo, node_id, question):
            return _heard("PART", "the office was not ready to put anything on the calendar")

        def outcome(self, node, question, words, options):
            return self.stated

    r = _memory(identified([B(1)]), "AI : ...", "REP: the office was not ready to put anything on the calendar")
    h = hear_for(r, tree, Hears("not_scheduled"), "insertion_scheduled")
    assert h["gives"] == "ALL" and r.outcomes["insertion_scheduled"] == "not_scheduled"
    r2 = _memory(identified([B(1)]), "AI : ...", "REP: the office was not ready to put anything on the calendar")
    assert hear_for(r2, tree, Hears(""), "insertion_scheduled")["gives"] == "PART"          # nothing stated: it is asked
    r3 = _memory(identified([M(1), B(3)]), "AI : ...", "REP: the remaining 3 are not scheduled yet")
    assert hear_for(r3, tree, Hears("none_moving"), "pipeline_next_status")["gives"] == "PART"   # an OPEN question stays open


def test_the_line_after_a_say_back(tree, inv):
    from callbot.postcall.engine import DebriefEngine
    eng = DebriefEngine(tree, inv, _Reads(None), rep_name="Lauren Reyes", seed=3)
    eng.record = _memory(identified([M(1), B(3)]), "AI : ...",
                         "REP: Two are moving. The 4th patient still has no prior authorization. The others are fine.")
    now = len(eng.record.convo)
    eng.record.heard["challenge_sweep"] = {"words": "the 4th patient still has no prior authorization",
                                           "restated": "the 4th patient still has no prior authorization", "gives": "PART", "at": now}
    line, _bare = eng._say("challenge_sweep")
    # not '... like prior authorization, coverage ...' right after saying the prior authorization back
    assert line == "You mentioned the 4th patient still has no prior authorization. Any other challenges or concerns to note for this account?"
    eng.record.heard["id_name"] = {"words": "I have met dr.fulton", "restated": "you met with dr. fulton", "gives": "PART", "at": now}
    assert "You mentioned" not in eng._say("id_name")[0]                  # who was visited is said back by the roster line


def test_a_question_is_dropped_only_when_nothing_confirms_its_premise_and_a_second_look_agrees(tree):
    """Domain review call 2, replayed: 'what is the specific blocker?' was dropped as not applicable on the words 'the main
    issue right now is coverage change' - words that CONFIRM an access issue. A dropped question is a lost question."""
    from callbot.core.comprehend import Comprehender

    def model(confirming, second_look):
        class Model:
            model_id = "fake"

            def complete(self, system, messages, response_model=None):
                name = response_model.__name__
                if name == "HeardReading":
                    return json.dumps({"rep_words": "", "gives": "NOTHING"})
                if name == "PremiseReading":
                    return json.dumps({"confirming_words": confirming, "ruling_words": "nothing will be scheduled",
                                       "premise": "RULED_OUT", "restated": "nothing will be scheduled"})
                if name == "RulesOutReading":
                    return json.dumps({"says_about_it": "x", "verdict": second_look})
                return json.dumps({"differs": "", "outcome": "FAITHFUL"})
        return Model()

    convo = ["AI : ...", "REP: the main issue is coverage, and nothing will be scheduled"]
    q = tree.canonical("insertion_timing_site")
    hear = lambda m: Comprehender(m, tree, cache_path=None).hear(convo, "insertion_timing_site", q)["ruled_out"]
    assert hear(model("", "NOT_THE_CASE")) is not None                       # nothing confirms it, the second look agrees
    assert hear(model("the main issue is coverage", "NOT_THE_CASE")) is None  # something CONFIRMS what is presumed: it stands
    assert hear(model("", "STILL_POSSIBLE")) is None                          # the second look does not agree: it is asked


def test_the_memory_of_the_conversation_never_keeps_a_patient_identifier_or_chatter(tree):
    """The hand suite caught it: `record.convo` kept the rep's raw words, so a blurted patient name was stored after all."""
    from callbot.postcall.engine import fold
    from callbot.core.record import TurnReading
    r = identified([M(1), B(3)])
    fold(r, tree, _Reads(TurnReading(events=["patient_identifier"], identifier_quote="Mr. Smith")), "pipeline_next_status",
         "What is the status?", "Mr. Smith is next, he is 67.")
    assert "Smith" not in json.dumps(r.model_dump())
    r2 = identified([M(1), B(3)])
    fold(r2, tree, _Reads(TurnReading(move="off_topic")), "pipeline_next_status", "What is the status?", "Did you catch the game last night?")
    assert "game last night" not in json.dumps(r2.model_dump())
    assert r2.convo[-1].startswith("REP: [") and r2.convo[-2] == "AI : What is the status?"


def test_proof_is_per_sentence_so_a_quote_gathered_from_two_replies_still_counts():
    """A CORRECT reading was thrown away: the model quoted two of the rep's sentences from different replies joined with a
    full stop, the proof check wanted them side by side, and 'has an insertion been scheduled yet?' was asked anyway."""
    from callbot.core.comprehend import _all_in
    said = ("The main issue right now is coverage change. The office wasn't ready to put anything on the calendar until that step "
            "is clearer. He is delayed until the access step is resolved. They were not ready to lock procedure timing until that is resolved.")
    assert _all_in("The office wasn't ready to put anything on the calendar until that step is clearer. "
                   "They were not ready to lock procedure timing until that is resolved.", said)
    assert not _all_in("The office wasn't ready to put anything on the calendar until that step is clearer. "
                       "The doctor decided against INLEXZO.", said)                       # every sentence must be the rep's


def test_a_number_corrected_inside_the_opening_narrative_is_the_answer_not_a_correction(tree):
    """'Currently he has 3 patients - actually 4 identified now.' was met with 'Thanks - I've corrected that.' although
    nothing was on record yet to correct."""
    from callbot.postcall.engine import fold
    from callbot.core.record import TurnReading
    r = VisitRecord(rep_name="Carlos Diaz", ready=True)
    for n in ("greet_ready", "id_who", "id_lookup", "id_confirm_match"):
        ask(r, n)
    r.identity.confirmed = True
    reading = TurnReading(move="correction", placement=PlacementReading(cases=[B(4), M(1)], identified=4, started=1))
    out = fold(r, tree, _Reads(reading), "opener_broad", "What came up?", "He has 3 patients - actually 4 identified now. 1 started.")
    assert out.move == "answers" and r.corrections == [] and r.identified == 4
    # later in the call the same move IS a correction: there is something on record to correct
    later = TurnReading(move="correction", placement=PlacementReading(cases=[B(5), M(1)], identified=5, started=1))
    out2 = fold(r, tree, _Reads(later), "pipeline_next_status", "What is the status?", "Actually it is 5 identified, not 4.")
    assert out2.move == "correction" and r.identified == 5


def test_a_question_is_taken_as_answered_only_when_a_second_look_agrees(tree):
    """The small model, 1 time in 6, took 'any barriers?' as answered on 'they are still confirming timing and readiness' -
    a status, not a barrier. A skipped question is a LOST question; asking once too often, with a say-back, is cheap."""
    from callbot.core.comprehend import Comprehender

    def model(second_look):
        class Model:
            model_id = "fake"

            def complete(self, system, messages, response_model=None):
                name = response_model.__name__
                if name == "HeardReading":
                    return json.dumps({"rep_words": "They are still confirming timing and readiness", "restated": "", "still_missing": "", "gives": "ALL"})
                if name == "NothingLeftReading":
                    return json.dumps({"would_say": "the same thing again", "verdict": second_look})
                return json.dumps({"ruling_words": "", "confirming_words": "", "premise": "STANDS"})
        return Model()

    convo = ["AI : What is the status?", "REP: They are still confirming timing and readiness before moving forward."]
    q = tree.canonical("pipeline_barriers")
    assert Comprehender(model("SOMETHING_NEW"), tree, cache_path=None).hear(convo, "pipeline_barriers", q)["gives"] == "PART"   # it is asked
    assert Comprehender(model("NOTHING_NEW"), tree, cache_path=None).hear(convo, "pipeline_barriers", q)["gives"] == "ALL"


def test_the_bot_says_a_thing_back_once_not_before_every_question(tree, inv):
    """Live on the small model: 'the office isn't ready to put anything on the calendar' was said back before three
    questions in a row. A person acknowledges it once."""
    from callbot.postcall.engine import DebriefEngine
    eng = DebriefEngine(tree, inv, _Reads(None), rep_name="Lauren Reyes", seed=2)
    eng.record = _memory(identified([B(1)]), "AI : ...",
                         "REP: We went through the list. The office is not ready to put anything on the calendar. He wants the approval first.")
    now = len(eng.record.convo)
    heard = {"words": "The office is not ready to put anything on the calendar.", "restated": "the office is not ready to put anything on the calendar",
             "gives": "PART", "at": now}
    eng.record.heard["challenge_sweep"] = dict(heard)
    assert eng._say("challenge_sweep")[0].startswith("You mentioned the office is not ready")
    eng.record.heard["pipeline_barriers"] = dict(heard)
    assert "You mentioned" not in eng._say("pipeline_barriers")[0]           # the same words: not said back again
    eng.record.heard["pipeline_barriers"] = {**heard, "words": heard["words"] + " The site may be the main office.",
                                             "restated": "the site may be the main office"}
    assert eng._say("pipeline_barriers")[0].startswith("You mentioned the site may be the main office")   # something NEW


def test_a_restatement_never_carries_the_join_marks_into_speech(tree):
    from callbot.core.comprehend import Comprehender

    class Model:
        model_id = "fake"

        def complete(self, system, messages, response_model=None):
            return json.dumps({"differs": "", "outcome": "FAITHFUL"})

    comp = Comprehender(Model(), tree, cache_path=None)
    assert comp._speakable("x", "nothing is on the calendar yet ... the fourth patient awaits prior authorization") == \
        "nothing is on the calendar yet, and the fourth patient awaits prior authorization"


def _file(open_items=(), said=None, rep_id="os_001", **kw):
    """A file left by an earlier call. Everything carries its provenance: whose words, from which call, how old."""
    from callbot.core.record import FileEntry, OnFile, OpenItem
    day = date.today().isoformat()
    items = [OpenItem(kind="barrier", node=n, words=w, restated=w, as_of=day, rep_id=rep_id, call="int_1")
             for n, w in open_items]
    entries = {n: FileEntry(words=w, restated=w, as_of=day, rep_id=rep_id, call="int_1") for n, w in (said or {}).items()}
    return OnFile(as_of=day, counts_as_of=day, counts_rep=rep_id, from_call="int_1", rep_id=rep_id, visits=1,
                  open_items=items, said=entries, **kw)


def test_a_doctor_visited_before_is_greeted_with_what_is_on_file(tree, inv):
    """The domain's own wording 'What changed since the earlier count?' presumes a count from the LAST visit (124 uses in
    their scripts). Without a file the bot cannot say it; with one it says what it has and asks what changed."""
    from callbot.postcall.engine import DebriefEngine
    eng = DebriefEngine(tree, inv, _Reads(None), rep_name="Carlos Diaz", seed=5)
    r = eng.record
    r.ready = True
    for n in ("greet_ready", "id_who", "id_lookup", "id_confirm_match"):
        ask(r, n)
    r.identity.hcp_name, r.identity.confirmed, r.identity.has_first_and_last_name = "Dr. Lawrence Kim", True, True
    r.rep_id_key = "os_001"
    r.on_file = _file(identified=4, started=1)
    line, _ = eng._say("opener_broad")
    assert line.startswith("Last time you logged 4 identified, 1 started.")
    assert "counts" in r.file_voiced
    assert not eng._say("opener_broad")[0].startswith("Last time")              # said once, not before every question


def test_a_question_with_an_answer_on_file_is_asked_as_a_confirmation(tree, inv):
    from callbot.postcall.engine import DebriefEngine
    from callbot.postcall.policy import decide
    eng = DebriefEngine(tree, inv, _Reads(None), rep_name="Carlos Diaz", seed=5)
    eng.record = _memory(identified([M(1), B(3)]), "AI : ...", "REP: He has 4 identified and 1 started.")
    eng.record.identified, eng.record.started = 4, 1
    eng.record.rep_id_key = "os_001"
    eng.record.on_file = _file(identified=3, started=1,
                               open_items=[("pipeline_barriers", "the ASC has no buy-and-bill process yet")])
    nxt = decide(eng.record, tree, hear=lambda n: _heard())                      # the rep has said nothing to these yet
    assert nxt == "pipeline_next_status" and "pipeline_next_status" not in eng.record.taken   # the file never ANSWERS
    for n in ("pipeline_next_status", "insertion_timing_site", "insertion_support"):
        ask(eng.record, n)
    assert decide(eng.record, tree, hear=lambda n: _heard()) == "pipeline_barriers"
    line, _ = eng._say("pipeline_barriers")
    assert line.startswith("Last time you logged the ASC has no buy-and-bill process yet.")
    assert "You mentioned" not in line                                            # never claimed as said in THIS call


def test_the_file_is_only_used_where_the_rep_has_not_spoken(tree):
    from callbot.postcall.policy import decide
    r = _memory(identified([M(1), B(3)]), "AI : ...", "REP: the ASC sorted out buy-and-bill last week.")
    r.on_file = _file(open_items=[("pipeline_barriers", "the ASC has no buy-and-bill process yet")])
    ask(r, "pipeline_next_status")
    decide(r, tree, hear=lambda n: _heard("PART", "the ASC sorted out buy-and-bill last week", "the ASC sorted that out"))
    assert (r.heard.get("insertion_timing_site") or {}).get("from_file") in (None, "")   # the rep spoke: no file line


def test_the_domains_what_changed_wording_is_preferred_when_a_count_is_on_file(tree):
    r = identified([M(1), B(3)])
    r.identified, r.started = 4, 1
    r.on_file = _file(identified=3, started=1)
    assert tree.wordings("pipeline_next_status", r.present(), r) == ["What changed since the earlier count?"]


def test_a_barrier_left_open_last_time_is_followed_up_even_when_the_rep_spoke_to_that_question(tree):
    """The two-visit run: last call's 'benefits verification not completed' was never mentioned again, because the file
    only spoke where the rep had said nothing at all."""
    from callbot.postcall.policy import decide
    r = _memory(identified([M(1), B(3)]), "AI : ...", "REP: the navigator asked for general education.")
    r.on_file = _file(open_items=[("pipeline_barriers", "the 3rd patient still has no benefits verification")])
    for n in ("pipeline_next_status", "insertion_timing_site", "insertion_support"):
        ask(r, n)
    assert decide(r, tree, hear=lambda n: _heard("PART", "the navigator asked for general education")) == "pipeline_barriers"
    assert r.heard["pipeline_barriers"]["from_file"] == "the 3rd patient still has no benefits verification"
    # but a question the rep HAS fully answered here is not re-opened with last call's words
    r2 = _memory(identified([M(1), B(3)]), "AI : ...", "REP: no barriers at all now, that is cleared.")
    r2.on_file = _file(open_items=[("pipeline_barriers", "the 3rd patient still has no benefits verification")])
    for n in ("pipeline_next_status", "insertion_timing_site", "insertion_support"):
        ask(r2, n)
    decide(r2, tree, hear=lambda n: _heard("ALL", "no barriers at all now, that is cleared", "that is cleared"))
    assert not (r2.heard.get("pipeline_barriers") or {}).get("from_file")


def test_a_settled_answer_is_never_read_back_from_the_file(tree):
    """'Last time you logged For appropriate post-BCG failure patients, he is comfortable considering INLEXZO.' - how a
    doctor picks patients does not change between visits, and the domain asks it fresh every call."""
    from callbot.postcall.policy import decide
    r = _memory(identified([M(1), B(3)]), "AI : ...", "REP: nothing new there.")
    r.on_file = _file(said={"profile_post_bcg": "he is comfortable considering INLEXZO after BCG failure"})
    for n in ("pipeline_next_status", "insertion_timing_site", "insertion_support", "pipeline_barriers", "profile_criteria"):
        ask(r, n)
    assert decide(r, tree, hear=lambda n: _heard()) == "profile_post_bcg"
    assert not (r.heard.get("profile_post_bcg") or {}).get("from_file")


def test_an_open_item_with_no_checked_short_form_is_kept_but_never_spoken(tree):
    from callbot.postcall.policy import decide
    from callbot.core.record import OnFile, OpenItem
    r = _memory(identified([M(1), B(3)]), "AI : ...", "REP: nothing new there.")
    r.on_file = OnFile(open_items=[OpenItem(kind="barrier", node="pipeline_barriers", words="a long unchecked answer", restated="")])
    for n in ("pipeline_next_status", "insertion_timing_site", "insertion_support"):
        ask(r, n)
    assert decide(r, tree, hear=lambda n: _heard()) == "pipeline_barriers"
    assert not (r.heard.get("pipeline_barriers") or {}).get("from_file")


def test_the_bot_never_says_back_the_reply_it_has_just_heard(tree, inv):
    """Live: 'You said: "Nothing more on that". What did Doctor Fulton say about which patients are appropriate?' - the rep
    knows what they said a second ago. A say-back is for what was understood EARLIER in the call."""
    from callbot.postcall.engine import DebriefEngine
    eng = DebriefEngine(tree, inv, _Reads(None), rep_name="Lauren Reyes", seed=4)
    eng.record = _memory(identified([M(1), B(3)]), "AI : Any barriers?", "REP: Nothing more on that.")
    now = len(eng.record.convo)
    eng.record.heard["challenge_sweep"] = {"words": "Nothing more on that", "restated": "there is nothing more", "gives": "PART", "at": now}
    assert "You mentioned" not in eng._say("challenge_sweep")[0]           # the whole of what was just said: nothing to add

    # PART of a long reply IS worth saying back - it shows which part was heard and which question it bears on
    eng2 = DebriefEngine(tree, inv, _Reads(None), rep_name="Lauren Reyes", seed=4)
    eng2.record = _memory(identified([M(1), B(3)]), "AI : What came up?",
                          "REP: He talked us through the week. The ASC has no buy-and-bill process yet. Two patients are fine.")
    eng2.record.heard["challenge_sweep"] = {"words": "The ASC has no buy-and-bill process yet", "restated": "the ASC has no buy-and-bill process",
                                            "gives": "PART", "at": len(eng2.record.convo)}
    assert eng2._say("challenge_sweep")[0].startswith("You mentioned the ASC has no buy-and-bill process")


def test_the_file_carries_who_said_it_when_and_is_not_read_back_once_it_is_old(tree, inv):
    """Saying 'last time you logged ...' about another rep's words, or about something months old, is worse than silence."""
    from callbot.postcall.engine import DebriefEngine
    from callbot.core.record import OnFile
    eng = DebriefEngine(tree, inv, _Reads(None), rep_name="Carlos Diaz", seed=5)
    eng.file_days = 120
    r = eng.record
    r.ready, r.rep_id_key = True, "os_001"
    for n in ("greet_ready", "id_who", "id_lookup", "id_confirm_match"):
        ask(r, n)
    r.identity.hcp_name, r.identity.confirmed, r.identity.has_first_and_last_name = "Dr. Lawrence Kim", True, True

    r.on_file = _file(identified=4, started=1)                                  # this rep, recent
    assert eng._say("opener_broad")[0].startswith("Last time you logged 4 identified, 1 started.")

    r.file_voiced.clear()
    r.on_file = _file(identified=4, started=1, rep_id="os_002")                 # ANOTHER rep: never 'you logged'
    line = eng._say("opener_broad")[0]
    assert "you logged" not in line and "4 identified, 1 started" in line

    r.file_voiced.clear()
    r.on_file = OnFile(identified=4, started=1, as_of="2024-01-05", counts_as_of="2024-01-05", rep_id="os_001")
    assert "identified" not in eng._say("opener_broad")[0]                      # too old to read back as 'last time'


def test_a_say_back_is_only_used_when_the_question_that_follows_asks_for_something_else(tree, inv):
    """Measured on 12 unseen calls: lines beginning with a say-back were judged 'asks what the rep already gave' 27.6% of
    the time, against 5.0% for lines without one. 'You mentioned the main barrier is incomplete outside records. What is
    holding that case back right now?' is worse than simply asking."""
    from callbot.postcall.engine import DebriefEngine
    eng = DebriefEngine(tree, inv, _Reads(None), rep_name="Lauren Reyes", seed=6)
    eng.record = _memory(identified([M(1), B(3)]), "AI : What came up?",
                         "REP: He walked us through it. The outside records are incomplete. Two are fine.")
    now = len(eng.record.convo)
    heard = {"words": "The outside records are incomplete", "restated": "the outside records are incomplete", "gives": "PART", "at": now}

    eng.record.heard["access_blocker"] = dict(heard)                 # same subject, no missing part, no 'other' wording
    ask(eng.record, "decision_status", "delaying")
    assert "You mentioned" not in eng._say("access_blocker")[0]

    eng.record.heard["challenge_sweep"] = dict(heard)                # a catch-all: 'any OTHER challenges' needs the say-back
    line = eng._say("challenge_sweep")[0]
    assert line.startswith("You mentioned the outside records are incomplete.") and "other challenges" in line

    eng2 = DebriefEngine(tree, inv, _Reads(None), rep_name="Lauren Reyes", seed=6)
    eng2.record = _memory(identified([M(1), B(3)]), "AI : ...",
                          "REP: He walked us through it. The remaining 3 are not scheduled yet. Two are fine.")
    eng2.record.identified, eng2.record.started = 4, 1
    ask(eng2.record, "pipeline_next_status", "none_moving")
    eng2.record.heard["insertion_timing_site"] = {"words": "The remaining 3 are not scheduled yet", "restated": "the remaining 3 are not scheduled yet",
                                                  "gives": "PART", "missing": ["site"], "at": len(eng2.record.convo)}
    line2 = eng2._say("insertion_timing_site")[0]                     # the missing half IS asked, so the say-back helps
    assert line2 == "You mentioned the remaining 3 are not scheduled yet. Do you know where the insertion will take place?"


def test_a_short_reply_belongs_to_the_question_it_answered(tree):
    """'not at the moment' was the answer to the SUPPORT question, and it closed the BARRIERS question too - a wrong skip,
    which is the costly mistake. The record knows which question those words were recorded under."""
    from callbot.postcall.engine import hear_for

    class Hears:
        def hear(self, convo, node_id, question):
            return _heard("ALL", "not at the moment", "there is nothing at the moment")

        def outcome(self, *a, **k):
            return ""

    r = _memory(identified([M(1), B(3)]), "AI : What support did they ask for?", "REP: not at the moment")
    ask(r, "insertion_support", reply="not at the moment")
    assert hear_for(r, tree, Hears(), "pipeline_barriers")["gives"] == "NOTHING"      # it answered the support question
    assert hear_for(r, tree, Hears(), "insertion_support")["gives"] == "ALL"          # ...and it answers that one


def test_a_restatement_that_attributes_for_itself_is_dropped_not_repaired(tree):
    """'You mentioned you said the 2nd patient should be scheduled in about two weeks.' The restatement is spliced into the
    domain's own line, so it must be the clause alone. Stripping known openers only ever catches the openers it lists -
    'as you noted' would be spliced in just the same - so such a restatement is DROPPED and the bot simply asks."""
    from callbot.core.comprehend import Comprehender, _attributes

    assert _attributes("you said the 2nd patient should be scheduled")
    assert _attributes("As you noted, the ASC has no buy-and-bill process")
    assert _attributes("From what you shared, nothing is on the calendar")
    assert not _attributes("the 2nd patient should be scheduled in about two weeks")

    class Model:
        model_id = "fake"

        def complete(self, system, messages, response_model=None):
            return json.dumps({"differs": "", "outcome": "FAITHFUL"})

    comp = Comprehender(Model(), tree, cache_path=None)
    assert comp._speakable("x", "you said the 2nd patient is next") == ""
    assert comp._speakable("x", "the 2nd patient is next") == "the 2nd patient is next"


def test_a_lead_in_is_judged_by_meaning_not_by_a_list_of_openers(tree):
    """A list of openers can never be finished. The restatement already goes through a faithfulness check before it may be
    spoken; that check now also says whether it attributes the point to the rep, in whatever words."""
    from callbot.core.comprehend import Comprehender

    def model(lead_in):
        class Model:
            model_id = "fake"

            def complete(self, system, messages, response_model=None):
                return json.dumps({"differs": "", "lead_in": lead_in, "outcome": "FAITHFUL"})
        return Model()

    wording = "per our chat, the 2nd patient is next"                       # no listed opener matches this
    assert Comprehender(model("per our chat"), tree, cache_path=None)._speakable("x", wording) == ""
    assert Comprehender(model(""), tree, cache_path=None)._speakable("x", "the 2nd patient is next") == "the 2nd patient is next"


def test_the_recap_reads_as_sentences_not_as_stitched_fragments():
    """Live: 'Decision: he decided to use INLEXZO for one of them For that second case, he is delaying ...' - two answers
    run together with no sentence break read as one garbled claim."""
    r = VisitRecord(rep_name="x")
    r.said["decision_status"] = ["he decided to use INLEXZO for one of them.",
                                 "For that second case, he is delaying for now",
                                 "and a third thing said later"]
    words = r.recap_words("decision_status")
    assert words == "he decided to use INLEXZO for one of them."        # the fullest ONE, not two claims in one breath
    r.said["one"] = ["just the one answer"]
    assert r.recap_words("one") == "just the one answer"


def test_a_wording_that_presumes_a_post_bcg_context_needs_a_patient_past_bcg(tree):
    """'Does the doctor usually try anything before INLEXZO once the post-BCG status is clear?' was said to a rep who had
    just answered that a broader profile never came up, and there was no patient past BCG on record."""
    no_patient = identified()
    no_patient.flags = ["prospects"]
    said = tree.wordings("profile_post_bcg", no_patient.present(), no_patient)
    assert said and not any("post-BCG status is clear" in w or "no longer working" in w for w in said)
    with_patient = identified([B(2)])
    assert any("post-BCG status is clear" in w or "no longer working" in w
               for w in tree.wordings("profile_post_bcg", with_patient.present(), with_patient))


def test_a_patient_count_is_read_back_only_when_the_rep_stated_it(tree):
    """The recap said '4 identified, 3 started' after 'four active patients, two in induction, one who just finished
    induction, and one pending a maintenance discussion' - the second number is the reading's arithmetic, and the recap
    states it as the rep's. A count is a claim like any other and needs their words as proof."""
    from callbot.core.comprehend import Comprehender
    from callbot.core.record import PlacementReading

    reply = ("Right now she has four active patients, actually two in induction, one who just finished induction, "
             "and one pending a maintenance discussion after cystoscopy.")

    def model(payload):
        class Model:
            model_id = "fake"

            def complete(self, system, messages, response_model=None):
                if response_model.__name__ == "PlacementReading":
                    return json.dumps(payload)
                return json.dumps({"outcome": "A_PATIENT"})
        return Model()

    invented = {"cases": [], "flags": [], "identified_quote": "four active patients", "identified": 4,
                "started_quote": "three already started", "started": 3}
    got = Comprehender(model(invented), tree, cache_path=None).placement("q", reply)
    assert got.identified == 4 and got.started is None          # 'three already started' is nowhere in the reply

    stated = {"cases": [], "flags": [], "identified_quote": "four active patients", "identified": 4,
              "started_quote": "two in induction", "started": 2}
    got2 = Comprehender(model(stated), tree, cache_path=None).placement("q", reply)
    assert got2.identified == 4 and got2.started == 2
    assert isinstance(got2, PlacementReading)


def test_a_rep_who_starts_the_debrief_is_ready_and_the_call_is_never_closed_on_a_misread_no(tree):
    """Live, on the served API: 'yes just a moment' -> pause, then 'I have met with dr shah' was read as a 'no' to the
    ready question, and the bot said 'Thanks Carlos. The note is closed.' Ending the call needs an explicit decline."""
    from callbot.postcall.engine import fold
    from callbot.core.record import TurnReading

    def after_pause(reading):
        r = VisitRecord(rep_name="Carlos Diaz")
        fold(r, tree, _Reads(TurnReading(waits=True, outcome="yes")), "greet_ready", "Ready to capture the call notes?",
             "yes just a moment")
        assert next_node(r, tree) == "pause"
        r.asked.append("pause")
        fold(r, tree, _Reads(reading), "greet_ready", "Ready to capture the call notes?", "reply")
        return r

    started = after_pause(TurnReading(move="more_info", outcome="no"))     # 'I have met with dr shah', misread as a no
    assert started.ready is True and next_node(started, tree) == "id_who"
    declined = after_pause(TurnReading(move="answers", outcome="no"))      # 'not at the moment' - an answer, and a no
    assert declined.ready is False and next_node(declined, tree) is None


def test_a_reply_given_at_a_question_that_asks_for_nothing_still_answers_the_next(tree):
    """'yes just a moment' ... 'I have met with dr shah' is recorded at the ready question, which asks for no content. It
    is the answer to 'who did you meet?' - the short-reply rule once made the ready question its owner, and it was asked."""
    from callbot.postcall.engine import hear_for
    from callbot.core.record import IdentityReading

    class Hears:
        def hear(self, convo, node_id, question):
            return _heard("PART", "I have met with dr shah")

        def identity(self, question, words):
            return IdentityReading(hcp_name="Dr. Shah", last_name="Shah")

        def outcome(self, *a, **k):
            return ""

    r = _memory(VisitRecord(rep_name="Carlos Diaz", ready=True), "AI : Ready?", "REP: I have met with dr shah")
    r.said["greet_ready"] = ["I have met with dr shah"]
    assert hear_for(r, tree, Hears(), "id_who")["gives"] == "ALL" and r.identity.hcp_name == "Dr. Shah"


def test_a_question_taken_from_earlier_words_is_filed_as_sentences_not_with_the_join_marker(tree):
    """The recap read aloud '... until that step is clearer. ... They were not ready ...': the reading's ' ... ' joins two
    passages for PROOF and was filed as the answer verbatim."""
    from callbot.postcall.policy import decide
    r = _memory(identified([B(1)]), "AI : ...", "REP: The office wasn't ready. They were not ready to lock timing.")
    ask(r, "decision_status", "delaying")
    ask(r, "access_blocker")
    decide(r, tree, hear=lambda n: _heard("ALL", "The office wasn't ready ... They were not ready to lock timing", "nothing is on the calendar")
           if n == "insertion_scheduled" else _heard())
    assert r.said["insertion_scheduled"] == ["The office wasn't ready. They were not ready to lock timing."]


# ---- performance: the same readings, only earlier (branch perf/turn-latency) ----

def test_warm_up_reaches_each_model_client_once_and_never_stops_the_service():
    """The first call of each model client paid 9-15 s of connection set-up, and a turn uses three - the first turn after
    a start took 30 s. Warm-up sends one tiny request through each DISTINCT client; a failure is reported, not raised."""
    from callbot.postcall.service import DebriefRuntime

    class Client:
        def __init__(self, fail=False):
            self.calls, self.fail = 0, fail

        def complete(self, system, messages, response_model=None):
            self.calls += 1
            if self.fail:
                raise TimeoutError("no network")
            return "OK"

    reader, speaker = Client(), Client(fail=True)
    rt = DebriefRuntime.__new__(DebriefRuntime)
    rt.comprehender = type("C", (), {"_llm": reader, "_speaker": speaker, "_memory": reader})()   # memory shares the reader
    warmed = rt.warm_up(timeout_s=5)
    assert reader.calls == 1 and speaker.calls == 1                 # a shared client is warmed once
    assert set(warmed) == {"reader", "speaker"} and warmed["reader"].endswith("ms")
    assert warmed["speaker"].startswith("failed") and rt.warmed == warmed


def test_the_memory_reading_is_re_aimed_once_the_first_wave_knows_the_branch(tree, inv):
    """hear-ahead guessed the next question BEFORE the reply was read - wrong exactly when the reply changes the branch
    (the opening narrative: decide +2.2 s). Once the first wave has placed the patients, the real next question is
    known and its memory reading starts while the second wave runs. It is only worth anything if `decide` then FINDS it:
    the reading is cached by (conversation, question), so the aimed conversation must be the one `decide` reads - the
    first version re-folded a record already half-folded, heard a conversation one line longer, and was never joined."""
    from callbot.postcall.engine import DebriefEngine
    from callbot.core.record import TurnReading

    started, aimed, decided = [], set(), set()

    class Comp:
        def hear(self, convo, node_id, question):
            decided.add((tuple(convo), node_id, question))
            return _heard()

        def hear_ahead(self, convo, questions):
            started.append([n for n, _q in questions])
            aimed.update((tuple(convo), n, q) for n, q in questions)

        def read(self, node_id, question, reply, record, on_wave1=None):
            wave1 = TurnReading(move="answers", placement=PlacementReading(cases=[B(1)], identified=1))
            if on_wave1 is not None:
                on_wave1(wave1.model_copy(deep=True))
            return wave1

    eng = DebriefEngine(tree, inv, Comp(), rep_name="Carlos Diaz", seed=1)
    eng.hear_ahead = 2
    eng.record.memory = True
    r = eng.record
    r.ready = True
    for n in ("greet_ready", "id_who", "id_lookup", "id_confirm_match"):
        ask(r, n)
    r.identity.hcp_name, r.identity.confirmed, r.identity.has_first_and_last_name = "Dr. Lawrence Kim", True, True
    eng._last = ("opener_broad", "What came up around treatment paradigm ...?")
    eng.turn("Doctor Kim has one possible INLEXZO patient; the main issue is a coverage change.")
    # the first guess (turn start) cannot know the patient; the second (after wave 1) walks the ELIGIBLE branch
    assert any("decision_status" in names for names in started), started
    assert decided and decided <= aimed, (decided - aimed)        # every reading decide needed was started ahead, same key
    assert r.cases and r.cases[0].phase == "B"                    # the real record is untouched by the simulation's copy
    assert r.asked.count("opener_broad") == 1 and r.convo.count("AI : What came up around treatment paradigm ...?") == 1



# ---- domain feedback 6 (2026-09-22, three review calls): identity by what is KNOWN, a rep who agrees or asks back, a
#      correction that is not about patients, the recap ----

class _Seq:
    """Stands in for the model: hands fold() the prepared readings one after the other, and records what it was asked."""

    def __init__(self, *readings):
        from callbot.core.record import TurnReading
        self.readings, self.calls, self._empty = list(readings), [], TurnReading
        self.hear_ahead = None                              # no hearing ahead in these tests

    def read(self, node_id, question, reply, record, on_wave1=None):
        self.calls.append((node_id, question, reply))
        return self.readings.pop(0) if self.readings else self._empty()


def _after_roster_miss(tree, inv, comp):
    """The domain team's review calls: a doctor the roster does not have, the opener gave the account and its city."""
    from callbot.postcall.engine import DebriefEngine
    eng = DebriefEngine(tree, inv, comp, rep_name="Carlos Diaz", env=Env(roster_match=False), seed=1)
    r = eng.record
    r.ready = True
    r.asked += ["greet_ready", "id_who", "id_name", "id_lookup"]
    r.identity.hcp_name, r.identity.last_name, r.identity.has_first_and_last_name = "dr.Gary bose", "bose", True
    r.identity.account, r.identity.location = "cleveland clinic", "cleveland, Ohio"
    return eng


def test_sure_to_the_spelling_request_waits_for_the_spelling(tree, inv):
    """Domain review, 2026-09-22 (three calls of three): 'Can you spell the last name for me?' - 'sure' - and the bot
    moved on with nothing spelled. The rep AGREED to spell (move `will_do`): the bot says 'Go ahead.', the next reply is
    read against the spelling request, and the memory keeps what was actually said."""
    from callbot.core.record import IdentityReading, TurnReading
    comp = _Seq(TurnReading(move="will_do"), TurnReading(identity=IdentityReading(last_name="Bose")))
    eng = _after_roster_miss(tree, inv, comp)
    spell = "I am not finding an exact match. Can you spell the last name for me?"
    eng._last, eng._pending_line, eng._asked_as["id_spell_last"] = ("id_spell_last", spell), spell, spell
    line = eng.turn("sure")
    assert line in ("Go ahead.", "Please go ahead."), line
    r = eng.record
    assert "id_spell_last" not in r.said                                                  # nothing was recorded as the spelling
    confirm = eng.turn("b-o-s-e")
    assert r.asked.count("id_spell_last") == 2                                            # asked once more (never a third time)
    assert comp.calls[-1] == ("id_spell_last", spell, "b-o-s-e")                          # read against the QUESTION ...
    assert r.convo[-2:] == ["AI : Go ahead.", "REP: b-o-s-e"]                             # ... the memory keeps the LINE
    assert r.identity.spelled and r.identity.last_name == "Bose"
    # the city was given in the opener: the confirmation says it all back - it is never asked again
    assert "id_city_state" not in r.asked
    assert confirm.endswith("I will capture Dr. Gary Bose at Cleveland Clinic in Cleveland, Ohio as provided. Is that correct?"), confirm


def test_the_as_provided_path_is_walked_from_what_is_known(tree, inv):
    """Each step at most twice, and only while the rep gave NOTHING to it; a reply that gives something else instead
    (the account, to the city question - the domain's own review call 4) is their answer."""
    from callbot.core.record import TurnReading
    env = Env(roster_match=False)
    r = _after_roster_miss(tree, inv, _Seq()).record
    assert next_node(r, tree, env) == "id_spell_last"
    r.identity.spelled = True
    assert next_node(r, tree, env) == "id_confirm_as_provided"          # location known from the opener
    r.identity.location = ""
    assert next_node(r, tree, env) == "id_city_state"
    r.asked.append("id_city_state")                                     # 'sure': nothing heard
    assert next_node(r, tree, env) == "id_city_state"
    r.asked.append("id_city_state")
    assert next_node(r, tree, env) == "id_confirm_as_provided"          # never a third time
    r2 = _after_roster_miss(tree, inv, _Seq()).record
    r2.identity.spelled, r2.identity.location = True, ""
    r2.asked.append("id_city_state")
    r2.said["id_city_state"] = ["boston medical center"]                # answered with the account: not asked again
    assert next_node(r2, tree, env) == "id_confirm_as_provided"


def test_a_reply_to_the_city_question_never_becomes_the_account(tree):
    """Live: 'cleveland Ohio' to 'What city and state was the account in?' was read into BOTH fields, and the rep heard
    'I will capture Dr. Chao at cleveland Ohio in cleveland Ohio'. The reply gives the location; an account is taken
    from it only when none is known (the domain's review call: 'boston medical center')."""
    from callbot.postcall.engine import fold
    from callbot.core.record import IdentityReading, TurnReading
    r = VisitRecord(ready=True)
    r.asked += ["greet_ready", "id_who", "id_name", "id_lookup", "id_spell_last"]
    r.identity.hcp_name, r.identity.has_first_and_last_name, r.identity.account = "Dr. Xinzing Chao", True, "cleveland clinic"
    both = TurnReading(identity=IdentityReading(account="cleveland Ohio", location="cleveland Ohio"))
    fold(r, tree, _Reads(both), "id_city_state", "What city and state was the account in?", "cleveland Ohio")
    assert r.identity.account == "cleveland clinic" and r.identity.location == "cleveland Ohio"
    r2 = VisitRecord(ready=True)
    r2.asked += ["greet_ready", "id_who", "id_name", "id_lookup", "id_spell_last"]
    r2.identity.hcp_name, r2.identity.has_first_and_last_name = "Dr. Shah Gouse", True
    fold(r2, tree, _Reads(TurnReading(identity=IdentityReading(account="boston medical center"))), "id_city_state",
         "What city and state was the account in?", "boston medical center")
    assert r2.identity.account == "boston medical center" and r2.said["id_city_state"] == ["boston medical center"]


def test_a_correction_that_is_not_about_patients_leaves_them_where_they_are(tree):
    """Domain review, 2026-09-22: at the recap, 'sorry he tries another product first, instead of INLEXZO, due to cost'
    re-placed 'one or two patients in mind' as eligible with the decision open; the stage moved to B and the bot asked
    whether the doctor was proceeding with that case. A correction re-places patients only when it is ABOUT patients,
    or states a count (proved by the rep's own words)."""
    import json

    from callbot.core.comprehend import Comprehender

    data = {"MoveReading": {"move": "correction", "about_patients": False},
            "PlacementReading": {"cases": [{"who": "one or two patients in mind", "phase": "B", "count": 2}], "flags": ["prospects"]},
            "OutcomeReading": {"outcome": "no"}}

    class Model:
        model_id = "fake"

        def complete(self, system, messages, response_model=None):
            return json.dumps(data.get(response_model.__name__, {})) if response_model is not None else ""

    comp = Comprehender(Model(), tree, cache_path=None)
    r = identified([U(2)], flags=["prospects"])
    words = "sorry he tries with aria product first, instead of inlexzo due to costing issue"
    out = comp.read("close", "Should I close the note here?", words, r)
    assert out.move == "correction" and out.placement is not None and out.placement.cases == [] and out.placement.flags == []
    # a correction ABOUT patients ('oh, and there is another patient') still re-places them
    data["MoveReading"]["about_patients"] = True
    comp._cache.clear()
    out = comp.read("close", "Should I close the note here?", "actually there is another patient they are evaluating", r)
    assert [c.phase for c in out.placement.cases] in (["B"], ["U"])   # kept (the fake's second look leaves eligibility open)
    # ...and a corrected COUNT, proved by the rep's words, is applied without being 'about' a new patient
    data["MoveReading"]["about_patients"] = False
    data["PlacementReading"] = {"cases": [], "identified_quote": "5 identified", "identified": 5}
    comp._cache.clear()
    out = comp.read("close", "Should I close the note here?", "Actually I misspoke earlier - it's 5 identified, not 4.", r)
    assert out.placement.identified == 5 and out.placement.cases == []


def test_the_reason_probe_knows_that_no_candidate_is_its_premise_not_its_answer(tree, inv):
    """Domain review, 2026-09-22: 'Doctor does not have any new patient opportunities right now' was taken as answering
    why there is no candidate, and the probe was never asked; their own scripts ask it every time (107 of 107 openers
    with no patient). The question now SAYS that the absence is its premise (`asks_for`) - measured, the memory then
    separates 'absence only' from 'a reason given' 12/12 - and `ask_always`, tried first, re-asked it of a rep who had
    just given the reason. Heard in PART, the line builds on what was heard."""
    from callbot.postcall.engine import DebriefEngine
    from callbot.postcall.policy import decide
    asks_for = tree.asks_for("no_candidate_barrier")
    assert "does not answer it" in asks_for and "reason" in asks_for and not tree.node("no_candidate_barrier").ask_always
    r = _memory(identified([], flags=["no_current_patients"]), "AI : What came up around treatment paradigm ...?",
                "REP: Doctor does not have any new patient opportunities right now. We reviewed INLEXZO, but there was no active case to capture.")
    words = "Doctor does not have any new patient opportunities right now."
    nxt = decide(r, tree, hear=lambda n: _heard("PART", words, "the doctor has no new patient opportunities right now")
                 if n == "no_candidate_barrier" else _heard())
    assert nxt == "no_candidate_barrier" and "no_candidate_barrier" not in r.taken
    eng = DebriefEngine(tree, inv, _Reads(None), rep_name="Carlos Diaz", seed=1)
    eng.record = r
    line = eng._say("no_candidate_barrier")[0]
    assert line.startswith("You mentioned the doctor has no new patient opportunities right now.") and "another blocker" in line, line
    # the reason GIVEN ('prefers cystectomy, no other in-office workflow') is taken: the probe is not asked again
    r2 = _memory(identified([], flags=["no_current_patients"]), "AI : What came up ...?", "REP: He prefers to send eligible patients to cystectomy earlier.")
    given = "He prefers to send eligible patients to cystectomy earlier."
    assert decide(r2, tree, hear=lambda n: _heard("ALL", given, "he prefers to send eligible patients to cystectomy earlier")
                  if n == "no_candidate_barrier" else _heard()) != "no_candidate_barrier"
    assert "no_candidate_barrier" in r2.taken


def test_a_question_about_the_question_is_answered_with_what_it_means(tree, inv):
    """Domain review, 2026-09-22: 'is this for the new patient or for the old one?' - 'Here is what I have on that:
    2 identified. Coming back to my question - ...'. What the question MEANS is the answer (the tree's `clarify`, else
    'I mean <topic>.'); a request to repeat gets the question; only 'what have you got?' gets the recap."""
    from callbot.postcall.engine import DebriefEngine
    from callbot.core.record import TurnReading
    eng = DebriefEngine(tree, inv, _Reads(None), rep_name="Carlos Diaz", seed=1)
    eng.record = r = identified([M(2)])
    r.started = 2
    q = "Has an INLEXZO insertion been scheduled yet? Please avoid any patient identifiers."
    eng._last, eng._pending_line, eng._asked_as["insertion_scheduled"], r.reask = ("insertion_scheduled", q), q, q, "insertion_scheduled"
    line = eng._say("insertion_scheduled", TurnReading(move="question", asks_about="ABOUT_THE_QUESTION"), "the new patient or the old one?")[0]
    assert line.startswith("I mean any INLEXZO insertion on the calendar") and line.endswith(q) and "Here is what I have" not in line, line
    assert eng._say("insertion_scheduled", TurnReading(move="question", asks_about="REPEAT"), "say that again?")[0] == q
    recorded = eng._say("insertion_scheduled", TurnReading(move="question", asks_about="WHAT_IS_RECORDED"), "what have you got?")[0]
    assert recorded.startswith("Here is what I have on that: 2 started.") and recorded.endswith(q), recorded
    # a question the tree has no clarification for: a plain 'I mean <topic>.'
    q2 = "Did the account ask for any education or prep topics?"
    eng._last, eng._pending_line, eng._asked_as["education_topics"], r.reask = ("education_topics", q2), q2, q2, "education_topics"
    line = eng._say("education_topics", TurnReading(move="question", asks_about="ABOUT_THE_QUESTION"), "what do you mean?")[0]
    assert line == f"I mean {tree.node('education_topics').topic}. {q2}", line


def test_the_recap_reads_back_possible_new_patients_and_counts_patients_on_treatment_as_started(tree):
    """Domain review, 2026-09-22: the recap said '2 identified' of two patients ON INLEXZO and left out 'they might get
    a new eligible patient next week'."""
    r = identified([M(2)])
    r.identified, r.started = None, 2
    assert r.summary() == "2 started"
    r.said["other_patients"] = ["they might get new eligible patient in upcoming week"]
    r.said["insertion_scheduled"] = ["yes they have it already, scheduled at ASC cleveland"]
    recap = r.recap(tree.recap)
    assert "Possible new patients: they might get new eligible patient in upcoming week" in recap, recap
    assert "2 started" in recap


def test_a_name_typed_in_lower_case_is_said_back_as_written():
    from callbot.core.record import Identity, _as_written
    assert _as_written("dr.gary bose") == "Dr. Gary Bose" and _as_written("dr.Gary bose") == "Dr. Gary Bose"
    assert _as_written("Dr. Rachel T. McAdams") == "Dr. Rachel T. McAdams"      # capitals and mixed case are left alone
    assert _as_written("cleveland clinic") == "Cleveland Clinic" and _as_written("Doctorow Smith") == "Doctorow Smith"
    assert Identity(hcp_name="dr.Gary bose").who() == "Dr. Gary Bose"


def test_the_feedback6_tree_authoring_is_sound(tree, inv):
    from callbot.postcall.engine import DebriefEngine
    assert "will_do" in tree.moves
    eng = DebriefEngine(tree, inv, _Reads(None), rep_name="Carlos Diaz", seed=1)
    eng.record = identified([M(1)])
    eng.record.account_barriers = [{"slot": 1, "say": "the prior authorization still pending", "when": "in August"},
                                   {"slot": 2, "say": "cystoscopy slots booked out", "when": "in July"}]
    slots = {k: v for k, v in eng._slots().items() if v}
    for nid in tree.questions:
        for w in tree.clarify(nid):
            assert not w.endswith("?") and w.format(**slots), (nid, w)      # a clarification states, never asks
    assert eng._bridge("go_ahead") in ("Go ahead.", "Please go ahead.")
    assert eng._bridge("clarify_plain", topic="the planned site") == "I mean the planned site."


def test_the_reading_log_records_every_reading_with_its_full_input_and_is_off_by_default(tree, tmp_path):
    """Phase 0 of docs/postcall/SLM_PLAN.md: in-house models are trained on (input, output) pairs logged from the real engine, so
    training matches production. The log must carry the full prompt, the task, the call it belongs to (also for
    readings run in the pool), mark a failed call - and write nothing unless switched on."""
    import json

    from callbot.core.comprehend import LOG_CONTEXT, Comprehender

    class Model:
        model_id = "fake"

        def complete(self, system, messages, response_model=None):
            if response_model is None:
                return "Noted - the ASC has no buy-and-bill process yet"
            if response_model.__name__ == "MoveReading":
                raise RuntimeError("quota")                 # a failed call must be marked, never look like a label
            return json.dumps({})

    comp = Comprehender(Model(), tree, cache_path=None)
    comp.waits("hold on a second")                          # off by default: nothing is written anywhere
    log = tmp_path / "readings.jsonl"
    comp.log_path = str(log)
    token = LOG_CONTEXT.set({"source": "script", "source_id": "42", "turn": 3})
    try:
        comp.waits("hold on a second")
        comp.move("Any barriers?", "no", "", "barriers")
        comp._pool.submit(comp.waits, "one moment").result()   # a reading run in the pool keeps its call context
        comp.reflect("The ASC has no buy-and-bill process yet.")
    finally:
        LOG_CONTEXT.reset(token)
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    tasks = [r["task"] for r in rows]
    assert tasks.count("waits") == 2 and "move" in tasks and "reflect" in tasks
    assert all(r["source"] == "script" and r["source_id"] == "42" and r["turn"] == 3 for r in rows)
    waits = next(r for r in rows if r["task"] == "waits")
    assert "hold on a second" in waits["user"] and waits["system"] and waits["schema"] == "OutcomeReading" and not waits["failed"]
    assert next(r for r in rows if r["task"] == "move")["failed"] is True
    assert next(r for r in rows if r["task"] == "reflect")["output"]["text"].startswith("Noted")


def test_did_any_patients_come_up_is_never_asked_after_the_rep_spoke_of_patients():
    """The open question's `after_heard` wording presumes the rep's earlier words were not about patients (demo run,
    2026-10-13: 'yes he has a patient ...' was followed by 'Did any patients come up as well?')."""
    tree = DebriefTree.load(DEFAULT_PATH)
    r = VisitRecord(ready=True)
    assert tree.after_heard("opener_broad", r) == ["Did any patients come up as well?"]
    r.patients_said = True
    assert tree.after_heard("opener_broad", r) == []
    r = VisitRecord(ready=True, cases=[Case(who="current patient", phase="M")])
    assert tree.after_heard("opener_broad", r) == []
    assert tree.after_heard("opener_broad")                    # without a record: every wording (the inventory, the audit)


def test_the_recap_reads_one_answer_filed_under_several_questions_back_once():
    """Client demo run, 2026-11-03: the opener also gave the decision and the blocker, and the recap read the same words
    under 'The visit', 'Decision' and 'Blocker' - and the patients line again, starting lower case."""
    opener = "he has a patient he wants to start on INLEXZO, but it's not on the formulary yet"
    r = VisitRecord(ready=True, cases=[Case(who="he has a patient he wants to start on INLEXZO", phase="B")])
    r.said = {"opener_broad": [opener], "decision_status": [opener], "access_blocker": ["it's not on the formulary yet"],
              "insertion_scheduled": ["no, nothing until it's listed"]}
    spec = {"nodes": {"opener_broad": "the visit", "decision_status": "decision", "access_blocker": "blocker",
                      "insertion_scheduled": "scheduled"}, "max_items": 4, "max_words": 28}
    out = r.recap(spec)
    assert out.count("he wants to start on INLEXZO") == 1, out
    assert "Decision:" not in out and "Blocker:" not in out and "Scheduled: no, nothing until it's listed" in out, out
    r2 = VisitRecord(ready=True, cases=[Case(who="one patient being evaluated", phase="U")])
    r2.said = {"insertion_scheduled": ["no"]}
    assert "One patient being evaluated" in r2.recap(spec)          # the patients line starts with a capital
