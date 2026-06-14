"""Compliance engine — AE detection + output guardrails (§8.8, §14).

Rules-based by default; an optional small LLM can be layered on top.
Fail closed: guard_output always drops offending sentences, never raises.
"""

from __future__ import annotations

import re
from typing import Optional

from callbot.interfaces import ComplianceEngine, LLMClient
from callbot.registry import register

# ---------------------------------------------------------------------------
# Adverse-event keyword patterns
# ---------------------------------------------------------------------------

# Specific symptoms (plural-tolerant) — a direct adverse-event signal on their own.
_AE_SYMPTOMS: list[re.Pattern[str]] = [
    re.compile(p, re.IGNORECASE) for p in [
        r"\brash(es)?\b", r"\bnausea\b", r"\bvomit(ing|ed|s)?\b",
        r"\bheadaches?\b", r"\bmigraine?s?\b", r"\bdizz(y|iness)\b",
        r"\bswell(ing|ed|s)?\b", r"\bswollen\b", r"\bhives\b",
        r"\bfevers?\b", r"\bchills?\b", r"\baller(gic|gy|gies)\b",
        r"\banaphyla", r"\bitch(ing|y|es)?\b", r"\bdiarrh",
        r"\bseizures?\b", r"\bnumbness\b", r"\btingl(e|ing)\b",
        r"\bfaint(ing|ed|s)?\b", r"\binsomnia\b", r"\bfatigue\b",
        r"\binjur(y|ies|ed)\b", r"\bhospitali[sz]", r"\bbleed(ing|s)?\b",
        r"\bbruis(e|es|ing|ed)\b", r"\bshortness of breath\b",
        r"\btrouble breathing\b", r"\bpalpitation", r"\bweakness\b",
    ]
]

# Generic terms — only count as an AE when paired with a patient/event context
# (so "concern about the side-effect profile" — an HCP objection — is NOT an AE).
_AE_GENERIC: list[re.Pattern[str]] = [
    re.compile(p, re.IGNORECASE) for p in [
        r"\bside[\s\-]?effects?\b", r"\badverse\b", r"\breaction\b",
        r"\bintoler(ant|ance)\b", r"\btoxicit", r"\badverse event\b",
    ]
]

_AE_CONTEXT: list[re.Pattern[str]] = [
    re.compile(p, re.IGNORECASE) for p in [
        r"\bpatients?\b", r"\bcase\b",
        r"\b(developed|experienced|reported|suffered|complained|noticed)\b",
        r"\bhad (a|an|some)\b", r"\bfelt\b",
        r"\bafter (the )?(dose|first dose|treatment|therapy|infusion|starting|taking)\b",
        r"\bstarted (on|the|taking)\b", r"\bsince starting\b",
        r"\bon the (drug|therapy|treatment|medication)\b",
    ]
]

# ---------------------------------------------------------------------------
# Medical-claim / efficacy-claim patterns (guard_output — drop sentences)
# ---------------------------------------------------------------------------

_CLAIM_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"\bcures?\b", re.IGNORECASE),
    re.compile(r"\btreats?\b", re.IGNORECASE),
    re.compile(r"\bmore effective than\b", re.IGNORECASE),
    re.compile(r"\bclinically proven\b", re.IGNORECASE),
    re.compile(r"\brecommend(ed)? dose\b", re.IGNORECASE),
    re.compile(r"\bis safe for\b", re.IGNORECASE),
    re.compile(r"\bproven to\b", re.IGNORECASE),
    re.compile(r"\bsuperior to\b", re.IGNORECASE),
    re.compile(r"\boutperforms?\b", re.IGNORECASE),
    re.compile(r"\bguaranteed?\b", re.IGNORECASE),
    re.compile(r"\bno side effects?\b", re.IGNORECASE),
    re.compile(r"\bsafe and effective\b", re.IGNORECASE),
    re.compile(r"\bmedically advised?\b", re.IGNORECASE),
    re.compile(r"\byou should (take|use|try)\b", re.IGNORECASE),
    re.compile(r"\bI recommend\b", re.IGNORECASE),
    re.compile(r"\bshould prescribe\b", re.IGNORECASE),
    re.compile(r"\bdosage (is|should)\b", re.IGNORECASE),
]

# Simple sentence splitter — splits on . ! ? followed by whitespace or end.
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|(?<=[.!?])$")


def _split_sentences(text: str) -> list[str]:
    """Split text into sentences, keeping trailing punctuation."""
    parts = _SENTENCE_SPLIT.split(text.strip())
    return [p.strip() for p in parts if p.strip()]


def _sentence_has_claim(sentence: str) -> bool:
    return any(p.search(sentence) for p in _CLAIM_PATTERNS)


@register("rules_llm", ComplianceEngine)
class RulesPlusLLMCompliance(ComplianceEngine):
    """Rules-based AE detection and output guardrails, with optional LLM layer.

    The ``llm`` parameter is optional. When not supplied the engine is
    rules-only, which is sufficient for production safety.  When an LLM is
    supplied it is used as a *supplementary* check: the rule result wins if it
    is already ``True``.
    """

    def __init__(self, llm: Optional[LLMClient] = None) -> None:
        self._llm = llm

    # ------------------------------------------------------------------
    # ComplianceEngine interface
    # ------------------------------------------------------------------

    def detect_adverse_event(self, text: str) -> bool:
        """Return True if any AE-related keyword/phrase is found.

        Rules run first; if they fire we return immediately without an LLM
        call.  If rules miss and an LLM is provided, we ask the LLM for a
        second opinion.
        """
        # This is the FAIL-OPEN BACKSTOP for the safety record — high recall by
        # design (over-capture is acceptable; a human triages the queue). Precision
        # (patient-AE vs an HCP's general side-effect *concern*) is the LLM
        # classifier's job in the conversation layer, not this regex.
        if any(p.search(text) for p in _AE_SYMPTOMS):
            return True
        if any(p.search(text) for p in _AE_GENERIC):
            return True

        if self._llm is not None:
            try:
                system = (  # noqa: E501
                    "You are a pharmacovigilance classifier. "
                    "Reply with only 'yes' or 'no'. "
                    "Does the following text describe or mention an adverse event, "
                    "side effect, or safety concern related to a medical product?"
                )
                result: str = self._llm.complete(
                    system=system,
                    messages=[{"role": "user", "content": text}],
                )
                if isinstance(result, str) and result.strip().lower().startswith("yes"):
                    return True
            except Exception:
                # Fail open for AE detection LLM layer — rules already said False
                pass

        return False

    def has_adverse_symptom(self, text: str) -> bool:
        """True if a SPECIFIC symptom is mentioned (high precision). Used as a
        conversational AE backstop for recall when the LLM classifier misses one;
        generic terms are deliberately excluded here (they need the classifier)."""
        return any(p.search(text) for p in _AE_SYMPTOMS)

    def guard_output(self, text: str) -> str:
        """Remove sentences that contain medical advice or efficacy claims.

        Splits the text into sentences, drops any that match a claim pattern,
        and rejoins.  Returns an empty string if all sentences are offending.
        Never raises.
        """
        if not text:
            return text

        try:
            sentences = _split_sentences(text)
            clean = [s for s in sentences if not _sentence_has_claim(s)]
            if not clean:
                return ""
            # Re-join — add a space between sentences.
            return " ".join(clean)
        except Exception:
            # Absolute last resort — return empty to fail closed.
            return ""
