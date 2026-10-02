"""Phraser implementations — convert a BotAction into a spoken-style string (§8.5).

PassthroughPhraser: instant, no LLM — uses the pre-phrased question from the
    agenda item, run through the compliance guard.

LLMPhraser: if no pre-phrased question exists, calls a small LLM for a
    one-sentence rendering, always passing the result through compliance guard.
"""

from __future__ import annotations

from callbot.interfaces import ComplianceEngine, LLMClient, Phraser
from callbot.models import BotAction, HCPContext
from callbot.registry import register

_WRAP_UP_LINE = (
    "Sounds like that covers the visit — I've captured everything. "
    "Anything I missed, or are you all set?"
)
_WRAP_FINAL_LINE = "All set — everything's saved. Take care!"

_GREET_LINE = "Hi — ready to capture the notes from your visit?"
_IDENTITY_LINE = "Who did you meet with, and what was the account name and location?"
_PRODUCT_LINE = "Which product did you focus on?"
_CLARIFY_LINE = (
    "Sorry, let me back up — I'm just here to log this visit. "
    "What would you like me to capture?"
)

_DEFER_LINE = "Noted — we'll come back to that."

_ACK_LINE = "Got it — I've noted that."

_AE_LINE = (
    "Thank you for flagging that — I've recorded it as a possible adverse event "
    "and routed it to the safety team. Anything else about it I should capture?"
)


@register("passthrough", Phraser)
class PassthroughPhraser(Phraser):
    """Default, instant phraser: return the pre-phrased question, guarded.

    No LLM calls whatsoever.
    """

    def __init__(self, compliance: ComplianceEngine) -> None:
        self._compliance = compliance

    def phrase(self, action: BotAction, hcp_context: HCPContext) -> str:
        if action.kind == "ASK":
            if action.clarify:
                return self._compliance.guard_output(_CLARIFY_LINE)
            if action.topic:  # debrief a product/continuity topic (NOT quiz the rep)
                said = getattr(action, "confirmed_line", "")
                lead = (f"{action.context_fact.rstrip('.')} — " if action.context_fact else "")
                if said:
                    lead = f"{said} {lead}"
                return self._compliance.guard_output(
                    f"{lead}quick one to log — did this come up: {action.topic}"
                    if lead else f"Quick one to log — did this come up: {action.topic}")
            if action.intro:
                if action.category == "confirm":
                    return self._compliance.guard_output(
                        f"Looks like this visit was about {action.text or 'the product'}, correct?")
                return self._compliance.guard_output(
                    _PRODUCT_LINE if action.category == "product" else _IDENTITY_LINE)
            if action.agenda_item:
                return self._compliance.guard_output(action.agenda_item.phrased_question)
            return self._compliance.guard_output(_GREET_LINE)  # opener greet/ready-check

        if action.kind == "WRAP_UP":
            return self._compliance.guard_output(
                _WRAP_FINAL_LINE if action.final else _WRAP_UP_LINE)

        if action.kind == "RECAP":
            return self._compliance.guard_output(action.text or _ACK_LINE)

        if action.kind == "DEFER":
            return self._compliance.guard_output(_DEFER_LINE)

        if action.kind == "ACKNOWLEDGE":
            return self._compliance.guard_output(action.text or _ACK_LINE)

        if action.kind == "ACK_CONCERN":
            if action.recall and action.recall_text:
                return self._compliance.guard_output(
                    f"You raised that earlier — I've still got it logged: {action.recall_text}.")
            base = action.text or "that concern"
            return self._compliance.guard_output(f"I understand the concern — I've noted: {base}.")

        if action.kind == "AE_ACK":
            return self._compliance.guard_output(_AE_LINE)

        if action.kind == "DECLINE":
            return self._compliance.guard_output(
                "I can only help log the visit — shall we get back to it?"
            )

        if action.kind == "SURFACE":
            return self._compliance.guard_output(
                f"On a related note — {action.text} Any progress on that?"
            )

        if action.kind == "REDIRECT":
            q = action.agenda_item.phrased_question if action.agenda_item else ""
            return self._compliance.guard_output(
                ("Let's stay with the visit — " + q) if q else _ACK_LINE
            )

        # Fallback for unknown kinds — fail gracefully
        return self._compliance.guard_output(action.text or "")


@register("llm", Phraser)
class LLMPhraser(Phraser):
    """Phraser that calls a small LLM when the agenda item lacks a phrased question.

    Always passes the final text through compliance.guard_output.
    """

    _SYSTEM_PROMPT = (
        "You are a concise voice assistant helping a pharmaceutical sales rep "
        "log a visit with a healthcare professional (HCP). "
        "Your job: produce EXACTLY ONE natural, spoken-style sentence that "
        "asks the rep about the given topic. "
        "Ground the question only in the provided HCP context — do NOT make "
        "clinical claims, give medical advice, or state efficacy information. "
        "Keep it under 25 words."
    )

    def __init__(self, llm: LLMClient, compliance: ComplianceEngine) -> None:
        self._llm = llm
        self._compliance = compliance

    def phrase(self, action: BotAction, hcp_context: HCPContext) -> str:
        if action.kind == "DEFER":
            return self._compliance.guard_output(_DEFER_LINE)

        if action.kind == "WRAP_UP":
            return self._compliance.guard_output(_WRAP_UP_LINE)

        if action.kind == "ACKNOWLEDGE":
            return self._compliance.guard_output(action.text or _ACK_LINE)

        if action.kind != "ASK" or action.agenda_item is None:
            return self._compliance.guard_output(action.text or "")

        item = action.agenda_item

        # If already phrased, just guard and return.
        if item.phrased_question and item.phrased_question.strip():
            return self._compliance.guard_output(item.phrased_question)

        # Build a compact context summary for the prompt.
        hcp_name = hcp_context.hcp.name if hcp_context else "the HCP"
        specialty = hcp_context.hcp.specialty if hcp_context else ""
        context_str = f"HCP: {hcp_name}"
        if specialty:
            context_str += f" ({specialty})"
        if hcp_context and hcp_context.open_commitments:
            commitment_texts = [c.text for c in hcp_context.open_commitments[:2]]
            context_str += f". Open commitments: {'; '.join(commitment_texts)}"
        if hcp_context and hcp_context.open_objections:
            objection_texts = [o.text for o in hcp_context.open_objections[:2]]
            context_str += f". Open objections: {'; '.join(objection_texts)}"

        user_msg = (
            f"Context: {context_str}\n"
            f"Topic to ask about: {item.target_slot}\n"
            f"Rationale: {item.rationale or 'standard call-logging slot'}\n"
            f"Source facts: {'; '.join(item.source_facts) if item.source_facts else 'none'}\n"
            "Generate ONE spoken question for the rep to answer."
        )

        try:
            raw: str = self._llm.complete(
                system=self._SYSTEM_PROMPT,
                messages=[{"role": "user", "content": user_msg}],
            )
            if not isinstance(raw, str) or not raw.strip():
                raw = item.target_slot.replace("_", " ").capitalize() + "?"
        except Exception:
            # Fall back to slot name if LLM fails
            raw = item.target_slot.replace("_", " ").capitalize() + "?"

        return self._compliance.guard_output(raw)
