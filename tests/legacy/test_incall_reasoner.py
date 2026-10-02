"""Tests for §4a in-call reasoning: propose/dispose consumption + validation."""

from __future__ import annotations

from typing import Any

from callbot.compliance import RulesPlusLLMCompliance
from callbot.legacy.dialogue_manager import DialogueManager, PriorityUncoveredSlotPolicy
from callbot.legacy.incall_reasoner import LLMInCallReasoner, NoopInCallReasoner
from callbot.interfaces import Matcher, TelemetrySink
from callbot.legacy.matcher import LexicalMatcher
from callbot.models import (
    AgendaItem,
    CallSession,
    HCP,
    HCPContext,
    MatchResult,
    ReasoningProposal,
    SlotSchema,
    SlotState,
    TurnTelemetry,
    fact_id,
)


class _Matcher(Matcher):
    def match(self, utterance, slot_schema, agenda) -> MatchResult:
        return MatchResult(top_score=0.1, matched_slot=None, matched_agenda_id=None)


class _Tel(TelemetrySink):
    def record_turn(self, t: TurnTelemetry) -> None: ...
    def report(self) -> dict[str, Any]: return {}


class _Settings:
    match_threshold = 0.35
    divergence_handling = "defer"


def _dm() -> DialogueManager:
    # real lexical matcher so the §4a surface relevance-gate works
    return DialogueManager(LexicalMatcher(0.35), PriorityUncoveredSlotPolicy(),
                           RulesPlusLLMCompliance(), _Tel(), _Settings())


def _agenda():
    return [
        AgendaItem(id="a1", hcp_id="h", target_slot="products_discussed",
                   phrased_question="Q1", priority=0.9),
        AgendaItem(id="a2", hcp_id="h", target_slot="samples",
                   phrased_question="Q2", priority=0.5,
                   source_facts=["Darzalex P&T review"]),
    ]


def _sess():
    # phase=capture: past the greet/identify opener, in the main debrief where §4a
    # proposals are consumed.
    return CallSession(id="s", hcp_id="h", rep_id="r", phase="capture",
                       slot_state=SlotState.fresh(), agenda=_agenda())


def test_proposal_surface_is_consumed_and_marked_raised():
    dm = _dm()
    sess = _sess()
    sess.proposal = ReasoningProposal(surface=True, surface_fact="Darzalex P&T review")
    # utterance must be RELEVANT to the fact (relevance gate)
    action = dm.process_turn(sess, "We discussed the Darzalex P&T review today.")
    assert action.kind == "SURFACE" and action.text == "Darzalex P&T review"
    assert fact_id("Darzalex P&T review") in sess.raised_context_ids
    assert "a2" in sess.covered_agenda_ids  # agenda item grounded in that fact covered
    assert sess.proposal is None  # one-shot


def test_proposal_next_item_is_ignored_deterministic_owns_ordering():
    # §4a does NOT re-order the agenda (avoids tangential pivots). A next_item_id hint is
    # ignored — it never pulls the hinted (low-priority) item into the reply.
    dm = _dm()
    sess = _sess()
    sess.proposal = ReasoningProposal(next_item_id="a2")  # low-priority hint
    action = dm.process_turn(sess, "ok")
    assert not (action.kind == "ASK" and action.agenda_item is not None
                and action.agenda_item.id == "a2")  # the hint was ignored


def test_invalid_proposal_falls_back_to_deterministic():
    dm = _dm()
    sess = _sess()
    # next_item_id points to an already-covered item -> hint invalid -> ignored.
    sess.covered_agenda_ids.add("a2")
    sess.proposal = ReasoningProposal(next_item_id="a2")
    action = dm.process_turn(sess, "ok")
    assert not (action.kind == "ASK" and action.agenda_item is not None
                and action.agenda_item.id == "a2")


def test_already_raised_surface_is_not_repeated():
    dm = _dm()
    sess = _sess()
    sess.raised_context_ids.add(fact_id("Darzalex P&T review"))
    sess.proposal = ReasoningProposal(surface=True, surface_fact="Darzalex P&T review")
    action = dm.process_turn(sess, "We discussed the Darzalex P&T review today.")
    assert action.kind != "SURFACE"  # already raised -> no repeat


def test_noop_reasoner_proposes_nothing():
    p = NoopInCallReasoner().propose(_sess(), HCPContext(hcp=HCP(id="h", name="x")))
    assert p.surface is False and p.next_item_id is None and p.wrap is False


def test_llm_reasoner_returns_validated_proposal():
    class _LLM:
        model_id = "mock"
        def complete(self, system, messages, response_model=None):
            return ReasoningProposal(surface=True, surface_fact="X", rationale="because")
    p = LLMInCallReasoner(_LLM()).propose(_sess(), HCPContext(hcp=HCP(id="h", name="x")))
    assert p.surface is True and p.surface_fact == "X"
