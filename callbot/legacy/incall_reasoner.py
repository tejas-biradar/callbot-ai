"""In-call background reasoning (§4a) — the comprehension layer.

Runs between turns (hidden behind speech latency), reasons over the live
conversation + what's available (agenda, barriers/insights, commitments), and
PROPOSES the next move (surface a barrier now / ask a specific item / wrap).
The fast path consumes the proposal as a hint and validates it (propose/dispose),
so a stale or wrong proposal can never break the call — the deterministic policy
is always the floor.

This is where timing/salience judgement lives — the thing a similarity matcher
or keyword surfacer fundamentally cannot do.
"""

from __future__ import annotations

from callbot.interfaces import InCallReasoner, LLMClient
from callbot.models import CallSession, HCPContext, ReasoningProposal
from callbot.registry import register


@register("noop", InCallReasoner)
class NoopInCallReasoner(InCallReasoner):
    """Disabled reasoner — proposes nothing (deterministic fast path only)."""

    def propose(self, session: CallSession, hcp_context: HCPContext) -> ReasoningProposal:
        return ReasoningProposal()


_SYSTEM = """\
You reason BETWEEN turns of a sales-rep call-logging conversation, deciding what
the assistant should do on the NEXT turn. You see the conversation so far and
what is available.

OVERRIDING RULE: your move MUST engage what the rep JUST said. Only raise a
barrier/insight or pick an agenda item that is directly relevant to the rep's
most recent utterance. Do NOT pivot to unrelated operational topics (onboarding,
order sets, OCE sessions, etc.) when the rep raised something else. If nothing
available is relevant to what the rep just said, leave everything false/null.

Then choose the single most useful, in-context next move:

- If a not-yet-raised account barrier/insight is clearly relevant to where the
  conversation is RIGHT NOW and worth raising, set surface=true and surface_fact
  to the EXACT verbatim text of that barrier/insight from the list below (copy it
  character-for-character; do not paraphrase or wrap it in a question).
- Else if a specific uncovered agenda item should be asked next, set next_item_id.
- Else if everything important is captured, set wrap=true.
- Otherwise leave everything false/null (just listen).

Judge timing and salience: do NOT raise something irrelevant to the current
thread just because it's important. Prefer to follow the rep.

SEPARATELY, you are given an OPEN PRODUCT CHECKLIST — debrief topics still to cover
for this visit's product. Using COMMON SENSE, decide which of those topics are now
GENUINELY covered by the conversation, and set covered_topics to the EXACT verbatim
text of each covered checklist item (copy it character-for-character from the list).
IMPORTANT: a topic can legitimately remain OPEN even if it was touched once — e.g.
insertion scheduling already given for patient #1 may still be open for patient #2.
Only mark a topic covered when there's nothing meaningful left to capture on it.

Output ONLY JSON.
"""


@register("llm", InCallReasoner)
class LLMInCallReasoner(InCallReasoner):
    def __init__(self, llm: LLMClient) -> None:
        self._llm = llm

    def propose(self, session: CallSession, hcp_context: HCPContext) -> ReasoningProposal:
        recent = "\n".join(
            f"{t.speaker}: {t.text}" for t in session.transcript[-8:]
        )
        uncovered = [
            f"  id={a.id} slot={a.target_slot} q={a.phrased_question!r}"
            for a in session.agenda if a.id not in session.covered_agenda_ids
        ]
        from callbot.models import fact_id

        barriers = [
            b for b in hcp_context.account_barriers
            if fact_id(b) not in session.raised_context_ids
        ]
        insights = [
            i for i in hcp_context.account_insights
            if fact_id(i) not in session.raised_context_ids
        ]
        commitments = [c.text for c in hcp_context.open_commitments]
        checklist = list(getattr(session, "followup_queue", []) or [])

        user = (
            f"Conversation so far:\n{recent or '(none yet)'}\n\n"
            f"Uncovered agenda items:\n" + ("\n".join(uncovered) or "  (none)") + "\n\n"
            f"Open product checklist (debrief topics):\n"
            + ("\n".join(f"  - {t}" for t in checklist) or "  (none)") + "\n\n"
            f"Not-yet-raised barriers: {barriers or 'none'}\n"
            f"Not-yet-raised insights: {insights or 'none'}\n"
            f"Open commitments: {commitments or 'none'}\n"
            f"All required slots filled: {session.slot_state.all_required_filled()}\n\n"
            "Return JSON: {surface, surface_fact, next_item_id, wrap, covered_topics, rationale}."
        )
        try:
            prop = self._llm.complete(
                system=_SYSTEM,
                messages=[{"role": "user", "content": user}],
                response_model=ReasoningProposal,
            )
        except Exception:
            return ReasoningProposal()  # background failure must never break the call

        # Snap surface_fact to a known not-yet-raised fact (verbatim), so the fast
        # path's dedup (fact_id / source_facts) lines up even if the model
        # paraphrased or wrapped it in a question.
        if prop.surface and prop.surface_fact:
            known = barriers + insights
            sf = prop.surface_fact.strip().lower()
            match = next((k for k in known if k.strip().lower() == sf), None)
            if match is None:
                match = next(
                    (k for k in known
                     if k.strip().lower() in sf or sf in k.strip().lower()),
                    None,
                )
            if match is not None:
                prop = prop.model_copy(update={"surface_fact": match})
        return prop
