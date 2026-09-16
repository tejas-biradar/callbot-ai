"""Comprehension-based turn classification (LLM) — the PRIMARY understanding layer.

Regex/keyword tagging can't cover the open world (it misses "headaches", false-fires
on "side-effect profile", can't tell an access barrier from chit-chat). This classifier
uses the small model to judge, per turn, what the rep actually said. Regex stays as a
fail-open backstop only (for the safety record), never the precision layer.
"""

from __future__ import annotations

from callbot.interfaces import LLMClient, TurnClassifier
from callbot.models import TurnAnalysis
from callbot.registry import register


@register("noop", TurnClassifier)
class NoopTurnClassifier(TurnClassifier):
    """No classifier (offline/tests) — caller falls back to regex tagging."""

    def classify(self, utterance: str, recent: str = "") -> TurnAnalysis:
        return TurnAnalysis()


_SYSTEM = """\
Classify ONE rep utterance during post-visit call-logging. Judge by meaning. Return JSON.

INTERPRET IN CONTEXT: a short reply ("yes"/"no"/"none"/"not yet") means different things
depending on the ASSISTANT'S LAST LINE (last "bot:" turn). Read the reply as the ANSWER to
that line:
  - "no"/"none"/"not yet" ANSWERING a specific question (e.g. you asked "any barriers?" or
    "any insertions scheduled?") = provide_info (the answer is 'none' — captured), NOT decline_more.
  - "no"/"that's it" only when you asked an OPEN "anything else?" = decline_more.
  - "yes" CONFIRMING something you proposed (e.g. "was this about INLEXZO?") = affirm.
  - a question only makes sense relative to what's been logged.

intent — first that fits:
  question: asking YOU to recall/summarize/answer ("?", "summarize", "what did I log",
    "what about the insertion?", "when is X?").
  confusion: doesn't follow you ("not following", "what do you mean", "you lost me").
  correction: correcting/pushing back on what you just said.
  end_call: wants to end now ("wrap up", "we're done", "bye").
  decline_more: nothing more to add — ONLY when answering an open "anything else?".
  affirm: content-free yes/go-ahead/confirmation, no new info.
  off_domain: non-pharma chit-chat (traffic/weather/meals).
  provide_info: DEFAULT — giving visit content, INCLUDING answering your question with "none/no".
adverse_event: a PATIENT had a side effect/symptom (NOT an HCP merely discussing the profile).
objection: HCP pushback/hesitation OR an access/formulary/payer/prior-auth/340B/P&T/billing barrier.
fills: slots provided, subset of
  [products_discussed,samples,key_points,objections,commitments_next_steps,sentiment].
notes: short free-form facts not fitting a slot (eligible patient, demo request, scheduled
  procedure); [] if none.
in_domain: false only for off_domain. sentiment: positive|neutral|negative|mixed|unknown.
gate_answer: ONLY when the assistant's last line was a closed yes/no-style question (e.g.
  "any patient-level barriers?", "is the prescription in?", "is the insertion scheduled?",
  "how is treatment going?"), give the rep's ANSWER to it: "yes" | "no" | "ongoing" |
  "modified" | "discontinued". Judge by meaning, not wording: "she is keen to go ahead" to
  "any barriers?" = "no"; "PA is still pending" to "is access complete?" = "no"; "booked for
  Thursday" to "is it scheduled?" = "yes". Use "" when the last line was not such a question,
  or the reply does not answer it. This only advances the checklist - never a safety decision.
"""


@register("llm", TurnClassifier)
class LLMTurnClassifier(TurnClassifier):
    def __init__(self, llm: LLMClient) -> None:
        self._llm = llm

    def classify(self, utterance: str, recent: str = "") -> TurnAnalysis:
        user = (
            (f"Recent context:\n{recent}\n\n" if recent else "")
            + f'Rep just said: "{utterance}"\n\nReturn the JSON classification.'
        )
        try:
            return self._llm.complete(
                system=_SYSTEM,
                messages=[{"role": "user", "content": user}],
                response_model=TurnAnalysis,
            )
        except Exception:
            # On failure, return neutral analysis so the caller uses the regex backstop.
            return TurnAnalysis()
