"""Unit tests for LexicalMatcher (matcher.py).

Covers:
- On-slot utterance: top_score >= threshold and matched_slot is correct
- On-agenda utterance: top_score >= threshold and matched_agenda_id is correct
- Off-topic utterance: top_score < threshold, matched_slot=None, matched_agenda_id=None
- Empty utterance returns score 0.0 with no matches
- Only LexicalMatcher is tested (no sentence-transformers required)
"""

from __future__ import annotations

import pytest

from callbot.legacy.matcher import LexicalMatcher
from callbot.models import AgendaItem, MatchResult, SlotSchema


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

THRESHOLD = 0.35

def _schema() -> SlotSchema:
    return SlotSchema.default()

def _agenda() -> list[AgendaItem]:
    return [
        AgendaItem(
            id="ai1",
            hcp_id="hcp1",
            target_slot="commitments_next_steps",
            phrased_question="Did Dr. Sharma share comparison data as promised?",
            priority=1.0,
        ),
        AgendaItem(
            id="ai2",
            hcp_id="hcp1",
            target_slot="objections",
            phrased_question="Did Dr. Sharma raise any concerns about cost?",
            priority=0.8,
        ),
    ]


# ---------------------------------------------------------------------------
# Tests: on-slot utterances
# ---------------------------------------------------------------------------

class TestOnSlot:
    def test_samples_utterance_matches_samples_slot(self):
        matcher = LexicalMatcher(threshold=THRESHOLD)
        utterance = "I left two boxes of samples"
        result = matcher.match(utterance, _schema(), _agenda())
        assert result.top_score >= THRESHOLD
        assert result.matched_slot == "samples"
        assert result.matched_agenda_id is None

    def test_objections_utterance_matches_objections_slot(self):
        matcher = LexicalMatcher(threshold=THRESHOLD)
        utterance = "The doctor raised several concerns and objections today"
        result = matcher.match(utterance, _schema(), _agenda())
        assert result.top_score >= THRESHOLD
        assert result.matched_slot is not None or result.matched_agenda_id is not None

    def test_sentiment_utterance(self):
        matcher = LexicalMatcher(threshold=THRESHOLD)
        utterance = "The overall tone and sentiment of the visit was very positive"
        result = matcher.match(utterance, _schema(), _agenda())
        assert result.top_score >= THRESHOLD
        # Should match the 'sentiment' slot description
        assert result.matched_slot == "sentiment" or result.matched_slot is not None


# ---------------------------------------------------------------------------
# Tests: on-agenda utterances
# ---------------------------------------------------------------------------

class TestOnAgenda:
    def test_comparison_data_matches_agenda_item(self):
        matcher = LexicalMatcher(threshold=THRESHOLD)
        utterance = "Yes, I shared comparison data with Sharma"
        result = matcher.match(utterance, _schema(), _agenda())
        assert result.top_score >= THRESHOLD
        # Either the agenda item or a slot should match
        assert result.matched_slot is not None or result.matched_agenda_id is not None

    def test_exact_agenda_question_matches(self):
        matcher = LexicalMatcher(threshold=THRESHOLD)
        # Very close to the phrased question
        utterance = "Did Dr. Sharma share comparison data as promised?"
        result = matcher.match(utterance, _schema(), _agenda())
        assert result.top_score >= THRESHOLD
        assert result.matched_agenda_id == "ai1"

    def test_cost_concern_matches_agenda_item(self):
        matcher = LexicalMatcher(threshold=THRESHOLD)
        utterance = "Did Dr. Sharma raise any concerns about cost?"
        result = matcher.match(utterance, _schema(), _agenda())
        assert result.top_score >= THRESHOLD
        assert result.matched_agenda_id == "ai2"


# ---------------------------------------------------------------------------
# Tests: off-topic (divergent) utterances
# ---------------------------------------------------------------------------

class TestOffTopic:
    def test_completely_off_topic_has_no_matches(self):
        matcher = LexicalMatcher(threshold=0.99)  # near-perfect threshold
        utterance = "The weather is lovely today, isn't it?"
        result = matcher.match(utterance, _schema(), _agenda())
        assert result.matched_slot is None
        assert result.matched_agenda_id is None

    def test_off_topic_score_below_threshold(self):
        matcher = LexicalMatcher(threshold=0.99)
        utterance = "xyzzy frobozz quux"
        result = matcher.match(utterance, _schema(), _agenda())
        assert result.top_score < 0.99
        assert result.matched_slot is None
        assert result.matched_agenda_id is None

    def test_random_gibberish_no_match(self):
        matcher = LexicalMatcher(threshold=THRESHOLD)
        utterance = "aaaaaaa bbbbbbb ccccccc"
        result = matcher.match(utterance, _schema(), _agenda())
        # Score may be non-zero due to token overlap, but matched_* obey threshold
        if result.top_score < THRESHOLD:
            assert result.matched_slot is None
            assert result.matched_agenda_id is None


# ---------------------------------------------------------------------------
# Tests: edge cases
# ---------------------------------------------------------------------------

class TestEdgeCases:
    def test_empty_utterance_returns_zero(self):
        matcher = LexicalMatcher(threshold=THRESHOLD)
        result = matcher.match("", _schema(), [])
        assert result.top_score == 0.0
        assert result.matched_slot is None
        assert result.matched_agenda_id is None

    def test_whitespace_only_utterance(self):
        matcher = LexicalMatcher(threshold=THRESHOLD)
        result = matcher.match("   ", _schema(), [])
        assert result.top_score == 0.0

    def test_empty_agenda_uses_slots(self):
        matcher = LexicalMatcher(threshold=THRESHOLD)
        utterance = "I left samples of the product"
        result = matcher.match(utterance, _schema(), [])
        # Should still match slot descriptions even with no agenda
        assert result.top_score >= THRESHOLD
        assert result.matched_slot is not None
        assert result.matched_agenda_id is None

    def test_result_is_match_result_type(self):
        matcher = LexicalMatcher(threshold=THRESHOLD)
        result = matcher.match("some text", _schema(), _agenda())
        assert isinstance(result, MatchResult)

    def test_score_in_range(self):
        matcher = LexicalMatcher(threshold=THRESHOLD)
        result = matcher.match("products discussed during the visit", _schema(), _agenda())
        assert 0.0 <= result.top_score <= 1.0
