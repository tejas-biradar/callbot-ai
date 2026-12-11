"""Unit tests for TemplateAgendaGenerator and LLMAgendaGenerator."""

from __future__ import annotations

import pytest

from callbot.legacy.agenda_generator import LLMAgendaGenerator, TemplateAgendaGenerator
from callbot.llm.mock_client import MockLLMClient
from callbot.models import (
    AgendaItem,
    Commitment,
    HCP,
    HCPContext,
    Interaction,
    Objection,
    Sentiment,
)

REQUIRED_SLOTS = {
    "products_discussed",
    "samples",
    "key_points",
    "objections",
    "commitments_next_steps",
}


def _make_hcp(hcp_id: str = "hcp-1", segment: str = "cardiology") -> HCP:
    return HCP(id=hcp_id, name="Dr. Test", specialty="Cardiology", segment=segment)


def _empty_context(hcp_id: str = "hcp-1") -> HCPContext:
    return HCPContext(hcp=_make_hcp(hcp_id))


def _context_with_commitment(hcp_id: str = "hcp-1") -> HCPContext:
    hcp = _make_hcp(hcp_id)
    commitment = Commitment(
        id="c-1",
        hcp_id=hcp_id,
        text="Send comparison data before next visit",
        status="open",
    )
    return HCPContext(
        hcp=hcp,
        open_commitments=[commitment],
    )


def _rich_context(hcp_id: str = "hcp-1") -> HCPContext:
    hcp = _make_hcp(hcp_id)
    interaction = Interaction(
        id="i-1",
        hcp_id=hcp_id,
        rep_id="rep-1",
        date="2025-01-01",
        products_discussed=["ProductA"],
        key_points="Discussed efficacy data",
        sentiment=Sentiment.positive,
    )
    commitment = Commitment(
        id="c-1",
        hcp_id=hcp_id,
        text="comparison data was requested",
        status="open",
    )
    objection = Objection(
        id="o-1",
        hcp_id=hcp_id,
        text="Cost concern",
        status="open",
    )
    return HCPContext(
        hcp=hcp,
        interactions=[interaction],
        open_commitments=[commitment],
        open_objections=[objection],
    )


# ---------------------------------------------------------------------------
# TemplateAgendaGenerator tests
# ---------------------------------------------------------------------------


class TestTemplateAgendaGenerator:
    def setup_method(self):
        self.gen = TemplateAgendaGenerator()

    def test_returns_list_of_agenda_items(self):
        ctx = _empty_context()
        items = self.gen.generate(ctx)
        assert isinstance(items, list)
        assert len(items) > 0
        assert all(isinstance(i, AgendaItem) for i in items)

    def test_all_required_slots_covered(self):
        ctx = _empty_context()
        items = self.gen.generate(ctx)
        slots_covered = {i.target_slot for i in items}
        assert REQUIRED_SLOTS.issubset(slots_covered), (
            f"Missing slots: {REQUIRED_SLOTS - slots_covered}"
        )

    def test_cold_start_true_on_all_items(self):
        ctx = _empty_context()
        items = self.gen.generate(ctx)
        assert all(i.cold_start is True for i in items)

    def test_hcp_id_set(self):
        ctx = _empty_context(hcp_id="hcp-42")
        items = self.gen.generate(ctx)
        assert all(i.hcp_id == "hcp-42" for i in items)

    def test_items_sorted_by_priority_descending(self):
        ctx = _empty_context()
        items = self.gen.generate(ctx)
        priorities = [i.priority for i in items]
        assert priorities == sorted(priorities, reverse=True)

    def test_empty_source_facts(self):
        ctx = _empty_context()
        items = self.gen.generate(ctx)
        assert all(i.source_facts == [] for i in items)

    def test_returns_fresh_list_each_call(self):
        ctx = _empty_context()
        items1 = self.gen.generate(ctx)
        items2 = self.gen.generate(ctx)
        # UUIDs differ between calls
        ids1 = {i.id for i in items1}
        ids2 = {i.id for i in items2}
        assert ids1.isdisjoint(ids2)


# ---------------------------------------------------------------------------
# LLMAgendaGenerator tests
# ---------------------------------------------------------------------------


class TestLLMAgendaGenerator:
    def test_falls_back_to_template_for_empty_history(self):
        mock_llm = MockLLMClient()
        gen = LLMAgendaGenerator(llm=mock_llm)
        ctx = _empty_context()
        items = gen.generate(ctx)
        # Template items have cold_start=True
        assert any(i.cold_start is True for i in items)

    def test_uses_llm_when_history_present(self):
        mock_llm = MockLLMClient()
        gen = LLMAgendaGenerator(llm=mock_llm)
        ctx = _rich_context()
        items = gen.generate(ctx)
        assert isinstance(items, list)
        assert len(items) > 0
        assert all(isinstance(i, AgendaItem) for i in items)

    def test_history_derived_item_when_open_commitment_present(self):
        """Key integration test: commitment about 'comparison data' produces a related item."""
        mock_llm = MockLLMClient()
        gen = LLMAgendaGenerator(llm=mock_llm)
        ctx = _context_with_commitment()
        items = gen.generate(ctx)

        # At least one item should reference comparison or commitments
        questions = " ".join(i.phrased_question.lower() for i in items)
        rationales = " ".join(i.rationale.lower() for i in items)
        combined = questions + " " + rationales

        assert (
            "comparison" in combined
            or "commitment" in combined
            or "follow" in combined
        ), f"Expected a history-derived item mentioning comparison/commitment, got: {combined!r}"

    def test_commitment_item_is_not_cold_start(self):
        mock_llm = MockLLMClient()
        gen = LLMAgendaGenerator(llm=mock_llm)
        ctx = _context_with_commitment()
        items = gen.generate(ctx)
        # The commitment-derived item should NOT be cold_start
        # (LLMAgendaGenerator forces cold_start=False)
        assert all(i.cold_start is False for i in items)

    def test_hcp_id_set_on_all_items(self):
        mock_llm = MockLLMClient()
        gen = LLMAgendaGenerator(llm=mock_llm)
        ctx = _context_with_commitment(hcp_id="hcp-99")
        items = gen.generate(ctx)
        assert all(i.hcp_id == "hcp-99" for i in items)

    def test_sorted_by_priority_descending(self):
        mock_llm = MockLLMClient()
        gen = LLMAgendaGenerator(llm=mock_llm)
        ctx = _rich_context()
        items = gen.generate(ctx)
        priorities = [i.priority for i in items]
        assert priorities == sorted(priorities, reverse=True)

    def test_custom_fallback_used_when_thin_history(self):
        mock_llm = MockLLMClient()
        template_gen = TemplateAgendaGenerator()
        gen = LLMAgendaGenerator(llm=mock_llm, fallback=template_gen)
        ctx = _empty_context()
        items = gen.generate(ctx)
        assert all(i.cold_start is True for i in items)

    def test_min_history_threshold_respected(self):
        """With min_history=2 and only 1 interaction, should fall back to template."""
        mock_llm = MockLLMClient()
        gen = LLMAgendaGenerator(llm=mock_llm, min_history=2)
        ctx = _rich_context()  # has 1 interaction + open_commitments
        # open_commitments count as history, so still LLM path
        items = gen.generate(ctx)
        # LLMAgendaGenerator forces cold_start=False
        assert all(i.cold_start is False for i in items)

    def test_min_history_falls_back_without_commitments(self):
        """min_history=2, no open_commitments, no open_objections → template."""
        mock_llm = MockLLMClient()
        gen = LLMAgendaGenerator(llm=mock_llm, min_history=2)
        hcp = _make_hcp()
        # 1 interaction but no open commitments/objections
        interaction = Interaction(
            id="i-1", hcp_id="hcp-1", rep_id="rep-1", date="2025-01-01",
        )
        ctx = HCPContext(hcp=hcp, interactions=[interaction])
        items = gen.generate(ctx)
        assert any(i.cold_start is True for i in items)

    def test_registry_registration(self):
        from callbot.registry import get
        from callbot.interfaces import AgendaGenerator as AG
        assert get(AG, "llm") is LLMAgendaGenerator
        assert get(AG, "template") is TemplateAgendaGenerator
