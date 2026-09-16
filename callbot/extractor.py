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
3. Set adverse_event_flag to true if the REP describes any side effect, adverse event, \
allergic reaction, or safety concern. The ASSISTANT's lines are questions, not reports - \
"anything like side effects or cost?" describes nothing.
4. File each fact in the ONE field it belongs to (definitions below). An empty list is the \
correct answer whenever nothing fits — most visits have no commitment at all. Never move a \
fact into a field just so the field is not empty.
5. Output ONLY a JSON object matching the Interaction schema. No prose, no code fences.

Field definitions:
- commitments: a FUTURE action that the rep or the HCP explicitly said they WILL take after \
this visit ("I'll get the MSL in next week", "he'll review the data before we meet").
  Not a commitment:
    * something that ALREADY happened ("the script went in yesterday", "we reviewed the \
data") -> key_points
    * a decision or intention about treatment ("he wants to go ahead with it", "he decided \
to prescribe") -> key_points
    * a barrier or something pending on someone else ("prior auth is still with the payer", \
"they want documentation") -> objections
- objections: HCP concerns, hesitation or pushback, AND access/coverage/payer/prior-auth \
barriers.
- key_points: what happened and what was decided — status updates, decisions, facts.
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

        interaction = self._llm.complete(
            system=_SYSTEM_PROMPT,
            messages=messages,
            response_model=Interaction,
        )
        # A model can return a shape that validates as JSON but not as an Interaction (e.g. a
        # bare list). The end-of-call commit is the LAST thing a call does - it must degrade to
        # an empty-but-valid record with the transcript attached, never raise and lose the call.
        if not isinstance(interaction, Interaction):
            if isinstance(interaction, list) and interaction and isinstance(interaction[0], dict):
                try:
                    interaction = Interaction.model_validate(interaction[0])
                except Exception:
                    interaction = Interaction(id="", hcp_id=hcp_id, rep_id=rep_id)
            else:
                interaction = Interaction(id="", hcp_id=hcp_id, rep_id=rep_id)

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
