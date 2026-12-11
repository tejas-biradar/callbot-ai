"""DialogueManager driven by a product QUERY GRAPH (offline; fake classifier + surfacer).

Regression cover for the three defects the INLEXZO stress harness surfaced:
  1. a gate answer must ADVANCE the tree and persist the new stage;
  2. while the tree has open nodes it must OUTRANK the generic SURFACE / ACK_CONCERN
     detours - a detour there pushes the pending gate a turn late and the rep's next line
     then scores against the wrong node;
  3. `gate_candidates` must enumerate every outcome of the pending gate (that is what lets
     the API pre-phrase them all in parallel with the classifier).
"""

from __future__ import annotations

from typing import Any, Optional

import pytest

from callbot.compliance import RulesPlusLLMCompliance
from callbot.legacy.dialogue_manager import DialogueManager, PriorityUncoveredSlotPolicy
from callbot.interfaces import Matcher, TelemetrySink
from callbot.models import (
    AgendaItem,
    CallSession,
    MatchResult,
    Phase,
    SlotSchema,
    SlotState,
    TurnAnalysis,
    TurnTelemetry,
)

# A miniature two-gate tree: one gate with a stage-changing "yes", a capture, a second gate.
GRAPH = {
    "id": "qg_test",
    "speculation": {"pool_cap": 3, "max_outcomes": 3},
    "stages": {
        "unknown": {"entry": "g_start"},
        "blocked": {"entry": "c_why"},
        "ready": {"entry": "g_second"},
    },
    "categories": {"blockers": [{"id": "access"}, {"id": "other"}]},
    "nodes": {
        "g_start": {"kind": "gate", "stage": "unknown", "expects": "closed_answer",
                    "topic": "whether anything is blocking the start", "likely": "no",
                    "on": {"no": {"to": "g_second", "set_stage": "ready"},
                           "yes": {"to": "c_why", "set_stage": "blocked"}}},
        "c_why": {"kind": "capture", "stage": "blocked", "captures": "barrier",
                  "expects": "free_text", "topic": "the main blocker",
                  "categories": "blockers", "next": "end"},
        "g_second": {"kind": "gate", "stage": "ready", "expects": "closed_answer",
                     "topic": "whether the date is set", "likely": "yes",
                     "on": {"yes": {"to": "end"}, "no": {"to": "end"}}},
        "end": {"kind": "terminal"},
    },
}


class FakeMatcher(Matcher):
    def match(self, utterance, slot_schema, agenda) -> MatchResult:
        return MatchResult(top_score=0.0, matched_slot=None, matched_agenda_id=None)


class NullTelemetry(TelemetrySink):
    def record_turn(self, telemetry: TurnTelemetry) -> None: ...

    def report(self) -> dict[str, Any]:
        return {}


class FakeClassifier:
    """Returns a queued TurnAnalysis per turn and records the context it was handed."""

    def __init__(self, analyses: list[TurnAnalysis]) -> None:
        self.analyses = list(analyses)
        self.contexts: list[str] = []

    def classify(self, utterance: str, recent: str = "") -> TurnAnalysis:
        self.contexts.append(recent)
        return self.analyses.pop(0) if self.analyses else TurnAnalysis()


class FakeSurfacer:
    """Always has a barrier to surface (so we can prove the tree outranks it) and records
    every stage persisted."""

    def __init__(self) -> None:
        self.stages: list[tuple[str, str]] = []

    def products_for_hcp(self, session):
        return [{"name": "TESTDRUG", "followups": ["flat fallback topic"],
                 "query_graph": GRAPH, "stage": session.qg_stage or "unknown"}]

    def continuity_followups(self, session, limit: int = 3):
        return []

    def set_product_stage(self, session, product: str, stage: str) -> None:
        self.stages.append((product, stage))

    def already_known(self, session, utt):
        return None

    def surface(self, session, utt):
        from callbot.models import SurfacedContext
        return SurfacedContext(id="b1", kind="barrier", text="an account barrier")

    def facts(self, session):
        return []

    def mentioned_products(self, session, utt):
        return []


class _Settings:
    match_threshold = 0.35
    divergence_handling = "defer"


class ProbeMatcher(Matcher):
    """Passes the §4a relevance gate. That gate builds a throwaway "_probe" agenda item from
    the proposed fact and asks the matcher whether it relates to the utterance — so a matcher
    that never matches silently rejects every proposal."""

    def match(self, utterance, slot_schema, agenda) -> MatchResult:
        if any(a.id == "_probe" for a in agenda):
            return MatchResult(top_score=0.9, matched_slot=None, matched_agenda_id="_probe")
        return MatchResult(top_score=0.0, matched_slot=None, matched_agenda_id=None)


def _dm(classifier, surfacer=None, matcher=None):
    return DialogueManager(
        matcher=matcher or FakeMatcher(), policy=PriorityUncoveredSlotPolicy(),
        compliance=RulesPlusLLMCompliance(), telemetry=NullTelemetry(),
        settings=_Settings(), surfacer=surfacer or FakeSurfacer(), classifier=classifier,
    )


def _session(stage: str = "") -> CallSession:
    s = CallSession(id="s", hcp_id="h", rep_id="r", slot_state=SlotState.fresh(),
                    agenda=[AgendaItem(id="a1", hcp_id="h", target_slot="key_points",
                                       priority=1, phrased_question="anything else?")])
    s.phase = Phase.IDENTIFY
    s.qg_stage = stage
    return s


def _identify(dm, sess, surf):
    """Run the IDENTIFY turn that confirms the HCP and loads the tree branch."""
    return dm.process_turn(sess, "I saw Dr. Smith at County Urology")


# ---------------------------------------------------------------------------


def test_identify_loads_the_branch_for_the_stage():
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info")]), surf)
    sess = _session()
    action = _identify(dm, sess, surf)
    assert sess.phase == Phase.CAPTURE
    assert sess.qg_id == "qg_test"
    assert sess.qg_stage == "unknown"
    assert action.kind == "ASK"
    assert action.node_id == "g_start"          # the tree's entry, not the flat fallback
    assert sess.qg_asked == "g_start"
    assert "flat fallback topic" not in action.topics_open


def test_a_mid_tree_stage_reenters_at_its_open_gate():
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info")]), surf)
    sess = _session(stage="ready")
    action = _identify(dm, sess, surf)
    assert action.node_id == "g_second"          # cross-visit continuity


def test_gate_answer_advances_the_tree_and_persists_the_stage():
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),
        TurnAnalysis(intent="provide_info", gate_answer="yes"),
    ]), surf)
    sess = _session()
    _identify(dm, sess, surf)
    action = dm.process_turn(sess, "the payer has not come back yet")
    assert sess.qg_path == ["g_start:yes"]
    assert sess.qg_stage == "blocked"
    assert ("TESTDRUG", "blocked") in surf.stages   # persisted for the next visit
    assert action.node_id == "c_why"                # asked the barrier-capture node


def test_the_other_answer_takes_the_other_branch():
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),
        TurnAnalysis(intent="provide_info", gate_answer="no"),
    ]), surf)
    sess = _session()
    _identify(dm, sess, surf)
    action = dm.process_turn(sess, "nope, all clear")
    assert sess.qg_stage == "ready"
    assert action.node_id == "g_second"


def test_an_unreadable_gate_answer_keeps_walking_instead_of_stranding():
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),
        TurnAnalysis(intent="provide_info", gate_answer=""),   # classifier could not tell
    ]), surf)
    sess = _session()
    _identify(dm, sess, surf)
    action = dm.process_turn(sess, "he was in a rush honestly")
    assert sess.qg_path == []            # no bogus advance
    assert sess.qg_stage == "unknown"
    assert surf.stages == []             # nothing persisted off a guess
    # The branch is not reloaded (we could not read the answer), so the call simply falls
    # back to the ordinary CAPTURE behaviour. What matters is that it continues.
    assert action.kind in ("ASK", "ACKNOWLEDGE", "SURFACE", "ACK_CONCERN")


def test_tree_outranks_the_concern_detour():
    """An objection-tagged turn must NOT become a generic ACK_CONCERN while the tree is
    open - the tree's own capture node is the better engagement of that concern."""
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),
        TurnAnalysis(intent="provide_info", gate_answer="yes", objection=True),
    ]), surf)
    sess = _session()
    _identify(dm, sess, surf)
    action = dm.process_turn(sess, "prior auth is stuck with the payer")
    assert action.kind == "ASK" and action.node_id == "c_why"


def test_tree_outranks_the_surface_detour():
    surf = FakeSurfacer()          # its surface() always returns a barrier
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),
        TurnAnalysis(intent="provide_info", gate_answer="no"),
    ]), surf)
    sess = _session()
    _identify(dm, sess, surf)
    action = dm.process_turn(sess, "all good there")
    assert action.kind == "ASK", "a grounded surface displaced the pending gate"


def test_surface_resumes_once_the_branch_is_drained():
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info"),
                             TurnAnalysis(intent="provide_info")]), surf)
    sess = _session()
    _identify(dm, sess, surf)
    sess.qg_node = ""                             # tree branch complete for this visit
    action = dm.process_turn(sess, "we walked through the new dosing leaflet")
    assert action.kind == "SURFACE"


def test_classifier_is_handed_the_gates_legal_answers():
    surf = FakeSurfacer()
    clf = FakeClassifier([TurnAnalysis(intent="provide_info"),
                          TurnAnalysis(intent="provide_info", gate_answer="no")])
    dm = _dm(clf, surf)
    sess = _session()
    _identify(dm, sess, surf)
    dm.process_turn(sess, "nothing blocking")
    ctx = clf.contexts[-1]
    assert "gate_answer to exactly one of: no | yes" in ctx
    assert "decline_more" in ctx          # a closing must not be eaten as a gate answer


def test_gate_candidates_cover_every_outcome():
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info")]), surf)
    sess = _session()
    _identify(dm, sess, surf)             # leaves g_start pending
    cands = dm.gate_candidates(sess)
    assert {c.node_id for c in cands} == {"g_second", "c_why"}
    assert cands[0].node_id == "g_second"   # 'likely' outcome pre-phrased first


def test_gate_candidates_do_not_mutate_the_session():
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info")]), surf)
    sess = _session()
    _identify(dm, sess, surf)
    before = sess.model_dump()
    dm.gate_candidates(sess)
    assert sess.model_dump() == before
    assert surf.stages == []               # speculation never persists a stage


def test_gate_candidates_empty_when_no_gate_is_pending():
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info")]), surf)
    sess = _session()
    assert dm.gate_candidates(sess) == []   # nothing asked yet


def test_brand_without_a_graph_keeps_the_flat_checklist():
    class FlatSurfacer(FakeSurfacer):
        def products_for_hcp(self, session):
            return [{"name": "OLDDRUG", "followups": ["first flat topic", "second"],
                     "query_graph": {}, "stage": ""}]

    surf = FlatSurfacer()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info")]), surf)
    sess = _session()
    action = _identify(dm, sess, surf)
    assert sess.qg_id == "" and action.node_id == ""
    assert action.topic == "first flat topic"


def test_incall_reasoner_cannot_prune_a_tree_node():
    """§4a judges CONTINUITY topics covered; the tree is out of its reach entirely.

    Tree nodes are no longer queue items - the position is `qg_node` - so a background model
    cannot delete the pending question however it judges coverage. A gate is closed by the
    rep's ANSWER. (Pruning the branch is what collapsed round 2 of the stress run.)"""
    from callbot.models import ReasoningProposal

    class ContinuitySurfacer(FakeSurfacer):
        def continuity_followups(self, session, limit: int = 3):
            return ["Last time you said you'd send the dossier - any update?"]

    surf = ContinuitySurfacer()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info"),
                             TurnAnalysis(intent="provide_info")]), surf)
    sess = _session()
    _identify(dm, sess, surf)                  # this asks (and pops) the continuity promise
    sess.followup_queue = ["Last time you said you'd send the dossier - any update?"]
    assert sess.qg_node == "g_start"
    sess.proposal = ReasoningProposal(
        covered_topics=[*sess.followup_queue, "whether anything is blocking the start"])
    action = dm.process_turn(sess, "we covered a lot of ground today")
    assert sess.followup_queue == []           # the continuity promise was pruned
    assert sess.qg_node == "g_start"           # the tree node is untouched...
    assert action.node_id == "g_start"         # ...and is what we asked


def test_branch_self_heals_but_does_not_loop():
    """An emptied branch with a node still pending is re-loaded once; after _MAX_NODE_ASKS
    the bot stops re-asking rather than looping on a gate it cannot get an answer to."""
    from callbot.legacy.dialogue_manager import _MAX_NODE_ASKS

    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info")] * 6), surf)
    sess = _session()
    _identify(dm, sess, surf)                  # asks g_start once
    assert sess.qg_asks["g_start"] == 1
    for _ in range(4):
        sess.followup_queue = []               # simulate the branch being emptied each turn
        dm.process_turn(sess, "he was distracted, hard to say")
    assert sess.qg_asks["g_start"] <= _MAX_NODE_ASKS
    assert sess.followup_queue == []           # gives up cleanly instead of re-asking forever


def test_an_interruption_keeps_the_pending_question_and_the_answer_still_counts():
    """Defect A. This test used to assert the OPPOSITE - that declining an off-topic remark
    cleared the pending question. That locked the bug in: the rep's answer right after the
    interruption was then lost, and the question re-asked until skipped. A decline now carries
    the same question, so the answer when the rep comes back is scored against it."""
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),                      # IDENTIFY -> asks g_start
        TurnAnalysis(intent="off_domain", in_domain=False),       # rep wanders off
        TurnAnalysis(intent="provide_info", gate_answer="yes"),   # then answers the question
    ]), surf)
    sess = _session()
    _identify(dm, sess, surf)
    assert sess.qg_asked == "g_start"
    action = dm.process_turn(sess, "parking there was a nightmare")
    assert action.kind == "DECLINE"
    assert sess.qg_asked == "g_start", "the decline dropped the pending question"
    assert action.node_id == "g_start"                  # D: the decline returns to it
    dm.process_turn(sess, "yes, he has one patient in mind")
    assert sess.qg_path == ["g_start:yes"], "the answer after the interruption was lost"


def test_a_detour_that_asks_something_else_still_clears_the_pending_question():
    """Why the pending question is ever cleared: a later, unrelated line must not be scored
    against a question the bot moved away from. A decline returns to the question; a surfaced
    account barrier does not."""
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info"),
                             TurnAnalysis(intent="provide_info")]), surf)
    sess = _session()
    _identify(dm, sess, surf)
    sess.qg_node = ""                                   # tree closed -> surfacing allowed
    action = dm.process_turn(sess, "we walked through the new dosing leaflet")
    assert action.kind == "SURFACE"
    assert sess.qg_asked == ""


def test_an_unanswered_gate_is_re_asked_not_skipped():
    """The point of item 2: a gate whose answer we could not read must come back, not vanish.
    Previously the node was popped off a queue and the next turn asked the NEXT question."""
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info"),
                             TurnAnalysis(intent="provide_info", gate_answer="")]), surf)
    sess = _session()
    first = _identify(dm, sess, surf)
    assert first.node_id == "g_start"
    again = dm.process_turn(sess, "he was distracted, hard to say")
    assert again.node_id == "g_start", "the unanswered gate was skipped instead of re-asked"
    assert sess.qg_path == []                  # nothing recorded off a non-answer


def test_after_the_bound_we_move_on_without_inventing_an_answer():
    """Re-asking is bounded. On exhaustion we walk to the next node along the likely path and
    record NOTHING for the one we gave up on - a skipped question is recoverable, a fabricated
    answer in a clinical log is not."""
    from callbot.legacy.dialogue_manager import _MAX_NODE_ASKS

    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info", gate_answer="")] * 6), surf)
    sess = _session()
    _identify(dm, sess, surf)
    for _ in range(_MAX_NODE_ASKS + 1):
        action = dm.process_turn(sess, "hard to say really")
    assert sess.qg_asks["g_start"] == _MAX_NODE_ASKS   # asked its limit, no more
    assert "g_start" in sess.qg_skipped                # recorded as skipped, for audit
    assert sess.qg_path == []                          # and NO answer was invented
    assert action is None or action.node_id != "g_start"


def test_continuity_promises_are_asked_before_the_tree():
    class ContinuitySurfacer(FakeSurfacer):
        def continuity_followups(self, session, limit: int = 3):
            return ["Last time you said you'd send the dossier - any update?"]

    surf = ContinuitySurfacer()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info")] * 3), surf)
    sess = _session()
    first = _identify(dm, sess, surf)
    assert first.node_id == "" and first.topic.startswith("Last time")
    second = dm.process_turn(sess, "yeah I sent it over on Friday")
    assert second.node_id == "g_start"          # then the tree


def _turn(dm, sess, text):
    """Drive a turn the way the API does — it appends the rep line to the transcript BEFORE
    calling process_turn, and `_discussed_so_far` reads the transcript."""
    from callbot.models import Turn
    sess.transcript.append(Turn(speaker="rep", text=text))
    return dm.process_turn(sess, text)


def test_declined_off_domain_is_not_fed_back_as_captured_content():
    """Declining "book me a table for lunch" and then, a turn later, saying "Got it - lunch
    tomorrow is on the calendar" tells the rep we did the thing we refused to do. The declined
    utterance must not reach the phraser's "what's been captured" context - while real visit
    content from the same call still does. (Tested on the context builder directly: the old
    version went through a turn whose question has since, correctly, hit its ask limit.)"""
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),
        TurnAnalysis(intent="provide_info", gate_answer=""),
        TurnAnalysis(intent="off_domain", in_domain=False),
    ]), surf)
    sess = _session()
    _turn(dm, sess, "I saw Dr. Smith at County Urology")
    _turn(dm, sess, "he was positive about the data overall")
    declined = "Can you book me a table for lunch tomorrow?"
    assert _turn(dm, sess, declined).kind == "DECLINE"
    assert declined in sess.declined_utterances
    discussed = dm._discussed_so_far(sess)
    assert "lunch" not in discussed.lower(), discussed
    assert "positive about the data" in discussed, "real content was filtered too"


def _proposal(fact: str):
    from callbot.models import ReasoningProposal
    return ReasoningProposal(surface=True, surface_fact=fact)


PA_FACT = "INLEXZO prior authorization pending for the first commercial cases"


def test_incall_fact_rides_the_tree_question_instead_of_taking_a_turn():
    """§4a used to be all-or-nothing: spend a whole turn SURFACEing the barrier, or be
    ignored. With a tree question pending that delayed the gate, so the bot could never say
    "prior auth is still open on this one — is access sorted now?" — one turn, both jobs."""
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info"),
                             TurnAnalysis(intent="provide_info", gate_answer="")]), surf, matcher=ProbeMatcher())
    sess = _session()
    _identify(dm, sess, surf)                      # leaves g_start pending
    sess.proposal = _proposal(PA_FACT)
    action = dm.process_turn(sess, "prior auth is still sitting with the payer")
    assert action.kind == "ASK", "the reasoner consumed the turn instead of enriching it"
    assert action.node_id == "g_start"             # the gate is still the question
    assert action.context_fact == PA_FACT          # ...and the fact rides along


def test_the_fact_is_marked_raised_so_it_is_not_surfaced_again():
    from callbot.models import fact_id
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info")] * 3), surf, matcher=ProbeMatcher())
    sess = _session()
    _identify(dm, sess, surf)
    sess.proposal = _proposal(PA_FACT)
    first = dm.process_turn(sess, "prior auth is still sitting with the payer")
    assert first.context_fact == PA_FACT
    assert fact_id(PA_FACT) in sess.raised_context_ids
    sess.proposal = _proposal(PA_FACT)             # reasoner proposes it again
    second = dm.process_turn(sess, "still waiting on the payer")
    assert second.context_fact == "", "the same fact was woven in twice"


def test_with_no_tree_question_open_it_still_surfaces_as_its_own_turn():
    """Unchanged behaviour where there is nothing to ride along with."""
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info"),
                             TurnAnalysis(intent="provide_info")]), surf, matcher=ProbeMatcher())
    sess = _session()
    _identify(dm, sess, surf)
    sess.qg_node = ""                              # branch complete
    sess.proposal = _proposal(PA_FACT)
    action = dm.process_turn(sess, "prior auth is still sitting with the payer")
    assert action.kind == "SURFACE" and action.text == PA_FACT


def test_context_fact_reaches_the_phrasing_prompt():
    from callbot.legacy.tools.qa_cli import _bot_prompt
    system, user = _bot_prompt("ASK", "prior auth is still pending", "",
                               topic="whether access is sorted",
                               topics_open=["whether access is sorted"],
                               fixed_topic=True, context_fact=PA_FACT)
    assert PA_FACT in system
    assert "leading with" in system                # instructed to lead, not to allude
    assert "whether access is sorted" in user


def test_fallback_phraser_keeps_the_fact_when_the_model_stalls():
    from callbot.compliance import RulesPlusLLMCompliance
    from callbot.models import BotAction, HCP, HCPContext
    from callbot.legacy.phraser import PassthroughPhraser

    p = PassthroughPhraser(compliance=RulesPlusLLMCompliance())
    line = p.phrase(BotAction(kind="ASK", topic="whether access is sorted",
                              node_id="g_access_complete", context_fact=PA_FACT),
                    HCPContext(hcp=HCP(id="h", name="Dr Fulton")))
    assert "prior authorization pending" in line
    assert "whether access is sorted" in line


# ---------------------------------------------------------------------------
# Continuity rides the tree (measured: 31/32 live calls opened with a continuity turn that
# misaligned the walk; calls without passed 1/1, with passed 6/31).
# ---------------------------------------------------------------------------

class _ContinuitySurfacer(FakeSurfacer):
    PROMISE = "Last visit you planned to chase the prior auth with the payer"

    def continuity_followups(self, session, limit: int = 3):
        return ["Last time you noted you'd chase the prior auth — any update on that?"]

    def continuity_facts(self, session, limit: int = 2):
        return [self.PROMISE]


def test_tree_product_does_not_spend_turns_on_continuity():
    surf = _ContinuitySurfacer()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info")]), surf)
    sess = _session()
    first = _identify(dm, sess, surf)
    assert first.node_id == "g_start", "a continuity question displaced the tree's entry"
    assert sess.followup_queue == []           # nothing queued ahead of the tree


def test_continuity_is_woven_into_the_first_tree_question():
    surf = _ContinuitySurfacer()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info")]), surf)
    sess = _session()
    first = _identify(dm, sess, surf)
    assert first.context_fact == _ContinuitySurfacer.PROMISE
    assert sess.continuity_context == []       # consumed once, not repeated


def test_a_4a_fact_takes_the_turn_and_continuity_waits_for_the_next():
    surf = _ContinuitySurfacer()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info"),
                             TurnAnalysis(intent="provide_info", gate_answer="")]),
             surf, matcher=ProbeMatcher())
    sess = _session()
    sess.phase = Phase.IDENTIFY
    # load the tree but hold continuity back for this check
    _identify(dm, sess, surf)
    sess.continuity_context = [_ContinuitySurfacer.PROMISE]
    sess.proposal = _proposal(PA_FACT)
    action = dm.process_turn(sess, "prior auth is still with the payer")
    assert action.context_fact == PA_FACT                      # §4a wins this turn
    assert sess.continuity_context == [_ContinuitySurfacer.PROMISE]  # not consumed


def test_flat_checklist_brand_still_asks_continuity_as_its_own_topic():
    class FlatContinuity(_ContinuitySurfacer):
        def products_for_hcp(self, session):
            return [{"name": "OLDDRUG", "followups": ["a flat topic"],
                     "query_graph": {}, "stage": ""}]

    surf = FlatContinuity()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info")]), surf)
    sess = _session()
    first = _identify(dm, sess, surf)
    assert first.topic.startswith("Last time"), "no gates here, so no misalignment to avoid"


# ---------------------------------------------------------------------------
# Open (capture/topic) questions advance on a substantive answer. Found reading an nbq
# transcript: an answered capture was re-asked, then logged as SKIPPED.
# ---------------------------------------------------------------------------

def _to_capture(dm, sess):
    """Walk g_start -> yes, leaving the open capture c_why pending."""
    _identify(dm, sess, None)
    dm.process_turn(sess, "the payer is holding it up")      # gate_answer=yes
    assert sess.qg_asked == "c_why", sess.qg_asked


def test_an_answered_capture_advances_instead_of_being_re_asked():
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),
        TurnAnalysis(intent="provide_info", gate_answer="yes"),
        TurnAnalysis(intent="provide_info"),                 # answers the open capture
    ]), surf)
    sess = _session()
    _to_capture(dm, sess)
    action = dm.process_turn(sess, "they want prior therapy documentation")
    assert "c_why:answered" in sess.qg_path, "the capture answer was not recorded"
    assert "c_why" not in sess.qg_skipped, "an ANSWERED capture was logged as skipped"
    assert action.node_id != "c_why", "the answered capture was asked again"


def test_an_interruption_does_not_answer_a_capture():
    surf = FakeSurfacer()
    for interruption in (TurnAnalysis(intent="question"), TurnAnalysis(intent="confusion"),
                         TurnAnalysis(intent="off_domain", in_domain=False)):
        dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info"),
                                 TurnAnalysis(intent="provide_info", gate_answer="yes"),
                                 interruption]), surf)
        sess = _session()
        _to_capture(dm, sess)
        dm.process_turn(sess, "hang on")
        assert "c_why:answered" not in sess.qg_path, interruption.intent


def test_answering_the_last_open_question_completes_the_branch():
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info"),
                             TurnAnalysis(intent="provide_info", gate_answer="yes"),
                             TurnAnalysis(intent="provide_info")]), surf)
    sess = _session()
    _to_capture(dm, sess)                          # c_why -> next is the terminal "end"
    dm.process_turn(sess, "they want prior therapy documentation")
    assert sess.qg_node == "", "branch should be complete once its last question is answered"


def test_an_answer_the_tree_recorded_is_not_reengaged_as_a_new_concern():
    """Traced from an nbq transcript: "They want prior therapy documentation" answered the
    tree's capture question, closed the branch — and was then interrogated again as a brand-new
    concern (which also invented pharma specifics). An answer already logged is acknowledged."""
    surf = FakeSurfacer()                          # would surface a barrier if allowed to
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),
        TurnAnalysis(intent="provide_info", gate_answer="yes"),
        TurnAnalysis(intent="provide_info", objection=True),    # the capture answer
    ]), surf)
    sess = _session()
    _to_capture(dm, sess)
    action = dm.process_turn(sess, "they want prior therapy documentation")
    assert "c_why:answered" in sess.qg_path
    assert sess.qg_node == ""                                   # branch closed by that answer
    assert action.kind == "ACKNOWLEDGE", f"re-engaged as {action.kind}"


def test_a_new_concern_after_the_branch_is_already_closed_is_still_engaged():
    """Only the answer that CLOSED the branch is spared. A genuinely new concern later still
    gets the concern handling."""
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),
        TurnAnalysis(intent="provide_info", gate_answer="yes"),
        TurnAnalysis(intent="provide_info"),                    # closes the branch
        TurnAnalysis(intent="provide_info", objection=True),    # new concern, later
    ]), surf)
    sess = _session()
    _to_capture(dm, sess)
    dm.process_turn(sess, "they want prior therapy documentation")
    action = dm.process_turn(sess, "and his partner prefers cystectomy")
    assert action.kind == "ACK_CONCERN"



# ---------------------------------------------------------------------------
# A-F: defects a live nbq run found and the stress harness passed.
# ---------------------------------------------------------------------------

def test_B_an_unanswerable_yes_no_question_stops_the_walk_instead_of_guessing_a_branch():
    """Following the LIKELY answer of a skipped gate asked "what's stopping him from
    prescribing?" straight after "he wants to go ahead". A skipped gate ends the walk."""
    from callbot.legacy.dialogue_manager import _MAX_NODE_ASKS

    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info", gate_answer="")] * 8), surf)
    sess = _session()
    _identify(dm, sess, surf)
    asked = []
    for _ in range(_MAX_NODE_ASKS + 2):
        asked.append(dm.process_turn(sess, "hard to say really").node_id)
    assert "g_start" in sess.qg_skipped
    assert sess.qg_node == ""
    assert not ({"g_second", "c_why"} & set(asked)), f"guessed a branch: {asked}"


def test_C_a_correction_undoes_the_last_answer_and_re_asks_it():
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),
        TurnAnalysis(intent="provide_info", gate_answer="no"),
        TurnAnalysis(intent="correction", gate_answer=""),
        TurnAnalysis(intent="provide_info", gate_answer="yes"),
    ]), surf)
    sess = _session()
    _identify(dm, sess, surf)
    dm.process_turn(sess, "nothing blocking it")
    assert sess.qg_path == ["g_start:no"] and sess.qg_stage == "ready"
    action = dm.process_turn(sess, "wait, sorry, actually the payer is blocking it")
    assert sess.qg_path == [], "the corrected answer was not undone"
    assert sess.qg_stage == "unknown", "the stage was not restored"
    assert action.node_id == "g_start" and sess.qg_asked == "g_start"
    dm.process_turn(sess, "yes, the payer is blocking it")
    assert sess.qg_path == ["g_start:yes"] and sess.qg_stage == "blocked"


def test_C_a_correction_is_never_scored_against_the_pending_question():
    """'wait NO, he hasn't decided' carried a stray 'no' that was recorded against whatever
    question was pending at the time."""
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),
        TurnAnalysis(intent="correction", gate_answer="no"),
    ]), surf)
    sess = _session()
    _identify(dm, sess, surf)
    dm.process_turn(sess, "wait no, scratch that")
    assert "g_start:no" not in sess.qg_path


def test_F_a_side_effect_report_that_answers_the_question_is_recorded():
    """The adverse-event route used to bypass the tree: a side effect answering "anything
    notable?" was never recorded, and the question was asked again."""
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),
        TurnAnalysis(intent="provide_info", gate_answer="yes", adverse_event=True),
    ]), surf)
    sess = _session()
    _identify(dm, sess, surf)
    action = dm.process_turn(sess, "the patient reported pain since the insertion")
    assert action.kind == "AE_ACK"                       # safety still comes first
    assert sess.qg_path == ["g_start:yes"], "the answer inside the AE report was lost"
    assert action.node_id == "c_why", "the AE reply should carry the next tree question"


def test_E_declined_turns_are_not_extraction_or_recap_material():
    from callbot.models import Turn
    from callbot.legacy.session import transcript_text_for_extraction, transcript_without_declined

    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info"),
                             TurnAnalysis(intent="off_domain", in_domain=False,
                                          notes=["parking is a hassle"])]), surf)
    sess = _session()
    _turn(dm, sess, "I saw Dr. Smith at County Urology")
    sess.transcript.append(Turn(speaker="bot", text="Is anything blocking the start?"))
    _turn(dm, sess, "parking there is a nightmare")
    sess.transcript.append(Turn(speaker="bot", text="Can't help with parking - anything blocking?"))
    kept = [t.text for t in transcript_without_declined(sess)]
    assert "parking there is a nightmare" not in kept
    assert not any("parking" in t.lower() for t in kept), "the decline reply leaked through"
    assert "I saw Dr. Smith at County Urology" in kept
    assert "parking" not in transcript_text_for_extraction(sess).lower()
    assert "parking is a hassle" not in sess.captured_notes, "notes banked from a declined turn"
    assert "parking" not in dm._build_recap(sess).lower()


def test_D_decline_and_clarify_prompts_return_to_the_question_instead_of_a_menu():
    from callbot.legacy.tools.qa_cli import _bot_prompt
    for kind, kw in (("DECLINE", {}), ("ASK", {"clarify": True})):
        system, _user = _bot_prompt(kind, "book me lunch", "",
                                    topic="whether access is sorted", **kw)
        assert "whether access is sorted" in system, kind
        assert "list" in system.lower(), f"{kind}: no instruction against category menus"


def test_C_revises_earlier_triggers_the_undo_even_when_intent_looks_like_an_answer():
    """Folding self-corrections into `intent` plateaued: "hang on, no, the PA is still pending"
    kept coming back as provide_info, because "no, still pending" also answers the question on
    the table. The dedicated `revises_earlier` signal must be enough on its own."""
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),
        TurnAnalysis(intent="provide_info", gate_answer="no"),                      # g_start
        # measured: in every REAL self-correction the model leaves gate_answer empty
        TurnAnalysis(intent="provide_info", revises_earlier=True),
    ]), surf)
    sess = _session()
    _identify(dm, sess, surf)
    dm.process_turn(sess, "nothing blocking")
    assert sess.qg_path == ["g_start:no"]
    action = dm.process_turn(sess, "hang on, no, the payer is holding it up after all")
    assert sess.qg_path == [], "the revision was scored as an answer instead of undoing"
    assert action.node_id == "g_start"


def test_C_a_correction_that_states_the_new_answer_is_applied_without_re_asking():
    """Live: "wait no, he hasn't decided yet" was undone and then RE-ASKED, although it already
    said "no". The rep's vague follow-ups ran out the ask limit and nothing was recorded."""
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),
        TurnAnalysis(intent="provide_info", gate_answer="no"),
        TurnAnalysis(intent="correction", revises_earlier=True, revised_answer="yes"),
    ]), surf)
    sess = _session()
    _identify(dm, sess, surf)
    dm.process_turn(sess, "nothing blocking")
    assert sess.qg_path == ["g_start:no"] and sess.qg_stage == "ready"
    action = dm.process_turn(sess, "wait no, the payer is blocking it actually")
    assert sess.qg_path == ["g_start:yes"], "the revised answer was not applied"
    assert sess.qg_stage == "blocked"
    assert action.node_id == "c_why", "should move on, not re-ask the corrected question"


def test_C_the_classifier_is_told_the_previous_answer_it_may_be_revising():
    surf = FakeSurfacer()
    clf = FakeClassifier([TurnAnalysis(intent="provide_info"),
                          TurnAnalysis(intent="provide_info", gate_answer="no"),
                          TurnAnalysis(intent="provide_info")])
    dm = _dm(clf, surf)
    sess = _session()
    _identify(dm, sess, surf)
    dm.process_turn(sess, "nothing blocking")
    dm.process_turn(sess, "and he liked the data")
    ctx = clf.contexts[-1]
    assert "most recent recorded answer" in ctx and '"no"' in ctx
    assert "revised_answer" in ctx


def test_C_a_misflagged_revision_that_also_answers_the_question_is_treated_as_the_answer():
    """Live: "no, prior auth is still with the payer" answering "is access sorted?" came back
    with revises_earlier=true AND an answer. Acting on the revision would have undone the
    correct "script is in" and written "no". It must be taken as the answer it is."""
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),
        TurnAnalysis(intent="provide_info", gate_answer="no"),              # g_start = no
        TurnAnalysis(intent="provide_info", gate_answer="yes",              # answers g_second
                     revises_earlier=True, revised_answer="yes"),           # ...misflagged
    ]), surf)
    sess = _session()
    _identify(dm, sess, surf)
    dm.process_turn(sess, "nothing blocking")                               # -> g_second asked
    dm.process_turn(sess, "yes, the date is set")
    assert sess.qg_path == ["g_start:no", "g_second:yes"], sess.qg_path


@pytest.mark.parametrize("analysis, expected", [
    (TurnAnalysis(intent="correction"), True),
    # an explicit correction is trusted even with a stray pending answer: real corrections
    # carry one ~20% of the time, and refusing them left the retracted answer in the record
    # (legacy/tools/correction_eval: 6/95 wrong vs 0/95)
    (TurnAnalysis(intent="correction", gate_answer="no"), True),
    (TurnAnalysis(intent="provide_info", revises_earlier=True), True),
    (TurnAnalysis(intent="provide_info", revises_earlier=True, gate_answer="no"), False),
    (TurnAnalysis(intent="provide_info", gate_answer="no"), False),
])
def test_C_the_correction_rule(analysis, expected):
    from callbot.legacy.dialogue_manager import _is_correction
    assert _is_correction(analysis) is expected


def test_C_a_revision_to_the_answer_already_recorded_is_a_normal_answer():
    """Stress round 2: asked why treatment stopped, the reason came back as 'revising' the
    recorded answer to the SAME answer - the manager undid and re-applied it, and asked again."""
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),
        TurnAnalysis(intent="provide_info", gate_answer="yes"),
        TurnAnalysis(intent="correction", revises_earlier=True, revised_answer="yes"),
    ]), surf)
    sess = _session()
    _identify(dm, sess, surf)
    dm.process_turn(sess, "yes, the payer is blocking it")
    assert sess.qg_path == ["g_start:yes"] and sess.qg_asked == "c_why"
    dm.process_turn(sess, "it's the prior auth they're sitting on")
    assert sess.qg_path == ["g_start:yes", "c_why:answered"]


def test_C_a_correction_with_nothing_to_undo_keeps_the_question():
    """Stress round 3: "did I mention the prior auth already?" read as a correction with nothing
    recorded yet - the bare acknowledgement dropped the pending question."""
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),
        TurnAnalysis(intent="correction", revises_earlier=True),
    ]), surf)
    sess = _session()
    _identify(dm, sess, surf)
    action = dm.process_turn(sess, "did I mention the prior auth already or not?")
    assert action.node_id == "g_start" and sess.qg_asked == "g_start"


def test_C_with_no_question_pending_a_stray_gate_answer_does_not_block_a_correction():
    """Round 6 live: the branch had ended on "ready? no"; "yeah he's comfortable now, ready to
    go" came back as a revision to yes WITH gate_answer=yes. A gate answer only means something
    while a yes/no question is pending - it must not stop the correction."""
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),
        TurnAnalysis(intent="provide_info", gate_answer="no"),         # -> g_second asked
        TurnAnalysis(intent="provide_info", gate_answer="no"),         # g_second: no -> end
        TurnAnalysis(intent="provide_info", gate_answer="yes", revises_earlier=True,
                     revised_answer="yes"),
    ]), surf)
    sess = _session()
    _identify(dm, sess, surf)
    dm.process_turn(sess, "nothing blocking")
    dm.process_turn(sess, "no date yet")
    assert sess.qg_path == ["g_start:no", "g_second:no"] and not sess.qg_asked
    dm.process_turn(sess, "actually yes, the date is set now")
    assert sess.qg_path == ["g_start:no", "g_second:yes"]


# ---- speculation: an assumed intent pre-phrases the SAME action the real route takes ----

def _real_vs_guess(prepare, utt, intent):
    """Run one turn for real (classifier says `intent`) and once speculatively assuming it,
    from the same state; return both actions."""
    surf = FakeSurfacer()
    real_dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info"),
                                  TurnAnalysis(intent=intent)]), surf)
    sess = _session()
    prepare(real_dm, sess, surf)
    guess_sess = sess.model_copy(deep=True)
    real = real_dm.process_turn(sess, utt)
    guess = real_dm.process_turn(guess_sess, utt, speculative=True, assume_intent=intent)
    return real, guess


@pytest.mark.parametrize("intent, utt", [("decline_more", "that's the lot"),
                                         ("confusion", "you've lost me")])
def test_speculating_a_control_intent_matches_the_real_route(intent, utt):
    from callbot.apps.api import _actions_match
    real, guess = _real_vs_guess(_identify, utt, intent)
    assert real.kind == guess.kind and _actions_match(real, guess), (real, guess)


def test_the_opener_guess_reaches_the_first_tree_question():
    """0/36 opener turns reused a pre-phrased reply: the speculative pass could not read the
    store, so it never loaded the tree and never matched the real first question."""
    from callbot.apps.api import _actions_match
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([TurnAnalysis(intent="provide_info")]), surf)
    real_sess, guess_sess = _session(), _session()
    real = dm.process_turn(real_sess, "I saw Dr. Smith at County Urology")
    guess = dm.process_turn(guess_sess, "I saw Dr. Smith at County Urology", speculative=True,
                            assume_intent="provide_info")
    assert guess.node_id == "g_start" and _actions_match(real, guess)
    assert surf.stages == []                     # the speculative pass persisted nothing


def test_C_an_applied_revision_is_said_back():
    """A revision is recorded without the rep answering the question just asked - like a
    volunteered answer, it is said back so a misread correction is heard and fixed."""
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),
        TurnAnalysis(intent="provide_info", gate_answer="no"),
        TurnAnalysis(intent="correction", revises_earlier=True, revised_answer="yes"),
    ]), surf)
    sess = _session()
    _identify(dm, sess, surf)
    dm.process_turn(sess, "nothing blocking")
    action = dm.process_turn(sess, "sorry, scratch that, the payer is blocking it")
    assert sess.qg_path == ["g_start:yes"]
    assert action.node_id == "c_why" and action.confirmed
