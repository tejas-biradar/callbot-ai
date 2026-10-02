"""Agenda generator implementations — slow path (§8.6, §9.1)."""

from __future__ import annotations

import uuid
from typing import Optional

from callbot.interfaces import AgendaGenerator, LLMClient
from callbot.models import AgendaItem, HCPContext
from callbot.registry import register


# ---------------------------------------------------------------------------
# Template (cold-start) generator
# ---------------------------------------------------------------------------

_TEMPLATE_SLOTS: list[tuple[str, str, float]] = [
    # (target_slot, phrased_question_template, priority)
    (
        "products_discussed",
        "Which products would you like to focus on during today's visit?",
        0.6,
    ),
    (
        "samples",
        "Would you like to receive any samples today, and if so which ones?",
        0.5,
    ),
    (
        "key_points",
        "What were the main topics or takeaways you found most relevant from our last interaction?",
        0.4,
    ),
    (
        "objections",
        "Are there any concerns or questions about our products you would like to address?",
        0.7,
    ),
    (
        "commitments_next_steps",
        "Are there any follow-up actions or next steps we should plan for after today's visit?",
        0.55,
    ),
]


@register("template", AgendaGenerator)
class TemplateAgendaGenerator(AgendaGenerator):
    """Deterministic cold-start generator — no LLM, segment-appropriate questions."""

    def generate(self, hcp_context: HCPContext) -> list[AgendaItem]:
        hcp_id = hcp_context.hcp.id
        segment = hcp_context.segment or hcp_context.hcp.segment or "general"

        items: list[AgendaItem] = []

        # Account-grounded items first: even with no call history, account
        # barriers/insights (pulled in via the graph) give specific, non-generic
        # questions. These are NOT cold_start — they cite real account facts.
        for b in hcp_context.account_barriers:
            items.append(AgendaItem(
                id=str(uuid.uuid4()), hcp_id=hcp_id, target_slot="objections",
                phrased_question=(
                    "Last time the account had an access barrier — "
                    f"\"{b}\" — were you able to make any progress on it?"
                ),
                rationale="Grounded in a known account access barrier.",
                priority=0.85, source_facts=[b], cold_start=False,
            ))
        for ins in hcp_context.account_insights:
            items.append(AgendaItem(
                id=str(uuid.uuid4()), hcp_id=hcp_id, target_slot="key_points",
                phrased_question=(
                    f"Given that this account is noted for \"{ins}\", "
                    "did anything come up on that today?"
                ),
                rationale="Grounded in a known account insight/opportunity.",
                priority=0.75, source_facts=[ins], cold_start=False,
            ))

        for target_slot, question, priority in _TEMPLATE_SLOTS:
            items.append(
                AgendaItem(
                    id=str(uuid.uuid4()),
                    hcp_id=hcp_id,
                    target_slot=target_slot,
                    phrased_question=question,
                    rationale=f"Standard {segment} segment template question.",
                    priority=priority,
                    source_facts=[],
                    cold_start=True,
                )
            )
        # Return sorted by priority descending
        items.sort(key=lambda x: x.priority, reverse=True)
        return items


# ---------------------------------------------------------------------------
# LLM-powered generator
# ---------------------------------------------------------------------------

_SYSTEM_PROMPT = """\
You are a pharmaceutical sales assistant that generates visit agendas for reps.

Rules:
1. Every agenda item MUST be grounded in the supplied HCP facts; cite source_facts.
2. Never invent history or make medical advice or product efficacy claims.
3. Prefer unresolved threads: open commitments, open objections, account access
   barriers, account insights/opportunities, and product coverage gaps.
4. If context is thin, emit generic segment-appropriate questions and mark cold_start=true.
5. Rank items by priority (0.0–1.0, higher = ask first).
6. Output ONLY a JSON array of AgendaItem objects. No prose, no code fences.
"""


def _serialize_context(hcp_context: HCPContext) -> str:
    """Convert HCPContext to a compact text for the LLM prompt."""
    lines: list[str] = []
    hcp = hcp_context.hcp
    lines.append(f"HCP: {hcp.name} (id={hcp.id}, specialty={hcp.specialty}, "
                 f"tier={hcp.tier}, segment={hcp.segment})")

    if hcp_context.open_commitments:
        lines.append("Open commitments:")
        for c in hcp_context.open_commitments:
            lines.append(f"  - {c.text}")

    if hcp_context.open_objections:
        lines.append("Open objections:")
        for o in hcp_context.open_objections:
            lines.append(f"  - {o.text}")

    if hcp_context.products_discussed:
        lines.append(f"Products discussed previously: {', '.join(hcp_context.products_discussed)}")

    if hcp_context.products_carried:
        lines.append(f"Products carried by rep: {', '.join(hcp_context.products_carried)}")

    if hcp_context.account_barriers:
        lines.append("Account access barriers:")
        for b in hcp_context.account_barriers:
            lines.append(f"  - {b}")

    if hcp_context.account_insights:
        lines.append("Account insights / opportunities:")
        for ins in hcp_context.account_insights:
            lines.append(f"  - {ins}")

    if hcp_context.interactions:
        lines.append(f"Recent interactions ({len(hcp_context.interactions)}):")
        for ix in hcp_context.interactions[-3:]:  # last 3 only
            lines.append(
                f"  - date={ix.date}, key_points={ix.key_points!r}, "
                f"sentiment={ix.sentiment}, "
                f"commitments={ix.commitments}, objections={ix.objections}"
            )

    segment = hcp_context.segment or hcp.segment or "general"
    lines.append(f"Segment: {segment}")

    return "\n".join(lines)


@register("llm", AgendaGenerator)
class LLMAgendaGenerator(AgendaGenerator):
    """LLM-powered agenda generator with template fallback for thin history."""

    def __init__(
        self,
        llm: LLMClient,
        fallback: Optional[AgendaGenerator] = None,
        min_history: int = 1,
    ) -> None:
        self._llm = llm
        self._fallback = fallback or TemplateAgendaGenerator()
        self._min_history = min_history

    def generate(self, hcp_context: HCPContext) -> list[AgendaItem]:
        # Check if we have enough history to generate a grounded agenda
        has_history = (
            len(hcp_context.interactions) >= self._min_history
            or bool(hcp_context.open_commitments)
            or bool(hcp_context.open_objections)
            or bool(hcp_context.account_barriers)
            or bool(hcp_context.account_insights)
        )

        if not has_history:
            return self._fallback.generate(hcp_context)

        hcp_id = hcp_context.hcp.id
        context_text = _serialize_context(hcp_context)

        messages = [
            {
                "role": "user",
                "content": (
                    "Generate a ranked agenda for the next visit with this HCP.\n\n"
                    f"HCP Context:\n{context_text}\n\n"
                    "Return a JSON array of AgendaItem objects with fields: "
                    "id, hcp_id, target_slot, phrased_question, rationale, "
                    "priority, source_facts, cold_start."
                ),
            }
        ]

        from callbot.models import AgendaItem as AgendaItemModel  # avoid circular at module level

        items: list[AgendaItem] = self._llm.complete(
            system=_SYSTEM_PROMPT,
            messages=messages,
            response_model=list[AgendaItemModel],
        )

        # Ensure hcp_id is set and cold_start is False on all items
        result: list[AgendaItem] = []
        for item in items:
            result.append(item.model_copy(update={"hcp_id": hcp_id, "cold_start": False}))

        # Sort by priority descending
        result.sort(key=lambda x: x.priority, reverse=True)
        return result
