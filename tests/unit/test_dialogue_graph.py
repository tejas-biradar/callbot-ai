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
from callbot.dialogue_manager import DialogueManager, PriorityUncoveredSlotPolicy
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
    from callbot.dialogue_manager import _MAX_NODE_ASKS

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


def test_pending_gate_is_cleared_when_the_bot_changes_the_subject():
    """`qg_asked` must track the bot's LAST line. If the turn produced a decline/ack/recap
    instead of the gate question, the rep's next line is not an answer to that gate - scoring
    it as one sent the tree down the wrong branch."""
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),                      # IDENTIFY -> asks g_start
        TurnAnalysis(intent="off_domain", in_domain=False),       # rep wanders off
        TurnAnalysis(intent="provide_info", gate_answer="yes"),   # then says something else
    ]), surf)
    sess = _session()
    _identify(dm, sess, surf)
    assert sess.qg_asked == "g_start"
    action = dm.process_turn(sess, "parking there was a nightmare")
    assert action.kind == "DECLINE"
    assert sess.qg_asked == ""            # the bot's last line is no longer the gate
    dm.process_turn(sess, "anyway it was a good visit")
    assert sess.qg_path == []             # that line was NOT scored as a gate answer
    assert sess.qg_stage == "unknown"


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
    from callbot.dialogue_manager import _MAX_NODE_ASKS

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
    """Declining "book me a table for lunch" and then, a turn later, saying "Got it — lunch
    tomorrow is on the calendar" tells the rep we did the thing we just refused to do. The
    declined utterance must not reach the phraser's "what's been captured" context."""
    surf = FakeSurfacer()
    dm = _dm(FakeClassifier([
        TurnAnalysis(intent="provide_info"),
        TurnAnalysis(intent="provide_info", gate_answer=""),
        TurnAnalysis(intent="off_domain", in_domain=False),
        TurnAnalysis(intent="provide_info", gate_answer=""),
    ]), surf)
    sess = _session()
    _turn(dm, sess, "I saw Dr. Smith at County Urology")
    # real visit content first, so we can prove the filter is selective, not blanket
    _turn(dm, sess, "he was positive about the data overall")
    declined = "Can you book me a table for lunch tomorrow?"
    assert _turn(dm, sess, declined).kind == "DECLINE"
    assert declined in sess.declined_utterances
    action = _turn(dm, sess, "Yeah.")
    discussed = action.discussed or ""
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
    from callbot.apps.qa_cli import _bot_prompt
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
    from callbot.phraser import PassthroughPhraser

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
