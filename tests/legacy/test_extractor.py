"""Unit tests for LLMExtractor — all offline via MockLLMClient."""

from __future__ import annotations

import pytest

from callbot.legacy.extractor import LLMExtractor
from callbot.llm.mock_client import MockLLMClient
from callbot.models import Interaction, SlotSchema


def _run_extract(transcript: str, hcp_id: str = "hcp-1", rep_id: str = "rep-1") -> Interaction:
    llm = MockLLMClient()
    extractor = LLMExtractor(llm=llm)
    schema = SlotSchema.default()
    return extractor.extract(transcript, hcp_id, rep_id, schema)


# ---------------------------------------------------------------------------
# Basic extraction tests
# ---------------------------------------------------------------------------


class TestLLMExtractor:
    def test_returns_interaction(self):
        result = _run_extract("Rep discussed product efficacy with the doctor.")
        assert isinstance(result, Interaction)

    def test_hcp_id_overridden(self):
        result = _run_extract("Some transcript text.", hcp_id="hcp-XYZ")
        assert result.hcp_id == "hcp-XYZ"

    def test_rep_id_overridden(self):
        result = _run_extract("Some transcript text.", rep_id="rep-ABC")
        assert result.rep_id == "rep-ABC"

    def test_raw_transcript_set(self):
        transcript = "Rep: Hello doctor. Doctor: Hello."
        result = _run_extract(transcript)
        assert result.raw_transcript == transcript

    def test_adverse_event_flag_rash(self):
        """Critical: 'rash' in transcript must set adverse_event_flag=True."""
        transcript = (
            "Rep: Any issues since starting the medication? "
            "Doctor: Yes, the patient developed a rash after the first dose."
        )
        result = _run_extract(transcript)
        assert result.adverse_event_flag is True, (
            "adverse_event_flag should be True when transcript mentions a rash"
        )

    def test_adverse_event_flag_side_effect(self):
        """'side effect' in transcript must set adverse_event_flag=True."""
        transcript = (
            "Doctor: The patient reported a side effect — mild nausea in the first week."
        )
        result = _run_extract(transcript)
        assert result.adverse_event_flag is True

    def test_no_adverse_event_flag_when_clean(self):
        transcript = (
            "Rep: How has the patient responded to the medication? "
            "Doctor: Very well, no issues at all."
        )
        result = _run_extract(transcript)
        assert result.adverse_event_flag is False

    def test_id_is_set(self):
        result = _run_extract("Some transcript.")
        assert result.id is not None
        assert len(result.id) > 0

    def test_adverse_event_nausea(self):
        transcript = "Patient reported nausea and vomiting after the first dose."
        result = _run_extract(transcript)
        assert result.adverse_event_flag is True

    def test_adverse_event_allergic_reaction(self):
        transcript = "The doctor reported an allergic reaction to the drug."
        result = _run_extract(transcript)
        assert result.adverse_event_flag is True

    def test_slot_schema_used(self):
        """Extractor should work with a custom slot schema."""
        llm = MockLLMClient()
        extractor = LLMExtractor(llm=llm)
        schema = SlotSchema(slots={"products_discussed": "Products mentioned"})
        result = extractor.extract("Some transcript.", "hcp-1", "rep-1", schema)
        assert isinstance(result, Interaction)

    def test_registry_registration(self):
        from callbot.registry import get
        from callbot.interfaces import Extractor as ExtractorInterface
        assert get(ExtractorInterface, "llm") is LLMExtractor

    def test_products_extracted_from_transcript(self):
        """Products mentioned by name should be captured."""
        transcript = "Rep discussed nexavar with the oncologist."
        result = _run_extract(transcript)
        # MockLLMClient detects known pharma words
        assert "nexavar" in result.products_discussed

    def test_multiple_calls_produce_unique_ids(self):
        """Each extraction should produce a unique interaction ID."""
        r1 = _run_extract("Transcript one.")
        r2 = _run_extract("Transcript two.")
        assert r1.id != r2.id
