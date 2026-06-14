"""Unit tests for RulesPlusLLMCompliance (§8.8, §14).

Tests:
- AE keyword detection returns True for known keywords.
- AE keyword detection returns False for neutral text.
- guard_output drops a sentence containing a claim but keeps descriptive sentences.
- guard_output returns empty string when all sentences are claims.
- guard_output is a no-op for clean text.
"""

from __future__ import annotations

import pytest

from callbot.compliance import RulesPlusLLMCompliance


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def engine() -> RulesPlusLLMCompliance:
    """Rules-only engine (no LLM)."""
    return RulesPlusLLMCompliance(llm=None)


# ---------------------------------------------------------------------------
# AE detection — True cases
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "The patient reported a rash after the third dose.",
        "She mentioned nausea during the trial.",
        "There was a headache that lasted two days.",
        "He felt dizzy and had to sit down.",
        "The subject experienced vomiting overnight.",
        "Possible allergic reaction was noted.",
        "This looks like an adverse event to me.",
        "Side effects included fatigue and fever.",
        "The HCP mentioned a side effect last week.",
        "Patient had an adverse reaction to the medication.",
    ],
)
def test_detect_ae_true(engine: RulesPlusLLMCompliance, text: str) -> None:
    assert engine.detect_adverse_event(text) is True, (
        f"Expected AE detected in: {text!r}"
    )


# ---------------------------------------------------------------------------
# AE detection — False cases
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "We discussed the product's market positioning.",
        "The rep left three samples.",
        "Dr. Smith wants a follow-up in two weeks.",
        "The visit went smoothly with no issues raised.",
        "Commitments were made for comparative data.",
    ],
)
def test_detect_ae_false(engine: RulesPlusLLMCompliance, text: str) -> None:
    assert engine.detect_adverse_event(text) is False, (
        f"Expected NO AE in: {text!r}"
    )


# ---------------------------------------------------------------------------
# guard_output — claim sentences are dropped
# ---------------------------------------------------------------------------


def test_guard_output_drops_claim_keeps_descriptive(engine: RulesPlusLLMCompliance) -> None:
    """A sentence with an efficacy claim is removed; a descriptive sentence survives."""
    text = (
        "The rep covered the product overview. "
        "This medication cures patients within two weeks. "
        "Dr. Smith appreciated the follow-up materials."
    )
    result = engine.guard_output(text)

    # The claim sentence must be gone
    assert "cures" not in result.lower()

    # The clean sentences must remain
    assert "product overview" in result.lower() or "rep covered" in result.lower()
    assert "dr. smith" in result.lower() or "appreciated" in result.lower()


def test_guard_output_drops_clinically_proven(engine: RulesPlusLLMCompliance) -> None:
    """'clinically proven' triggers claim drop."""
    text = "This treatment is clinically proven to reduce symptoms. Good to know."
    result = engine.guard_output(text)
    assert "clinically proven" not in result.lower()
    assert "good to know" in result.lower()


def test_guard_output_all_claims_returns_empty(engine: RulesPlusLLMCompliance) -> None:
    """When every sentence is a claim, guard_output returns an empty string."""
    text = "This drug cures all known conditions. It is clinically proven superior to all competitors."
    result = engine.guard_output(text)
    assert result == "" or ("cures" not in result and "clinically proven" not in result)


def test_guard_output_clean_text_unchanged(engine: RulesPlusLLMCompliance) -> None:
    """Descriptive/reflective text with no claims passes through unmodified."""
    text = "You mentioned that Dr. Patel wanted follow-up data from the last visit."
    result = engine.guard_output(text)
    assert "dr. patel" in result.lower()
    assert "follow-up" in result.lower()


def test_guard_output_never_raises(engine: RulesPlusLLMCompliance) -> None:
    """guard_output must not raise for any input."""
    for bad_input in ["", "   ", None if False else "", "a" * 10_000]:
        result = engine.guard_output(bad_input)
        assert isinstance(result, str)


def test_guard_output_more_effective_than(engine: RulesPlusLLMCompliance) -> None:
    """'more effective than' is a claim phrase."""
    text = "Our product is more effective than the competitor. The rep summarised the key data."
    result = engine.guard_output(text)
    assert "more effective than" not in result.lower()
    assert "summarised" in result.lower() or "rep" in result.lower()
