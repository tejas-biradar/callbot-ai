"""Unit tests for PriorityUncoveredSlotPolicy and DialogueManager (§8.4).

Tests (from spec §13):
1. PriorityUncoveredSlotPolicy picks highest-priority uncovered open-slot item.
2. WRAP_UP when all required slots are filled.
3. Off-agenda utterance yields low top_match_score and matched_agenda_id=None
   but slots can still be filled (divergence doesn't break completion).

All collaborators are tiny inline fakes — no network calls.
"""

from __future__ import annotations

from typing import Any, Optional

import pytest

from callbot.compliance import RulesPlusLLMCompliance
from callbot.legacy.dialogue_manager import DialogueManager, PriorityUncoveredSlotPolicy
from callbot.interfaces import Matcher, TelemetrySink
from callbot.models import (
    AgendaItem,
    BotAction,
    CallSession,
    MatchResult,
    SlotSchema,
    SlotState,
    TurnTelemetry,
)
from callbot.legacy.phraser import PassthroughPhraser

# ---------------------------------------------------------------------------
# Inline fakes
# ---------------------------------------------------------------------------


class FakeMatcher(Matcher):
    """Returns a predetermined MatchResult."""

    def __init__(self, result: MatchResult) -> None:
        self._result = result

    def match(
        self, utterance: str, slot_schema: SlotSchema, agenda: list[AgendaItem]
    ) -> MatchResult:
        return self._result


class ListTelemetry(TelemetrySink):
    """Accumulates all TurnTelemetry records into a list for inspection."""

    def __init__(self) -> None:
        self.records: list[TurnTelemetry] = []

    def record_turn(self, telemetry: TurnTelemetry) -> None:
        self.records.append(telemetry)

    def report(self) -> dict[str, Any]:
        return {"turns": len(self.records)}


class FakeSettings:
    match_threshold: float = 0.35
    divergence_handling: str = "defer"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_agenda_item(
    item_id: str,
    target_slot: str,
    priority: float,
    question: str = "What happened?",
) -> AgendaItem:
    return AgendaItem(
        id=item_id,
        hcp_id="hcp-001",
        target_slot=target_slot,
        phrased_question=question,
        priority=priority,
    )


def _fresh_session(agenda: list[AgendaItem]) -> CallSession:
    return CallSession(
        id="sess-001",
        hcp_id="hcp-001",
        rep_id="rep-001",
        slot_state=SlotState.fresh(),
        agenda=agenda,
        covered_agenda_ids=set(),
    )


# ---------------------------------------------------------------------------
# PriorityUncoveredSlotPolicy tests
# ---------------------------------------------------------------------------


class TestPriorityUncoveredSlotPolicy:
    """Tests for the selection policy alone (no DM involved)."""

    def _policy(self) -> PriorityUncoveredSlotPolicy:
        return PriorityUncoveredSlotPolicy()

    def test_picks_highest_priority_uncovered_open_slot(self) -> None:
        """Policy must choose the item with the highest priority whose slot is open."""
        agenda = [
            _make_agenda_item("a1", "products_discussed", priority=0.9),
            _make_agenda_item("a2", "samples", priority=0.5),
            _make_agenda_item("a3", "key_points", priority=0.7),
        ]
        session = _fresh_session(agenda)
        policy = self._policy()

        action = policy.select(session)

        assert action.kind == "ASK"
        assert action.agenda_item is not None
        assert action.agenda_item.id == "a1"  # highest priority

    def test_skips_covered_items(self) -> None:
        """Covered items must not be selected again."""
        agenda = [
            _make_agenda_item("a1", "products_discussed", priority=0.9),
            _make_agenda_item("a2", "samples", priority=0.5),
        ]
        session = _fresh_session(agenda)
        session.covered_agenda_ids.add("a1")  # mark a1 covered
        policy = self._policy()

        action = policy.select(session)

        assert action.kind == "ASK"
        assert action.agenda_item is not None
        assert action.agenda_item.id == "a2"

    def test_skips_items_whose_slot_is_filled(self) -> None:
        """Items whose target slot is already filled should be skipped in pass 1."""
        agenda = [
            _make_agenda_item("a1", "products_discussed", priority=0.9),
            _make_agenda_item("a2", "samples", priority=0.5),
        ]
        session = _fresh_session(agenda)
        session.slot_state.mark("products_discussed", ["ProductX"])  # fill the slot
        policy = self._policy()

        action = policy.select(session)

        assert action.kind == "ASK"
        assert action.agenda_item is not None
        assert action.agenda_item.id == "a2"

    def test_wrap_up_when_all_required_slots_filled(self) -> None:
        """WRAP_UP must be returned when every required slot is filled."""
        agenda = [
            _make_agenda_item("a1", "products_discussed", priority=0.9),
        ]
        session = _fresh_session(agenda)
        # Fill all required slots
        for slot in session.slot_state.required:
            session.slot_state.mark(slot, True)

        policy = self._policy()
        action = policy.select(session)

        assert action.kind == "WRAP_UP"

    def test_wrap_up_when_no_agenda_items(self) -> None:
        """Empty agenda should yield WRAP_UP immediately."""
        session = _fresh_session([])
        policy = self._policy()
        action = policy.select(session)

        # Either WRAP_UP or no ASK items available — both are fine
        # With empty agenda all items are covered → WRAP_UP
        assert action.kind == "WRAP_UP"


# ---------------------------------------------------------------------------
# DialogueManager tests
# ---------------------------------------------------------------------------


class _FakeClassifier:
    def __init__(self, analysis):
        self._a = analysis

    def classify(self, utterance, recent=""):
        return self._a


def _dm_clf(analysis, match_result=None):
    from callbot.legacy.dialogue_manager import DialogueManager, PriorityUncoveredSlotPolicy
    mr = match_result or MatchResult(top_score=0.1, matched_slot=None, matched_agenda_id=None)
    return DialogueManager(FakeMatcher(mr), PriorityUncoveredSlotPolicy(),
                           RulesPlusLLMCompliance(), ListTelemetry(), FakeSettings(),
                           classifier=_FakeClassifier(analysis))


def _midcall_session():
    from callbot.models import Turn
    agenda = [_make_agenda_item("a1", "products_discussed", priority=0.9)]
    s = _fresh_session(agenda)
    s.transcript.append(Turn(speaker="bot", text="opening?"))  # mid-call
    s.phase = "capture"  # past the greet/identify opener — in the main debrief
    return s


def test_classifier_off_domain_declines():
    from callbot.models import TurnAnalysis
    dm = _dm_clf(TurnAnalysis(in_domain=False))
    action = dm.process_turn(_midcall_session(), "My car broke down on the way over.")
    assert action.kind == "DECLINE"


def test_classifier_precise_ae_flags():
    from callbot.models import TurnAnalysis
    dm = _dm_clf(TurnAnalysis(in_domain=True, adverse_event=True))
    action = dm.process_turn(_midcall_session(), "A patient had bad headaches after the dose.")
    assert action.kind == "AE_ACK"


def test_classifier_rejects_false_ae_treats_as_concern():
    from callbot.models import TurnAnalysis
    # HCP concern about side-effect profile: classifier says NOT a patient AE, but an objection
    dm = _dm_clf(TurnAnalysis(in_domain=True, adverse_event=False, objection=True))
    action = dm.process_turn(_midcall_session(), "She raised a concern about the side-effect profile.")
    assert action.kind == "ACK_CONCERN"  # engaged as concern, NOT AE


class TestDialogueManager:
    """Integration tests for the full dialogue manager."""

    def _dm(
        self,
        match_result: MatchResult,
        compliance: Optional[RulesPlusLLMCompliance] = None,
    ) -> tuple[DialogueManager, ListTelemetry]:
        telemetry = ListTelemetry()
        if compliance is None:
            compliance = RulesPlusLLMCompliance()
        dm = DialogueManager(
            matcher=FakeMatcher(match_result),
            policy=PriorityUncoveredSlotPolicy(),
            compliance=compliance,
            telemetry=telemetry,
            settings=FakeSettings(),
        )
        return dm, telemetry

    def test_asks_related_uncovered_item_mid_capture(self) -> None:
        """In CAPTURE, an on-topic utterance -> ASK the related uncovered agenda item."""
        agenda = [
            _make_agenda_item("a1", "products_discussed", priority=0.9),
            _make_agenda_item("a2", "key_points", priority=0.3),
        ]
        session = _fresh_session(agenda)
        session.phase = "capture"

        # Matcher that maps to a1 ONLY for the per-item probe (so a1 isn't pre-covered by
        # the main match, but _related_uncovered finds it on-topic).
        class _ProbeMatcher(Matcher):
            def match(self, utterance, slot_schema, agenda):
                if len(agenda) == 1 and agenda[0].id == "a1":
                    return MatchResult(top_score=0.8, matched_agenda_id="a1")
                return MatchResult(top_score=0.1, matched_agenda_id=None)

        dm = DialogueManager(_ProbeMatcher(), PriorityUncoveredSlotPolicy(),
                             RulesPlusLLMCompliance(), ListTelemetry(), FakeSettings())

        action = dm.process_turn(session, "Let's go over the account.")

        assert action.kind == "ASK"
        assert action.agenda_item is not None and action.agenda_item.id == "a1"

    def test_wrap_up_when_rep_declines_more(self) -> None:
        """Wrap is now intent-driven: in CAPTURE, a decline_more intent -> WRAP_UP offer
        (no longer gated on required-slot bookkeeping — that was the runaway-loop bug)."""
        from callbot.models import TurnAnalysis
        agenda = [_make_agenda_item("a1", "products_discussed", priority=0.9)]
        session = _fresh_session(agenda)
        session.phase = "capture"

        dm = _dm_clf(TurnAnalysis(intent="decline_more"))
        action = dm.process_turn(session, "No, that's it.")

        assert action.kind == "WRAP_UP"
        assert action.final is False  # first offer ("does that cover it?"), not terminal yet
        assert session.phase == "wrap"

    def test_off_agenda_utterance_low_score_no_matched_id(self) -> None:
        """An off-agenda utterance: low top_match_score, matched_agenda_id=None.

        Slots can still be filled via keyword tagging (divergence doesn't block).
        """
        agenda = [
            _make_agenda_item("a1", "products_discussed", priority=0.9),
            _make_agenda_item("a2", "samples", priority=0.5),
        ]
        session = _fresh_session(agenda)

        # Simulate the matcher returning a low score (off-agenda)
        low_score_result = MatchResult(
            top_score=0.10,          # well below default threshold of 0.35
            matched_slot=None,
            matched_agenda_id=None,  # no match
        )
        dm, telemetry = self._dm(low_score_result)

        utterance = "We left some samples for the doctor."
        action = dm.process_turn(session, utterance)

        # Telemetry must record the low score and no matched agenda id
        assert len(telemetry.records) == 1
        t = telemetry.records[0]
        assert t.top_match_score == pytest.approx(0.10)
        assert t.matched_agenda_id is None
        assert t.question_unanswered is True  # divergence flag

        # Despite the low match score, keyword tagging can still fill slots
        # "samples" keyword should fill the samples slot
        assert session.slot_state.filled.get("samples", False) is True

        # The conversation can still continue (opening leads with a question;
        # mid-call it would acknowledge — both are valid, slots still fill).
        assert action.kind in ("ASK", "WRAP_UP", "ACKNOWLEDGE")

    def test_telemetry_emitted_each_turn(self) -> None:
        """A TurnTelemetry record is emitted for every call to process_turn."""
        agenda = [
            _make_agenda_item("a1", "products_discussed", priority=0.9),
        ]
        session = _fresh_session(agenda)

        match_result = MatchResult(top_score=0.6, matched_slot=None, matched_agenda_id=None)
        dm, telemetry = self._dm(match_result)

        dm.process_turn(session, "First utterance.")
        dm.process_turn(session, "Second utterance.")

        assert len(telemetry.records) == 2

    def test_ae_flag_set_on_adverse_utterance(self) -> None:
        """If the utterance mentions an AE keyword, adverse_event_flag slot is set."""
        agenda = [
            _make_agenda_item("a1", "products_discussed", priority=0.9),
        ]
        session = _fresh_session(agenda)

        match_result = MatchResult(top_score=0.5, matched_slot=None, matched_agenda_id=None)
        dm, _ = self._dm(match_result)

        dm.process_turn(session, "The patient reported a rash after taking the medication.")

        assert session.slot_state.filled.get("adverse_event_flag", False) is True

    def test_covered_agenda_item_marked_when_slot_filled(self) -> None:
        """When keyword tagging fills a slot, agenda items targeting that slot are marked covered."""
        agenda = [
            _make_agenda_item("a1", "samples", priority=0.9),
            _make_agenda_item("a2", "key_points", priority=0.5),
        ]
        session = _fresh_session(agenda)

        match_result = MatchResult(top_score=0.5, matched_slot=None, matched_agenda_id=None)
        dm, _ = self._dm(match_result)

        dm.process_turn(session, "We left three samples at the clinic.")

        # a1 targets 'samples' which was filled by keyword tagger
        assert "a1" in session.covered_agenda_ids

    def test_ae_ack_on_adverse_event(self) -> None:
        """An adverse-event utterance routes to AE_ACK (compliance-critical)."""
        agenda = [_make_agenda_item("a1", "products_discussed", priority=0.9)]
        session = _fresh_session(agenda)
        match_result = MatchResult(top_score=0.5, matched_slot=None, matched_agenda_id=None)
        dm, _ = self._dm(match_result)
        action = dm.process_turn(session, "The patient developed a rash on the therapy.")
        assert action.kind == "AE_ACK"

    def test_uncertain_input_is_acknowledged_not_pivoted(self) -> None:
        """Not confident (no match, no loggable slot), mid-call -> ACKNOWLEDGE.

        We never hard-classify "off-topic"; we just listen/capture neutrally.
        (Mid-call, i.e. after the opening question has been asked.)
        """
        agenda = [_make_agenda_item("a1", "products_discussed", priority=0.9)]
        session = _fresh_session(agenda)
        # simulate a call already underway (in the CAPTURE phase)
        from callbot.models import Turn
        session.transcript.append(Turn(speaker="bot", text="Earlier question?"))
        session.phase = "capture"
        session.covered_agenda_ids.add("a1")
        match_result = MatchResult(top_score=0.03, matched_slot=None, matched_agenda_id=None)
        dm, _ = self._dm(match_result)
        action = dm.process_turn(session, "My car broke down on the highway today.")
        assert action.kind == "ACKNOWLEDGE"
        assert action.agenda_item is None  # did not pivot to an unrelated question

    def test_objection_gets_engaged_acknowledgement(self) -> None:
        """A stated concern/objection -> ACK_CONCERN (engaged), not a flat ACKNOWLEDGE."""
        from callbot.models import Turn

        agenda = [_make_agenda_item("a1", "products_discussed", priority=0.9)]
        session = _fresh_session(agenda)
        session.transcript.append(Turn(speaker="bot", text="opening?"))  # mid-call
        session.phase = "capture"
        session.covered_agenda_ids.add("a1")
        match_result = MatchResult(top_score=0.1, matched_slot=None, matched_agenda_id=None)
        dm, _ = self._dm(match_result)
        action = dm.process_turn(session, "She is still hesitant about switching.")
        assert action.kind == "ACK_CONCERN"

    def test_open_call_greets_then_identifies(self) -> None:
        """The bot INITIATES the call: open_call greets (ASK, no agenda) and moves the
        phase GREETING -> IDENTIFY. The product/identity question comes next, not the
        barrier-grounded agenda (no agenda bleed)."""
        agenda = [_make_agenda_item("a1", "products_discussed", priority=0.9)]
        session = _fresh_session(agenda)
        match_result = MatchResult(top_score=0.05, matched_slot=None, matched_agenda_id=None)
        dm, _ = self._dm(match_result)
        action = dm.open_call(session)
        assert action.kind == "ASK" and action.agenda_item is None
        assert session.phase == "identify"

    def test_matched_agenda_id_marks_covered(self) -> None:
        """When matcher returns a matched_agenda_id, that item is marked covered."""
        agenda = [
            _make_agenda_item("a1", "products_discussed", priority=0.9),
            _make_agenda_item("a2", "samples", priority=0.5),
        ]
        session = _fresh_session(agenda)

        # Matcher says this utterance matched agenda item a1
        match_result = MatchResult(
            top_score=0.85,
            matched_slot="products_discussed",
            matched_agenda_id="a1",
        )
        dm, _ = self._dm(match_result)

        dm.process_turn(session, "We talked about the new formulation.")

        assert "a1" in session.covered_agenda_ids
        # And the slot got marked
        assert session.slot_state.filled.get("products_discussed", False) is True
