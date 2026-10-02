"""Matcher implementations (§8.3).

LexicalMatcher (default): rapidfuzz token_set_ratio, sub-millisecond.
EmbeddingMatcher (optional): sentence-transformers cosine similarity, lazy import.
"""

from __future__ import annotations

from typing import Optional

from rapidfuzz import fuzz

from callbot.interfaces import Matcher
from callbot.models import AgendaItem, MatchResult, SlotSchema
from callbot.registry import register


@register("lexical", Matcher)
class LexicalMatcher(Matcher):
    """Fast lexical matcher using rapidfuzz token_set_ratio.

    Scores the utterance against each slot description and each agenda item's
    phrased_question.  Normalises the 0–100 rapidfuzz score to 0.0–1.0.
    matched_slot / matched_agenda_id are set only when top_score >= threshold.
    """

    def __init__(self, threshold: float = 0.35) -> None:
        """
        Args:
            threshold: Normalised score threshold (0.0–1.0).  Below this the
                       utterance is considered divergent/off-topic.
        """
        self._threshold = threshold

    def match(
        self,
        utterance: str,
        slot_schema: SlotSchema,
        agenda: list[AgendaItem],
    ) -> MatchResult:
        """Score utterance against slot descriptions and agenda questions.

        Returns MatchResult with top_score in [0, 1].  matched_slot and
        matched_agenda_id are None when top_score < threshold.
        """
        if not utterance.strip():
            return MatchResult(top_score=0.0)

        utt_lower = utterance.lower()
        top_score = 0.0
        matched_slot: Optional[str] = None
        matched_agenda_id: Optional[str] = None

        # Score against slot descriptions
        for slot_name, description in slot_schema.slots.items():
            raw = fuzz.token_set_ratio(utt_lower, description.lower())
            score = raw / 100.0
            if score > top_score:
                top_score = score
                matched_slot = slot_name
                matched_agenda_id = None  # slot win overrides agenda

        # Score against agenda phrased questions
        for item in agenda:
            raw = fuzz.token_set_ratio(utt_lower, item.phrased_question.lower())
            score = raw / 100.0
            if score > top_score:
                top_score = score
                matched_agenda_id = item.id
                matched_slot = None  # agenda win overrides slot

        # Apply threshold: only expose matched_* if above threshold
        if top_score < self._threshold:
            matched_slot = None
            matched_agenda_id = None

        return MatchResult(
            top_score=top_score,
            matched_slot=matched_slot,
            matched_agenda_id=matched_agenda_id,
        )


@register("embedding", Matcher)
class EmbeddingMatcher(Matcher):
    """Optional sentence-transformers cosine-similarity matcher.

    sentence_transformers is imported lazily inside __init__ so that
    importing this module never requires the package to be installed.
    Raises ImportError at construction time if the package is missing.
    """

    def __init__(self, model_name: str = "all-MiniLM-L6-v2", threshold: float = 0.35) -> None:
        # Lazy import — will raise ImportError if package absent
        from sentence_transformers import SentenceTransformer  # type: ignore[import]
        import numpy as np  # type: ignore[import]

        self._np = np
        self._model = SentenceTransformer(model_name)
        self._threshold = threshold

    def match(
        self,
        utterance: str,
        slot_schema: SlotSchema,
        agenda: list[AgendaItem],
    ) -> MatchResult:
        """Cosine-similarity match using dense embeddings."""
        np = self._np

        if not utterance.strip():
            return MatchResult(top_score=0.0)

        # Build candidate list: (label_type, id_str, text)
        candidates: list[tuple[str, str, str]] = []
        for slot_name, description in slot_schema.slots.items():
            candidates.append(("slot", slot_name, description))
        for item in agenda:
            candidates.append(("agenda", item.id, item.phrased_question))

        if not candidates:
            return MatchResult(top_score=0.0)

        texts = [utterance] + [c[2] for c in candidates]
        embeddings = self._model.encode(texts, convert_to_numpy=True, normalize_embeddings=True)
        utt_emb = embeddings[0]
        cand_embs = embeddings[1:]

        # Cosine similarity (already L2-normalised)
        sims: list[float] = [float(np.dot(utt_emb, e)) for e in cand_embs]

        top_idx = int(np.argmax(sims))
        top_score = float(sims[top_idx])
        label_type, id_str, _ = candidates[top_idx]

        matched_slot: Optional[str] = None
        matched_agenda_id: Optional[str] = None

        if top_score >= self._threshold:
            if label_type == "slot":
                matched_slot = id_str
            else:
                matched_agenda_id = id_str

        return MatchResult(
            top_score=top_score,
            matched_slot=matched_slot,
            matched_agenda_id=matched_agenda_id,
        )
