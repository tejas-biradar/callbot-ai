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
  correction: correcting something — either pushing back on what YOU said, OR the rep
    REVISING something THEY said earlier ("wait no, he hasn't decided yet", "scratch that",
    "sorry, I got that wrong — the PA is still pending", "actually I meant the other one").
    It is ALSO a correction when the reply CONTRADICTS something the rep stated earlier in the
    context — e.g. they said access was sorted, and now say the prior auth is still pending.
    A correction is not an answer to your latest question even if it contains "no".
    Asking WHETHER they already said something ("did I mention the prior auth already?") is
    a question, not a correction - nothing is being taken back.
  end_call: wants to end now ("wrap up", "we're done", "bye") - INCLUDING declining the
    opening ready-check ("not at the moment", "not now", "can't right now", "later").
  decline_more: nothing more to add — ONLY when answering an open "anything else?".
  affirm: content-free yes/go-ahead/confirmation, no new info.
  off_domain: anything that is not about the visit — remarks about the rep's own day
    (traffic, parking, weather, meals, coffee, their car) or requests for unrelated help
    (bookings, errands). An aside like "sorry, my coffee just went everywhere" is off_domain
    even mid-debrief. NEVER off_domain: saying WHERE they were or WHO they saw — "back from
    Fulton's", "out of his office now", "heading back from the Uro Group, quick one" — that
    is the rep starting the visit report (provide_info), however short or casual.
  provide_info: DEFAULT — giving visit content, INCLUDING answering your question with "none/no".
adverse_event: a PATIENT had a side effect/symptom (NOT an HCP merely discussing the profile).
objection: HCP pushback/hesitation OR an access/formulary/payer/prior-auth/340B/P&T/billing barrier.
fills: slots provided, subset of
  [products_discussed,samples,key_points,objections,commitments_next_steps,sentiment].
notes: short free-form facts not fitting a slot (eligible patient, demo request, scheduled
  procedure); [] if none.
in_domain: false only for off_domain.
revises_earlier: true ONLY when the rep takes back, corrects or CONTRADICTS something THEY
  said EARLIER in this call — "wait no, he hasn't decided yet" after saying he had; "hang on, the
  prior auth is still pending" after saying access was sorted; "scratch that". false for a
  normal answer, even one that starts with "no" or "actually" ("actually no issues at all" to a
  question about barriers is a normal answer). When true, gate_answer must be "".
revised_answer: ONLY when revises_earlier is true and the correction itself states the NEW
  answer to that earlier question — "wait no, he hasn't decided yet" revising "has he decided?"
  = "no". Use the answer options given for the earlier question. "" if it doesn't say.
ahead_answers: ONLY when the context lists questions "coming up LATER": "id=answer | quote" for
  each one this reply ALREADY answers — the answer is required ("g_x=yes | he's going ahead";
  open questions: "c_y=answered | ..."), the quote is ONLY the words answering that question.
  An open question ("what's holding it up?") is answered only by saying WHAT it is — "he
  hasn't written the script yet" answers "is the script in?" but not what is holding it up — "there's a patient and he's going ahead" answers both "is
  there a patient?" and "has he decided?". Test: would the rep say "I just told you" if asked
  it next? Never deduce one answer from another ("he's going ahead" says nothing about patient
  barriers; naming a barrier says nothing about whether it's resolved). Each thing the rep
  says answers ONE question: words that answer the question just asked are not also the answer
  to a later one. [] if none, or if no such list is given.
gate_answer: ONLY when the assistant's last line was a closed yes/no-style question (e.g.
  "any patient-level barriers?", "is the prescription in?", "is the insertion scheduled?",
  "how is treatment going?"), give the rep's ANSWER to it: "yes" | "no" | "ongoing" |
  "modified" | "discontinued". Judge by meaning, not wording: "she is keen to go ahead" to
  "any barriers?" = "no"; "PA is still pending" to "is access complete?" = "no"; "booked for
  Thursday" to "is it scheduled?" = "yes". Use "" when the last line was not such a question,
  or the reply does not answer it — a reply about a LATER question is not an answer to this
  one: "access is sorted" to "anything on the patient side?" = "" (put it in ahead_answers).
  This only advances the checklist - never a safety decision.
signal: ONLY when the context lists state changes the rep may state ("If the rep PLAINLY
  states one of these"): the one they plainly stated, e.g. that the HCP already has patients
  on treatment. "" otherwise, and "" for anything merely implied.
gate_quote: when gate_answer is set, ONLY the words of the reply that answer the question you
  asked — not words that answer something else: "Yep, and she had it done Monday" to "is it
  booked?" -> "Yep". "" otherwise.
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
