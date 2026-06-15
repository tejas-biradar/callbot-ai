"""Extractor implementation — slow path, structured transcript logging (§8.7, §9.2)."""

from __future__ import annotations

import uuid

from callbot.interfaces import Extractor, LLMClient
from callbot.models import Interaction, SlotSchema
from callbot.registry import register


_SYSTEM_PROMPT = """\
You are a pharmaceutical call-logging assistant that extracts structured data \
from a sales rep's transcript.

Rules:
1. Extract ONLY what was explicitly said in the transcript — do not infer or invent.
2. Use raw mentions for products and people (names as spoken, not resolved IDs).
3. Set adverse_event_flag to true if any side effect, adverse event, allergic reaction, \
or safety concern is described.
4. Fill all Interaction fields; leave lists empty if nothing was mentioned.
5. Output ONLY a JSON object matching the Interaction schema. No prose, no code fences.
"""


@register("llm", Extractor)
class LLMExtractor(Extractor):
    """Extracts a structured Interaction from a finished call transcript using an LLM."""

    def __init__(self, llm: LLMClient) -> None:
        self._llm = llm

    def extract(
        self,
        transcript: str,
        hcp_id: str,
        rep_id: str,
        slot_schema: SlotSchema,
    ) -> Interaction:
        slot_desc = "\n".join(
            f"  {slot}: {desc}" for slot, desc in slot_schema.slots.items()
        )

        messages = [
            {
                "role": "user",
                "content": (
                    "Extract a structured Interaction from the following transcript.\n\n"
                    f"Slot schema (what to capture):\n{slot_desc}\n\n"
                    f"Transcript:\n{transcript}\n\n"
                    "Return a JSON object with fields: id, hcp_id, rep_id, date, "
                    "products_discussed, samples, key_points, objections, commitments, "
                    "sentiment, adverse_event_flag, raw_transcript."
                ),
            }
        ]

        interaction: Interaction = self._llm.complete(
            system=_SYSTEM_PROMPT,
            messages=messages,
            response_model=Interaction,
        )

        # Override identity fields and raw transcript regardless of what the LLM produced
        return interaction.model_copy(
            update={
                "id": interaction.id if interaction.id and interaction.id != "mock-interaction"
                      else str(uuid.uuid4()),
                "hcp_id": hcp_id,
                "rep_id": rep_id,
                "raw_transcript": transcript,
            }
        )
