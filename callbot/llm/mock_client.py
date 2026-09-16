"""Mock LLM client — deterministic, no network, used in tests."""

from __future__ import annotations

import json
from typing import Any, Optional

from callbot.interfaces import LLMClient


class MockLLMClient(LLMClient):
    """Deterministic mock that inspects prompts and returns canned data.

    Usable directly (no factory wrapping required) — when response_model is
    given, MockLLMClient validates and returns a model instance itself so the
    integration tests work without the ValidatingLLM wrapper.
    """

    def __init__(self, model_id: str = "mock", canned: Any = None) -> None:
        self._model_id = model_id
        self._canned = canned

    @property
    def model_id(self) -> str:
        return self._model_id

    # ------------------------------------------------------------------
    # internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _text(system: str, messages: list[dict[str, str]]) -> str:
        """Combine all text for intent detection."""
        parts = [system] + [m.get("content", "") for m in messages]
        return " ".join(parts).lower()

    @staticmethod
    def _is_agenda(combined: str) -> bool:
        return any(
            kw in combined
            for kw in ("agenda", "generate agenda", "hcp context", "next visit", "agenda item")
        )

    @staticmethod
    def _is_extraction(combined: str) -> bool:
        return any(
            kw in combined
            for kw in ("extract", "transcript", "interaction", "slot", "logging")
        )

    @staticmethod
    def _is_classification(combined: str) -> bool:
        # The per-turn comprehension classifier prompt — checked BEFORE extraction since it
        # also mentions slots/logging. Detected by its distinctive intent schema.
        return "classify one rep utterance" in combined and "intent" in combined

    # ------------------------------------------------------------------
    # classification helper (deterministic mock of the turn-intent classifier)
    # ------------------------------------------------------------------

    @staticmethod
    def _build_analysis(combined: str) -> dict:
        """Deterministic TurnAnalysis for offline tests — simulates the LLM intent read.

        This is TEST scaffolding inside the mock model (the production path uses the real
        classifier); it is NOT routing logic in the dialogue manager. Kept intentionally
        simple — unit tests that need a precise intent inject it via a fake classifier.
        """
        # pull the rep's utterance out of the user prompt
        utt = ""
        if 'rep just said: "' in combined:
            utt = combined.split('rep just said: "', 1)[1].split('"', 1)[0].strip()
        u = utt.lower()

        def has(*kws: str) -> bool:
            return any(k in u for k in kws)

        adverse = has("rash", "side effect", "adverse", "nausea", "vomit", "allergic",
                      "headache", "swelling")
        off_domain = has("traffic", "parking", "weather", "rain", "lunch", "dinner",
                         "car broke", "highway", "commute")
        objection = has("concern", "worried", "not sure", "hesitant", "barrier", "prior auth",
                        "formulary", "billing", "denial", "reimburs", "340b", "objection")

        # intent (first match wins; provide_info is the catch-all default)
        if adverse:
            intent = "provide_info"
        elif off_domain:
            intent = "off_domain"
        elif has("not following", "following you", "what do you mean", "confused",
                 "lost me", "don't understand", "dont understand", "not sure i"):
            intent = "confusion"
        elif has("you are asking", "you're asking", "i said", "that's wrong", "thats wrong",
                 "not what i"):
            intent = "correction"
        elif has("end the call", "end this call", "wrap up", "we're done", "were done",
                 "hang up", "close the call", "goodbye", "bye"):
            intent = "end_call"
        elif "?" in utt or u.split()[:1] and u.split()[0] in (
                "what", "when", "who", "where", "why", "how", "which"):
            intent = "question"
        elif has("nothing else", "nothing more", "that's it", "thats it", "that's all",
                 "thats all", "i'm good", "im good", "i'm done", "im done") or u in (
                "no", "nope", "nah", "no.", "no thanks"):
            intent = "decline_more"
        elif u in ("yes", "yeah", "yep", "yup", "sure", "ok", "okay", "ready", "you got it",
                   "sounds good") or has("let's get started", "lets get started",
                   "let's go", "lets go", "i'm ready", "im ready"):
            intent = "affirm"
        else:
            intent = "provide_info"

        return {
            "in_domain": not off_domain,
            "adverse_event": adverse,
            "objection": objection and not off_domain,
            "fills": [],
            "sentiment": "neutral",
            "intent": intent,
            "notes": [],
        }

    # ------------------------------------------------------------------
    # agenda helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _build_agenda_items(combined: str, hcp_id: str = "hcp-mock") -> list[dict]:
        """Build agenda items grounded in facts found in the prompt."""
        items: list[dict] = []
        idx = 0

        # Check for specific context clues
        has_comparison = "comparison" in combined
        has_commitment = "commitment" in combined or "open commitment" in combined
        has_objection = "objection" in combined
        has_rash = "rash" in combined or "side effect" in combined or "adverse" in combined
        has_samples = "sample" in combined

        if has_commitment and has_comparison:
            items.append({
                "id": f"mock-agenda-{idx}",
                "hcp_id": hcp_id,
                "target_slot": "commitments_next_steps",
                "phrased_question": (
                    "Last time you asked for comparison data before deciding — "
                    "were you able to review it?"
                ),
                "rationale": "Open commitment about comparison data from previous visit.",
                "priority": 0.9,
                "source_facts": ["open commitment: comparison data"],
                "cold_start": False,
            })
            idx += 1
        elif has_commitment:
            items.append({
                "id": f"mock-agenda-{idx}",
                "hcp_id": hcp_id,
                "target_slot": "commitments_next_steps",
                "phrased_question": "Were you able to follow up on the commitment from our last visit?",
                "rationale": "Open commitment recorded from previous interaction.",
                "priority": 0.85,
                "source_facts": ["open commitment from prior call"],
                "cold_start": False,
            })
            idx += 1

        if has_objection:
            items.append({
                "id": f"mock-agenda-{idx}",
                "hcp_id": hcp_id,
                "target_slot": "objections",
                "phrased_question": "Have any of the concerns you raised last time been addressed?",
                "rationale": "Open objection recorded in HCP history.",
                "priority": 0.8,
                "source_facts": ["open objection from prior call"],
                "cold_start": False,
            })
            idx += 1

        if has_rash:
            items.append({
                "id": f"mock-agenda-{idx}",
                "hcp_id": hcp_id,
                "target_slot": "adverse_event_flag",
                "phrased_question": "Were there any follow-up reports on the side effect you mentioned?",
                "rationale": "Adverse event or side effect mentioned in prior context.",
                "priority": 0.95,
                "source_facts": ["adverse event mention"],
                "cold_start": False,
            })
            idx += 1

        # Always add a products item
        items.append({
            "id": f"mock-agenda-{idx}",
            "hcp_id": hcp_id,
            "target_slot": "products_discussed",
            "phrased_question": "Which products would you like to focus on today?",
            "rationale": "Standard product coverage check.",
            "priority": 0.5,
            "source_facts": [],
            "cold_start": len(items) == 0,
        })
        idx += 1

        if has_samples:
            items.append({
                "id": f"mock-agenda-{idx}",
                "hcp_id": hcp_id,
                "target_slot": "samples",
                "phrased_question": "Would you like to receive samples for any of the products today?",
                "rationale": "Samples topic referenced in context.",
                "priority": 0.4,
                "source_facts": ["sample history" if "sample" in combined else ""],
                "cold_start": False,
            })

        return items

    # ------------------------------------------------------------------
    # extraction helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _build_interaction(combined: str) -> dict:
        """Build an Interaction-shaped dict from transcript text.

        Only scans the transcript portion of the prompt (after "Transcript:") for
        adverse-event and product keywords so system-prompt boilerplate does not
        create false positives.
        """
        products: list[str] = []
        objections: list[str] = []
        commitments: list[str] = []
        key_points = ""
        adverse_event_flag = False

        # Extract just the transcript text so system-prompt boilerplate
        # (which mentions "adverse event" as an instruction) doesn't trigger AE.
        if "transcript:" in combined:
            transcript_text = combined.split("transcript:", 1)[1].strip()
        else:
            transcript_text = combined

        # Detect adverse events — scan ONLY what the REP said. Bot lines ("anything like side
        # effects or cost?") are questions, not reports; transcripts without speaker labels
        # are scanned whole.
        rep_lines = [ln.split(":", 1)[1] for ln in transcript_text.splitlines()
                     if ln.strip().startswith("rep:")]
        ae_text = "\n".join(rep_lines) if rep_lines else transcript_text
        ae_keywords = [
            "rash", "side effect", "adverse event", "adverse reaction",
            "nausea", "vomiting", "allergic reaction",
        ]
        for kw in ae_keywords:
            if kw in ae_text:
                adverse_event_flag = True
                break

        # Naive product extraction from common pharma words
        pharma_words = ["nexavar", "keytruda", "humira", "aspirin", "metformin", "atorvastatin"]
        for word in pharma_words:
            if word in transcript_text:
                products.append(word)

        # Detect objections
        if "concern" in transcript_text or "worried" in transcript_text or "not sure" in transcript_text:
            objections.append("HCP expressed concern")

        # Detect commitments
        if "will send" in transcript_text or "follow up" in transcript_text or "next time" in transcript_text:
            commitments.append("Rep will follow up")

        # Key points from first sentence of transcript
        sentences = transcript_text.split(".")
        key_points = sentences[0].strip() if sentences else ""

        return {
            "id": "mock-interaction",
            "hcp_id": "hcp-mock",
            "rep_id": "rep-mock",
            "date": "",
            "products_discussed": products,
            "samples": [],
            "key_points": key_points,
            "objections": objections,
            "commitments": commitments,
            "sentiment": "neutral",
            "adverse_event_flag": adverse_event_flag,
            "raw_transcript": "",
        }

    # ------------------------------------------------------------------
    # public API
    # ------------------------------------------------------------------

    def complete(
        self,
        system: str,
        messages: list[dict[str, str]],
        response_model: Optional[type] = None,
    ) -> Any:
        # If canned response was provided, use it
        if self._canned is not None:
            raw = self._canned
            if response_model is not None:
                return self._validate(raw, response_model)
            return raw

        combined = self._text(system, messages)

        if self._is_classification(combined):
            data = self._build_analysis(combined)
            if response_model is not None:
                return self._validate(data, response_model)
            return json.dumps(data)

        if self._is_agenda(combined):
            data = self._build_agenda_items(combined)
            if response_model is not None:
                return self._validate(data, response_model)
            return json.dumps(data)

        if self._is_extraction(combined):
            data = self._build_interaction(combined)
            if response_model is not None:
                return self._validate(data, response_model)
            return json.dumps(data)

        # Generic phrasing / plain text
        return "I understand. Could you tell me more about that?"

    # ------------------------------------------------------------------
    # validation helper (mirrors ValidatingLLM logic for mock)
    # ------------------------------------------------------------------

    @staticmethod
    def _validate(data: Any, response_model: type) -> Any:
        """Validate data into response_model, supporting list[Model] too."""
        import typing

        origin = getattr(response_model, "__origin__", None)
        if origin is list:
            args = getattr(response_model, "__args__", ())
            item_cls = args[0] if args else None
            # data may be a list of dicts or a JSON string
            if isinstance(data, str):
                import json as _json
                data = _json.loads(data)
            if item_cls is not None:
                return [item_cls.model_validate(item) if isinstance(item, dict) else item
                        for item in data]
            return data
        else:
            if isinstance(data, str):
                import json as _json
                data = _json.loads(data)
            if isinstance(data, dict):
                return response_model.model_validate(data)
            return data
