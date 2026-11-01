"""Reading one rep reply - the only place a model is used on the turn path.

Not one large prompt: a few SMALL readings, each scoped to one job and each generated from the
debrief tree. Adding or rewording a node cannot disturb how another node's reply is read,
because they never share a prompt - which is what makes "extend the tree" the same thing as
"extend the behaviour".

  events     every reply     did the rep just raise something that must be followed up?
  move       every reply     what did the reply DO: answer, say more, correct, ask, drift, stop?
  placement  the opener, or any reply that says something new about patients
  outcome    a node that has outcomes      which of THIS NODE'S outcomes did the reply state?
  identity   the who-did-you-see questions
  route      a reply that says more than was asked: which OTHER tree topics does it speak to?
  reflect    one short clause restating what the rep said - the only generated speech, never a
             question and never a new fact

The model never chooses the next question and never writes one.
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional, Type

from pydantic import BaseModel

from callbot.core.record import (MATCH_VERDICTS, AnswersReading, FaithReading, HeardReading, MatchReading, NothingLeftReading, PremiseReading, RulesOutReading, StatedReading, EventsReading, Filed, IdentityReading, MoveReading, OutcomeReading,
                                    PlacementReading, RouteReading, SaidFact, SaidReading, TurnReading, VisitRecord)
from callbot.core.tree import DebriefTree, Node

_CONTEXT = ("You read ONE reply from a pharmaceutical sales rep who is logging a visit to a urologist "
            "about INLEXZO (a bladder-cancer therapy used after BCG failure). ")
_IDENTITY_INTAKE = ("id_who", "id_name", "id_spell_last", "id_city_state", "other_hcps_names")
_WORD = re.compile(r"[a-z0-9]+")


# ---- the reading log (docs/postcall/SLM_PLAN.md 6.1, Phase 0): every reading with its FULL input, for training in-house models.
# Off unless `Comprehender.log_path` is set (by `postcall/tools/reading_replay`, never by the service: the log holds rep speech and
# needs redaction before it can be used on production calls - SLM_PLAN section 10). Logging never changes a reading.
LOG_CONTEXT: contextvars.ContextVar[dict] = contextvars.ContextVar("reading_log_context", default={})
_LOG_LOCK = threading.Lock()
_TL = threading.local()                  # per thread: did the model call just made fail?


class _CtxPool(ThreadPoolExecutor):
    """A pool whose work runs in its submitter's context, so a logged reading knows which call and turn it belongs to."""

    def submit(self, fn, /, *args, **kwargs):
        return super().submit(contextvars.copy_context().run, fn, *args, **kwargs)


FAILURES = {"n": 0, "first": "", "calls": 0}   # process-wide: model calls that raised (quota, network, bad JSON) / all calls
_FAIL_LOCK = threading.Lock()


def _failed(exc: Exception) -> None:
    with _FAIL_LOCK:
        FAILURES["n"] += 1
        FAILURES["first"] = FAILURES["first"] or f"{type(exc).__name__}: {str(exc)[:200]}"


def failure_report() -> str:
    """Empty when every model call was answered. Otherwise the line a gate must print next to its number: a failed
    call reads as an empty reply, which looks like a (wrong) measurement, not like an error. A couple of timeouts in
    thousands of calls make a number approximate; more than that (an exhausted balance) makes it meaningless."""
    if not FAILURES["n"]:
        return ""
    n, total = FAILURES["n"], max(FAILURES["calls"], FAILURES["n"])
    if n / total < 0.005:
        return (f"\n*** {n} of {total} model calls failed and were read as empty ({FAILURES['first'][:120]}). "
                "The numbers are approximate - re-run before a decision that depends on a point or two. ***\n")
    return (f"\n*** INVALID RUN: {n} of {total} model calls FAILED and were read as empty ({FAILURES['first'][:160]}). "
            "The numbers are not a measurement. ***\n")


ANSWERS_SYSTEM = (
    "A note-taking assistant asked a sales rep a question. outcome = \"ANSWERED\" if the reply gives what the "
    "question asks for - a short answer, 'no', 'none', 'not yet' or 'I don't know' all count, and so does an "
    "answer that adds detail. outcome = \"OTHER_SUBJECT\" only if the reply is about something else entirely. "
    "The reply's own yes or no is NOT your outcome. Return JSON.")


# The check that lets a volunteered answer SKIP a question - the one place the bot can silently lose a question.
# Sized by `postcall/tools/filing_eval` on its REAL input (what routing proposes while replaying the domain scripts; only ~15%
# of those candidates truly answer their question, the rest merely share its vocabulary):
#   the earlier wording (chosen on 12 hand cases)   wrong skip  9.6%   wrong re-ask 41.9%
#   this one (subject given, 'what are the words about' first, contrast examples)   1.1% / 23.3% on dev x3,
#   4.5% / 20.8% on 300 held-out scripts (several of those 'wrong skips' are strict reference labels).
#   One more contrast example ('ONE patient's status is not a patient profile') RAISED wrong skips to 3.6%: measure every edit.
# Labels are never yes/no (they echo the rep's own "no support is needed"), and label NAMES matter: with
# ALREADY_ANSWERED / NOT_ANSWERED the model answered NOT_ANSWERED 8/8 on an obvious case.
SECOND_LOOK_SYSTEM = (
    "A note-taking assistant is about to ask a sales rep a question. Earlier in the call the rep said the words below. "
    "First state in a few words what the rep's words are about. Then decide.\n"
    "outcome = \"TOLD_US\" only if the words contain the specific information the question asks for, so that asking it now "
    "would make the rep say 'I just told you'. 'None', 'nothing' and 'no ... needed' ARE that information when the question "
    "asks whether there is any.\n"
    "outcome = \"NOT_TOLD\" if the words only share the question's subject or vocabulary without giving what it asks for. "
    "A patient's BCG status is not the doctor's usual next step. A patient count is not a patient profile. 'Being worked "
    "through scheduling' is not a barrier. 'No new patients right now' is not the barrier to using the product.\n"
    "The rep's own yes or no is NOT your outcome. Return JSON.")


def strip_bridge(question: str) -> str:
    """The tree question inside a spoken line ('Noted - ... Coming back to my question - <question>')."""
    return re.split(r"(?:my question|earlier question) - ", question)[-1].strip()


def _lines(items: dict[str, str]) -> str:
    return "\n".join(f"  {k}: {v}" for k, v in items.items())


def _in_reply(quote: str, reply: str) -> bool:
    """The quoted words really are the rep's (order kept, punctuation ignored)."""
    q, r = _WORD.findall((quote or "").lower()), _WORD.findall((reply or "").lower())
    return bool(q) and any(r[i:i + len(q)] == q for i in range(len(r) - len(q) + 1))


def _without(reply: str, quote: str) -> str:
    """The reply with a quote a reading PROVED from it cut out (the same word match as `_in_reply`) - what is left is what
    the rep said besides. The reply unchanged when the quote is not in it."""
    q = _WORD.findall((quote or "").lower())
    toks = list(re.finditer(r"[A-Za-z0-9]+", reply or ""))
    words = [m.group(0).lower() for m in toks]
    for i in range(len(words) - len(q) + 1):
        if q and words[i:i + len(q)] == q:
            rest = f"{reply[:toks[i].start()]} {reply[toks[i + len(q) - 1].end():]}"
            return re.sub(r"^[\s,.;:!?\-–—]+|[\s,;:\-–—]+$", "", re.sub(r"\s+", " ", rest)).strip()
    return reply


# The restatement is spliced into the domain's own line ('You mentioned {heard}.'), so it must be the CLAUSE alone. A
# restatement that attributes for itself gives 'You mentioned you said the 2nd patient ...'. We REJECT such a restatement -
# we never repair it: a list of openers can only ever catch the wordings it lists, and 'as you noted' or 'from what you
# shared' would be spliced in just the same. Rejecting costs one say-back; repairing produces a sentence nobody wrote.
_ATTRIBUTION = re.compile(r"^\W*(you\b|as you\b|per your\b|from what you\b|the rep\b|they (said|mentioned|told)\b|understood\b|noted\b|got it\b|thanks\b|okay\b)", re.I)


def _attributes(text: str) -> bool:
    """Does the bot's own restatement carry its own lead-in? (Checked on generated text, never on the rep's words.)"""
    return bool(_ATTRIBUTION.match(text or ""))


def _all_in(quote: str, said: str) -> bool:
    """Every SENTENCE of a quote really is in the rep's own words. Per sentence, because a quote may gather passages from
    different replies - joined with ' ... ' or simply with a full stop. Wanting them side by side threw a CORRECT reading
    away, and 'has an insertion been scheduled yet?' was asked as if nothing had been heard."""
    parts = [p for p in re.split(r"\.\.\.|\u2026|\s/\s|\n|(?<=[.!?;])\s+", quote or "") if _WORD.findall(p)]
    return bool(parts) and all(_in_reply(p, said) for p in parts)


HEARD_SYSTEM = (
    "A note-taking assistant debriefs a pharmaceutical sales rep by voice after a visit to a urologist about the bladder-cancer "
    "product INLEXZO. You get the conversation so far and ONE question the assistant may ask next, with what that question asks "
    "for.\nCopy into rep_words the rep's own words, from ANYWHERE in the conversation, that SPEAK TO what this question asks for: "
    "words that give the information, words that give part of it, or the rep saying about this very subject that it did not come "
    "up, that there is none, or that they do not know. Copy exactly; join separate passages with ' ... '. A short reply ('no', "
    "'not at the moment', 'yes') speaks ONLY to the question it was the answer to. rep_words is '' when the rep has not spoken to "
    "this question at all - words that merely share its subject, without giving what is asked for, do not count.\n"
    "Then restated: what the assistant says back TO THE REP right after the words 'You mentioned' - ONE short clause of at most 14 "
    "words that starts in lower case ('the office is rechecking coverage', 'nothing is on the calendar yet', 'you are not sure of "
    "the date', 'that did not come up'). Say 'you' for the rep, 'the doctor', 'the office', 'a patient' for everyone else - NEVER a "
    "person's name. It restates rep_words and NOTHING else: keep the rep's uncertainty, add nothing. '' when rep_words is ''.\n"
    "Then still_missing: the specific information the question asks for that rep_words do NOT give - name it ('which access "
    "step exactly', 'the site'). '' when rep_words leave nothing to ask.\n"
    "Then gives:\n"
    "  NOTHING - rep_words is ''.\n"
    "  PART    - still_missing names something.\n"
    "  ALL     - still_missing is '': everything asked for is there, or the rep said this subject did not come up / there is "
    "none / they do not know (asking again would get the same reply).\nReturn JSON.")

PREMISE_SYSTEM = (
    "A note-taking assistant debriefs a pharmaceutical sales rep by voice after a visit to a urologist about the bladder-cancer "
    "product INLEXZO. You get the conversation so far and ONE question the assistant may ask next, with what that question "
    "PRESUMES about the visit.\nFirst copy into confirming_words the rep's own words that CONFIRM what is presumed, or speak of it "
    "as something real ('the main issue is coverage' confirms an access issue; 'they want to schedule once approval comes' "
    "confirms an insertion is intended). '' when there are none.\n"
    "Then copy into ruling_words the rep's own words that say the presumed thing is NOT the case: it will not happen, it was called "
    "off, the patient was screened out, the doctor decided against it, or it has not been decided whether it will happen at all "
    "('waiting on the cystoscopy before deciding on any further treatment'). A thing that is intended but has no date yet is NOT "
    "ruled out. '' when there are none.\n"
    "Then premise: RULED_OUT only when ruling_words is not '' AND confirming_words is ''; STANDS otherwise.\n"
    "Then restated: what the assistant says back TO THE REP right after the word 'Understood -': ONE short clause of at most 14 "
    "words that starts in lower case ('nothing will be scheduled for now', 'that patient was screened out'). 'you' for the rep, "
    "'the doctor', 'the office', 'a patient' for everyone else, never a name; only what ruling_words say. '' when ruling_words "
    "is ''. Return JSON.")

NOTHING_LEFT_SYSTEM = (
    "A note-taking assistant debriefs a pharmaceutical sales rep after a visit to a urologist. It is about to SKIP a "
    "question because of what the rep already said. Skipping loses information, so check it - but asking a rep something "
    "they have already dealt with is what makes an assistant sound deaf.\n"
    "You get what the question asks for and the rep's own words. First write would_say: what the rep would say if the "
    "assistant asked that question NOW, having already said those words. Then verdict:\n"
    "  NOTHING_NEW  - the rep would only repeat themselves. That includes the rep having said, about this very subject, "
    "that it did not come up, that there is none, that nothing is needed, or that they do not know: asking again gets the "
    "same reply, and the answer is already on record.\n"
    "  SOMETHING_NEW - the rep could give something specific that those words do not contain. Words that merely share the "
    "subject contain nothing: a patient count is not the status of the next patients, 'still confirming timing' is a "
    "status and not a barrier, and a short reply to ANOTHER question ('not at the moment') says nothing about this one."
    "\nReturn JSON.")

RULES_OUT_SYSTEM = (
    "A note-taking assistant is about to DROP a question because of something the sales rep said. Dropping a question loses "
    "information, so check it. You get what the question presumes and the rep's words. First write says_about_it: what those "
    "words say about the presumed thing, in a few words. Then verdict:\n"
    "  NOT_THE_CASE   - the words say the presumed thing is not so: it will not happen, was called off, was screened out, was "
    "decided against, or it is not decided whether it will happen at all.\n"
    "  STILL_POSSIBLE - the words confirm it, leave it open, or only say it has no date yet or is waiting on a step.\n"
    "Return JSON.")

# does a rep's text RAISE a barrier: the write-back's check (`states_barrier`) and the sweep's second look
# (`_raises_challenge`) - the same words, so they share one cached reading
STATES_BARRIER_SYSTEM = (
    "A sales rep answered a question about barriers or challenges. outcome = \"BARRIER\" if their words "
    "name any barrier, delay, concern or open issue. outcome = \"NOTHING_RAISED\" if they say there is "
    "none, or nothing new. Return JSON.")


def cache_file(cache_path: Optional[str], llm) -> Optional[Path]:
    """One cache file PER READER MODEL (`readings.<model>.jsonl`). A reading belongs to the model that made it: with one
    shared file, switching CLASSIFIER_PROVIDER in `.env` replayed the previous model's cached readings and every gate
    reported the OLD model's numbers under the new model's name."""
    if not cache_path:
        return None
    path = Path(cache_path)
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", str(getattr(llm, "model_id", "") or "model"))
    return path.with_name(f"{path.stem}.{slug}{path.suffix}")


class Comprehender:
    log_path: Optional[str] = None       # set by postcall/tools/reading_replay only; see LOG_CONTEXT above
    """Scoped readings with the CLASSIFIER-role model, cached on disk by prompt AND by reader model - replaying the
    domain scripts again costs nothing unless the tree text that built the prompt, or the model, changed."""

    def __init__(self, llm, tree: DebriefTree, cache_path: Optional[str] = ".debrief_cache/readings.jsonl",
                 speaker=None, guard=None, memory=None, context: Optional[str] = None) -> None:
        self._llm, self._speaker, self.tree = llm, speaker or llm, tree
        # who is talking and why, said first in every reading of ONE reply. The pre-call prep (`callbot/precall/`) passes its
        # own ('preparing for a visit'); the default is the debrief's, so its prompts - and its cache keys - are unchanged
        self._context = context or _CONTEXT
        self._memory = memory or llm   # the model that reads the CONVERSATION per question - the crux, sized on its own
        self._guard = guard            # the compliance output guard: text -> text with claim sentences removed
        self._lock = threading.Lock()
        self._cache: dict[str, dict] = {}
        self._inflight: dict[str, threading.Event] = {}        # a reading being made right now: a second asker joins it
        self._path = cache_file(cache_path, llm)
        if self._path and self._path.exists():
            for line in self._path.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                    self._cache[row["k"]] = row["v"]
                except Exception:
                    continue
        self.calls = self.hits = 0
        self._pool = _CtxPool(max_workers=32)                   # the readings of one reply run side by side
        # a guess made ahead (`hear_ahead`) WAITS on readings in `_pool`, so it gets workers of its own: in `_pool`, enough
        # guesses at once (one server, every call's turns) held every worker waiting on readings that could never start -
        # and `decide`, joining them, waited forever. Queued here, a guess only starts later; `decide` never waits on it.
        self._ahead = _CtxPool(max_workers=8)

        self._events_system = (
            self._context + "Report ONLY whether the reply does one of these things. Usually it does none.\n"
            + _lines({e.id: e.means for e in tree.events.values() if e.read_by == "events"})
            + "\nFor patient_identifier also copy the identifying words into identifier_quote; if you cannot "
            "point at such words, it is not one.\nUse only the ids above. Return JSON.")
        self._move_system = (
            self._context + "Say what the reply DOES in the conversation - one id:\n" + _lines(tree.moves)
            + "\nalso_says_more: the reply answers the question AND adds other information about the visit.\n"
            "about_patients: the reply brings up a patient, or group of patients, that was NOT mentioned before "
            "in this call ('oh, and there is another patient they are evaluating'). More detail about a "
            "patient already being discussed is NOT this.\n"
            "`answers` means the reply addresses WHAT THE QUESTION WAS ABOUT - a short or negative answer, or "
            "'I don't know', still does. Information about something else, however relevant to the visit, is "
            "`more_info`. Return JSON.")
        self._placement_system = (
            self._context + "The rep is describing this HCP's patients. Place them on the treatment pathway.\n"
            "cases: one entry per patient, or per group of patients in the same state - who (a few of the "
            "rep's words), count when stated, and phase:\n" + _lines(tree.case_phases())
            + "\n  Eligibility decides between U and B: a patient described as BCG-unresponsive, post BCG "
            "failure or after BCG failure IS eligible - B (or later), even when the rep calls them "
            "'possible' or says something is 'under review'. A patient 'identified' for INLEXZO is B. One "
            "being scheduled, ready to go or decided is C. One who has started, is active or on treatment "
            "is M. U is ONE SPECIFIC additional patient 'being evaluated', or one still on BCG, about whom "
            "nothing says they are BCG-unresponsive yet.\nflags - ids that hold:\n" + _lines(tree.flags)
            + "\n  Vague possible or future patients are the `prospects` flag, never a case.\n"
            "identified / started: a count ONLY when the rep states one - first copy their exact words into "
            "identified_quote / started_quote, then the number. If the rep corrects a number, the corrected one. Adding up "
            "the patients they describe is NOT a stated count: leave the words empty and the number null.\n"
            # ONE short line, placed with the count rule: a longer version ('identified counts patients lined up for INLEXZO who
            # have not started ...') placed 'one or two patients in mind, not ready yet' as ELIGIBLE 4/4 on gpt-5.4-mini
            "A count of patients already ON INLEXZO ('2 INLEXZO patients', 'three active patients') is `started`, never `identified`.\n"
            "count_retracted: true when the rep says a count given earlier was WRONG without giving a new number.\n"
            "Report only what the reply says. Return JSON.")
        self._identity_system = (
            self._context + "Copy who they met: hcp_name, last_name, account, location - exactly as said, \"\" when absent. When the "
            "rep SPELLS a name letter by letter, write the name those letters make ('s-h-a-h' -> Shah). "
            "other_names = every OTHER physician the rep names besides the one visited. "
            "has_first_and_last_name is true only when BOTH a first and a last name of a person are given "
            "(\"Dr. Lawrence Kim\", \"Michael Patel\"); an account or a city alone is not a name. Return JSON.")
        self._heard_system = HEARD_SYSTEM
        self._premise_system = PREMISE_SYSTEM
        self.second_look_system = SECOND_LOOK_SYSTEM
        self.answers_system = ANSWERS_SYSTEM          # swappable: sized by postcall/tools/answers_eval
        self._reflect_system = (
            "A sales rep just told a note-taking assistant something about a visit. Write the assistant's "
            "acknowledgement: ONE short clause (at most 14 words) that restates the rep's point in plain "
            "words, starting with 'Noted - '. No question. No advice. No new fact. No medical claim. NEVER "
            "include any person's name - say 'the doctor', 'a patient', 'the practice'.")

    # ---- plumbing ----
    def _call(self, system: str, user: str, model: Type[BaseModel], llm=None) -> BaseModel:
        if not self.log_path:
            return self._read(system, user, model, llm)
        caller = sys._getframe(1).f_code.co_name
        _TL.failed = False
        out = self._read(system, user, model, llm)
        self._log({"kind": "reading", "task": caller if caller not in ("run", "_call") else model.__name__,
                   "schema": model.__name__, "system": system, "user": user, "output": out.model_dump(),
                   "model": getattr(llm or self._llm, "model_id", "?"), "failed": bool(getattr(_TL, "failed", False))})
        return out

    def _log(self, row: dict) -> None:
        row = {**LOG_CONTEXT.get(), **row, "at": time.time()}
        with _LOG_LOCK:
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    def _read(self, system: str, user: str, model: Type[BaseModel], llm=None) -> BaseModel:
        llm = llm or self._llm
        # a reading belongs to the model that made it: another model's reading never answers from this cache
        who = "" if llm is self._llm else f"{getattr(llm, 'model_id', 'other')}\n"
        key = hashlib.sha1((who + model.__name__ + "\n" + system + "\n" + user).encode("utf-8")).hexdigest()
        with self._lock:
            hit = self._cache.get(key)
            running = None if hit is not None else self._inflight.get(key)
            if hit is None and running is None:
                self._inflight[key] = threading.Event()
        if hit is None and running is not None:              # the same reading is already on its way (started ahead): join it
            running.wait(timeout=45)
            with self._lock:
                hit = self._cache.get(key)
        if hit is not None:
            self.hits += 1
            return model(**hit)
        try:
            return self._call_model(key, system, user, model, llm)
        finally:
            with self._lock:
                done = self._inflight.pop(key, None)
            if done is not None:
                done.set()

    def _call_model(self, key: str, system: str, user: str, model: Type[BaseModel], llm) -> BaseModel:
        self.calls += 1
        with _FAIL_LOCK:
            FAILURES["calls"] += 1
        try:
            out = llm.complete(system=system, messages=[{"role": "user", "content": user}], response_model=model)
            if isinstance(out, str):
                out = json.loads(out)
            if isinstance(out, list):                  # a bare JSON list for a reading whose only list is its payload
                lists = [k for k, f in model.model_fields.items() if "list" in str(f.annotation).lower()]
                out = {lists[0]: out} if lists else {}
            reading = out if isinstance(out, model) else model(**out)
        except Exception as exc:
            _failed(exc)
            _TL.failed = True
            return model()                     # unread: the walk simply goes on / asks again
        with self._lock:
            self._cache[key] = reading.model_dump()
            if self._path:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                with self._path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"k": key, "v": reading.model_dump()}, ensure_ascii=False) + "\n")
        return reading

    @staticmethod
    def _exchange(question: str, reply: str) -> str:
        return f"Assistant asked: {question}\nRep replied: \"{reply}\"\n\nReturn the JSON."

    # ---- the scoped readings ----
    def events(self, question: str, reply: str, followed_up: tuple[str, ...] = (), earlier: Optional[dict] = None) -> list[str]:
        # a SECOND, different adverse event later in the call must be followed up again
        note = (f"Already followed up earlier in this call: {', '.join(followed_up)}. Report one of these again ONLY if "
                f"this reply describes a NEW, different occurrence - not the one already discussed.\n"
                if followed_up else "")
        got = self._call(self._events_system, note + self._exchange(question, reply), EventsReading)
        out = [e for e in got.events if e in self.tree.events and self.tree.events[e].read_by == "events"]
        for e in [e for e in out if e in (earlier or {}) and earlier[e]]:
            if not self._is_new_occurrence(reply, earlier[e]):
                out.remove(e)                     # the SAME adverse event mentioned again is not asked about a second time
        if "presence_check" in out and not self._is_presence_check(reply):
            out.remove("presence_check")          # a bare 'Yes.' was taken for 'are you there?'
        if "patient_identifier" in out and "[redacted" not in reply.lower():
            quote = got.identifier_quote
            if not _in_reply(quote, reply) or not self._is_identifier(quote):
                out.remove("patient_identifier")  # it could not point at words that identify a person
        return out

    def _is_identifier(self, quote: str) -> bool:
        """A second, tiny look at the quoted words before the bot refuses anything: 'the second patient'
        was being refused as an identifier."""
        system = ("Answer about the quoted words only. outcome = \"IDENTIFIER\" if they are a PERSON's identifier - a patient's name, "
                  "initials, date of birth or record number. outcome = \"NOT_IDENTIFIER\" for an ordinal or count ('the second patient', "
                  "'3 patients'), a role, a disease status, a date of a visit, a doctor or an account. Return JSON.")
        return self._call(system, f'Quoted words: "{quote}"', OutcomeReading).outcome.strip().upper() == "IDENTIFIER"

    def answers(self, question: str, reply: str, topic: str = "") -> bool:
        """Did the reply answer THIS question? Its own reading, not something inferred: a rep one step out
        of sync had 'He goes by the label and NCCN guidance' recorded as the access blocker."""
        system = self.answers_system
        user = (f"The question was about: {topic}\n" if topic else "") + f'Question: "{strip_bridge(question)}"\nReply: "{reply}"'
        return self._call(system, user, AnswersReading).outcome.strip().upper() != "OTHER_SUBJECT"

    def _is_new_occurrence(self, reply: str, before: list[str]) -> bool:
        """A repeatable event (an adverse event, a product complaint) was already followed up: is this a DIFFERENT one?
        (Live, 'has it been reported?' was asked three times because the rep mentioned the same infection again.)"""
        system = ("Earlier in this call a sales rep reported something and the assistant followed it up. outcome = \"NEW_ONE\" "
                  "only if the rep NOW describes a DIFFERENT occurrence - another patient, another symptom or problem, another "
                  "time. outcome = \"SAME_AGAIN\" if they refer to the same one again, or to none. Return JSON.")
        user = "Reported earlier:\n" + "\n".join(f'- "{b}"' for b in before[-3:]) + f'\nThe rep now said: "{reply}"'
        return self._call(system, user, OutcomeReading).outcome.strip().upper() == "NEW_ONE"

    def _is_presence_check(self, reply: str) -> bool:
        system = ("outcome = \"PRESENCE_CHECK\" only if the words do nothing but check that someone is listening ('hello?', 'are you "
                  "there?', 'can you hear me?'). A plain 'yes', 'okay' or any answer is \"no\". Return JSON.")
        return self._call(system, f'Words: "{reply}"', OutcomeReading).outcome.strip().upper() == "PRESENCE_CHECK"

    def said(self, reply: str, known: tuple[str, ...] = ()) -> list[SaidFact]:
        """What the reply SAYS, from the tree's closed list - the facts a later question or wording may build on.
        A missed fact costs a plainer wording; an INVENTED one makes the bot claim something the rep never said,
        so a fact is kept only if (1) its proof is the rep's exact words and (2) a second look agrees those words
        say it. Sized by `postcall/tools/facts_eval`: 28 invented per 100 replies with fuzzy facts, 9 with literal ones,
        6.5 once the negated forms had their own items, and the second look takes it from there.
        `known`: facts already on record are not looked at again."""
        if not self.tree.facts:
            return []
        system = (self._context + "From the list below, return what the REP SAYS in this reply - each with the rep's exact words. "
                  "Only what is plainly said counts: not what could be guessed, and not something the rep says did NOT happen "
                  "unless the item itself is about that. [] is the normal answer.\n"
                  + _lines({**self.tree.facts, **self.tree.fact_opposites}) + "\nReturn JSON.")
        got = self._call(system, f"Rep said: \"{reply}\"\n\nReturn the JSON.", SaidReading)
        found = [x for x in got.said if x.fact in self.tree.facts and x.fact not in known and _in_reply(x.quote, reply)]
        return [x for x in found if self._says_fact(x)]

    def _says_fact(self, x: SaidFact) -> bool:
        system = (f"outcome = \"SAYS_IT\" if the quoted words plainly say this: {self.tree.facts[x.fact]}. "
                  "outcome = \"DOES_NOT_SAY_IT\" if the words are about something else, only hint at it, or say the opposite. "
                  "The words' own yes or no is NOT your outcome. Return JSON.")
        return self._call(system, f'Quoted words: "{x.quote}"', OutcomeReading).outcome.strip().upper() == "SAYS_IT"

    def waits(self, reply: str) -> bool:
        """When the reply ENDS, is the rep still asking the assistant to wait? Its own reading, by meaning: 'yes, just a
        moment' waits; 'hang on - okay, so he has one patient' does not; 'he told the patient to wait' is someone else;
        'I only have two minutes' is short of time. Sized by the sealed kinds of `postcall/tools/deviation_random`."""
        system = ("A sales rep is dictating visit notes to a voice assistant.\n"
                  "outcome = \"ASKS_TO_WAIT\": the rep asks the ASSISTANT to wait, hold on or give them a moment, and the reply "
                  "ends there. Saying WHY they need the moment ('I'm pulling over', 'let me find the page', 'another call is "
                  "coming in') or that they will be ready afterwards still ends there - also when it comes with a 'yes'.\n"
                  "outcome = \"GOES_ON\": no such request is made to the assistant; or after asking for a moment the rep goes on, "
                  "in the same reply, to REPORT something about the visit; or it is someone ELSE who was told to wait; or the rep "
                  "is only short of time; or the rep wants to END the call; or the rep is asking the assistant a QUESTION or to repeat "
                  "something ('wait, say that again'). Return JSON.")
        return self._call(system, f'The rep said: "{reply}"', OutcomeReading).outcome.strip().upper() == "ASKS_TO_WAIT"

    def asks_about(self, question: str, reply: str) -> str:
        """What a rep who answered with a QUESTION wants. ABOUT_THE_QUESTION: what the assistant's question means or refers
        to ('the new patient or the old one?'); REPEAT: say it again; WHAT_IS_RECORDED: what has been captured; OTHER.
        Live (domain review, 2026-09-22), 'is this for the new patient or for the old one?' was answered with the recap of
        what is recorded. The domain's scripts hold no rep question but 'are you there?' (538 of 538): unsized."""
        system = ("A note-taking assistant asked a sales rep a question about a visit, and the rep replied with a QUESTION of "
                  "their own. outcome = \"ABOUT_THE_QUESTION\": the rep asks what the assistant's question means, or which "
                  "patient, case, procedure or thing it refers to ('the new patient or the old one?', 'do you mean the second "
                  "patient?', 'what do you mean by site?'). outcome = \"REPEAT\": the rep asks for the question to be said "
                  "again ('sorry, say that again?', 'what was the question?'). outcome = \"WHAT_IS_RECORDED\": the rep asks what "
                  "the assistant has captured, noted or got down so far. outcome = \"OTHER\": any other question. Return JSON.")
        got = self._call(system, self._exchange(question, reply), OutcomeReading).outcome.strip().upper()
        return got if got in ("ABOUT_THE_QUESTION", "REPEAT", "WHAT_IS_RECORDED") else "OTHER"

    def move(self, question: str, reply: str, known: str = "", topic: str = "") -> MoveReading:
        # the tree's own one-line topic tells the reading what the question was ABOUT
        user = ((f"The question was about: {topic}\n" if topic else "")
                + (f"Patients already on record: {known}\n" if known else "") + self._exchange(question, reply))
        got = self._call(self._move_system, user, MoveReading)
        if got.move not in self.tree.moves:
            got.move = "answers"
        return got

    def placement(self, question: str, reply: str, known: str = "") -> PlacementReading:
        user = (f"Already recorded: {known}\n" if known else "") + self._exchange(question, reply)
        got = self._call(self._placement_system, user, PlacementReading)
        # A patient 'under evaluation' licenses "For that additional patient, ..." - so it needs a second look: "any other
        # possible patients are not confirmed candidates yet" names NOBODY (the scripts go on with the current patient).
        # Tightening the phase definition instead cost 0.9 point on the script gate (real patients stopped being placed).
        # An ELIGIBLE patient (B) gets a second look of its own, as a patient 'under evaluation' does: 'one or two patients in
        # mind but they are not ready yet' was placed as eligible with the decision open 2 times in 4 on gpt-5.4-mini (the
        # domain team's own review call had them 'being evaluated'), and the walk then asked whether the doctor was
        # proceeding with 'that case'. The tree's own definition decides: U is 'whether they are eligible is not established
        # yet'. (Asking the placement for the rep's words as proof instead demoted '4 identified, 1 started' 1 time in 4.)
        if any(c.phase == "B" for c in got.cases) and not self._eligibility_established(reply):
            for c in got.cases:
                if c.phase == "B":
                    c.phase = "U"
        if any(c.phase == "U" for c in got.cases) and not self._speaks_of_a_patient(reply):
            got.cases = [c for c in got.cases if c.phase != "U"]
        # 'rep_unsure' switches off whole branches (the doctor's treatment approach), so it needs the rep to SAY they do not
        # know of opportunities. 'it was about educating the nurse care coordinators' was read as it, and the walk closed.
        if "rep_unsure" in got.flags and not self._rep_says_unsure(reply):
            got.flags = [f for f in got.flags if f != "rep_unsure"]
        # A count is read back to the rep as theirs ('4 identified, 3 started'), so it needs the same proof as any other
        # claim. Live, 'four active patients, two in induction, one who just finished' became '4 identified, 3 started'.
        if got.identified is not None and not _in_reply(got.identified_quote, reply):
            got.identified = None
        if got.started is not None and not _in_reply(got.started_quote, reply):
            got.started = None
        return got

    def _eligibility_established(self, reply: str) -> bool:
        """Does the reply ESTABLISH that the patient(s) it places as eligible are eligible - or only that the doctor has someone
        in mind? By the tree's definition of the phases; a hypothetical establishes nothing."""
        system = ("A sales rep describes a doctor's patients who are NOT yet on treatment. outcome = \"ESTABLISHED\" if the reply "
                  "says such a patient IS BCG-unresponsive, has failed BCG, is post BCG failure, has been identified, approved or "
                  "selected for INLEXZO, or is being scheduled or decided on. outcome = \"NOT_ESTABLISHED\" if the doctor only has "
                  "patients 'in mind', 'possible', 'not ready', 'still on BCG', 'being watched' or under evaluation with nothing "
                  "saying they are BCG-unresponsive - or if the patient is hypothetical ('if one comes up'). Patients already ON "
                  "INLEXZO do not count either way. Return JSON.")
        return self._call(system, f'The rep said: "{reply}"', OutcomeReading).outcome.strip().upper() == "ESTABLISHED"

    def _rep_says_unsure(self, reply: str) -> bool:
        """Does the rep say their OWN knowledge of patient opportunities is limited ('not sure', 'I don't know of any')?"""
        system = ("A sales rep describes a doctor visit. outcome = \"SAYS_UNSURE\" if the rep says THEY do not know, are not sure, "
                  "or have no information about the doctor's patient opportunities ('not sure if he has any', 'I don't know "
                  "of any', 'didn't get into patients so I can't say'). outcome = \"DOES_NOT_SAY\" otherwise - also when the "
                  "rep only says what the visit was about, or that there are no patients. Return JSON.")
        return self._call(system, f'The rep said: "{reply}"', OutcomeReading).outcome.strip().upper() == "SAYS_UNSURE"

    def _speaks_of_a_patient(self, reply: str) -> bool:
        system = ("A sales rep describes a doctor's patients. outcome = \"A_PATIENT\" if the rep speaks of a PARTICULAR patient, or "
                  "a counted group of patients, besides any patient already on treatment - someone being evaluated, watched, or "
                  "not yet confirmed as eligible. outcome = \"NOBODY_IN_PARTICULAR\" if the rep only says that other or possible "
                  "patients are not confirmed, not there yet, or that there are none ('any other possible patients are not "
                  "confirmed candidates yet', 'no other candidates right now'). Return JSON.")
        return self._call(system, f'The rep said: "{reply}"', OutcomeReading).outcome.strip().upper() != "NOBODY_IN_PARTICULAR"

    def identity(self, question: str, reply: str) -> IdentityReading:
        return self._call(self._identity_system, self._exchange(question, reply), IdentityReading)

    def match_reply(self, offered_doctor: str, offered_account: str, offered_location: str, reply: str) -> MatchReading:
        """What the rep's reply to the roster match MEANS - decided by reading it, never by comparing strings. Every
        value it returns must be the rep's own words. Sized by `postcall/tools/identity_eval`."""
        system = ("A note-taking assistant looked a doctor up and offered the match to a sales rep: the doctor, the account and "
                  "its place. Read the rep's reply.\n"
                  "verdict = \"CONFIRMS\": the rep agrees it is that doctor at that account and place - also when they repeat the "
                  "same account or place in other words or abbreviated ('yes, UroGroup', 'yep, the Cincinnati one').\n"
                  "verdict = \"SAME_DOCTOR_OTHER_PLACE\": it IS that doctor, but at another account, practice, hospital, office "
                  "or city than offered ('no, Dr. Fulton is at Boston Medical', 'yes, but at their Mason office'). Give what "
                  "differs in `account` and/or `location`, in the rep's words.\n"
                  "verdict = \"OTHER_DOCTOR\": the rep met a DIFFERENT doctor. Give that doctor in `doctor`, and the account or "
                  "place if the rep gives one.\n"
                  "verdict = \"REJECTS_NO_DETAIL\": the rep says the match is wrong without saying what is.\n"
                  "verdict = \"UNCLEAR\": none of these. Leave `doctor`, `account` and `location` empty unless the rep gives a "
                  "DIFFERENT one than offered. Return JSON.")
        user = (f"Offered - doctor: {offered_doctor or '?'}; account: {offered_account or '?'}; place: {offered_location or '?'}\n"
                f'The rep replied: "{reply}"')
        got = self._call(system, user, MatchReading)
        got.verdict = got.verdict.strip().upper() if got.verdict.strip().upper() in MATCH_VERDICTS else "UNCLEAR"
        for field in ("doctor", "account", "location"):
            if getattr(got, field) and not _in_reply(getattr(got, field), reply):
                setattr(got, field, "")                        # only the rep's own words are ever taken
        return got

    def outcome(self, node: Node, question: str, reply: str, options: Optional[dict] = None) -> str:
        """Which ONE of a question's outcomes the reply STATES. The label licenses what is said next ('where will that
        take place?' after `scheduled`), so it needs PROOF - the rep's words that state it - and it is the FINAL state
        that counts. Sized by `postcall/tools/outcome_eval` on replies the large model wrote (hypotheticals, reversals, someone
        else's situation): without proof 6.5% invented on the dev bank."""
        options = options or node.outcomes
        got = self._call(self._outcome_system(node, options), self._exchange(question, reply), StatedReading)
        return got.outcome if got.outcome in options and _in_reply(got.quote, reply) else ""

    def _outcome_system(self, node: Node, options: dict) -> str:
        return (self._context + f"The assistant's question was about: {node.topic}.\n"
                "Which ONE of these does the reply STATE as how things stand NOW?\n" + _lines(options)
                + "\nJudge the FINAL situation: something planned and then cancelled, or decided and then reversed, counts as "
                "where it ENDED. A hypothetical ('if ...', 'would', 'might', 'once they ...') states NONE of them, and neither "
                "does the situation of a different doctor, account or patient. First copy the rep's exact words that state it "
                "(`quote`), then give its id (`outcome`). Return \"\" for both when the reply states none of them clearly. "
                "Never guess.")

    def _outcome_quote(self, node: Node, question: str, reply: str) -> str:
        """The rep's words that PROVED the outcome `outcome` read - the same prompt, so the reading made in wave 1 is reused
        from the cache, never made twice."""
        got = self._call(self._outcome_system(node, node.outcomes), self._exchange(question, reply), StatedReading)
        return got.quote if _in_reply(got.quote, reply) else ""

    def _makes_pointless(self, filed: Filed) -> bool:
        """A second, tiny look before a question is dropped. Skipping is where a bot silently loses a
        question ("The patient is BCG-unresponsive" was filed as the answer to "what does he usually do after
        BCG failure?"), so the rep's exact words are held against the question that would be skipped AND its subject."""
        node = self.tree.node(filed.node)
        question = re.sub(r"\{\w+\}", "the doctor", node.ask[0]) if node is not None else ""
        user = ((f"The question is about: {node.topic}\n" if node is not None and node.topic else "")
                + f'The question: "{question}"\nThe rep already said: "{filed.quote}"')
        return self._call(self.second_look_system, user, AnswersReading).outcome.strip().upper() == "TOLD_US"

    def states_barrier(self, text: str) -> bool:
        """For the call log only (after the call): 'No other challenges.' answers a barrier question and is
        not a barrier."""
        return self._call(STATES_BARRIER_SYSTEM, f'The rep said: "{text}"', OutcomeReading).outcome.strip().upper() != "NOTHING_RAISED"

    def _raises_challenge(self, text: str) -> bool:
        """The same reading, as the second look before a catch-all sweep says earlier words back as a challenge ('Any
        OTHER challenges?'). Fail-safe the other way round from `states_barrier`: only a clear BARRIER licenses the
        say-back - a failed reading means the plain question is asked."""
        return self._call(STATES_BARRIER_SYSTEM, f'The rep said: "{text}"', OutcomeReading).outcome.strip().upper() == "BARRIER"

    def _challenges_in(self, words: str) -> str:
        """The passages of heard words that RAISE a challenge (the reading joins passages with ' ... '), joined back."""
        passages = [p.strip() for p in (words or "").split(" ... ") if p.strip()]
        checks = [self._pool.submit(self._raises_challenge, p) for p in passages]
        return " ... ".join(p for p, ok in zip(passages, checks) if ok.result())

    def reflect(self, reply: str) -> str:
        """The one place speech is generated: a short restatement. Dropped if it asks or over-runs."""
        key = hashlib.sha1(("reflect\n" + self._reflect_system + reply).encode("utf-8")).hexdigest()
        with self._lock:
            hit = self._cache.get(key)
        if hit is None:
            try:
                text = self._speaker.complete(system=self._reflect_system,
                                              messages=[{"role": "user", "content": f"The rep said: \"{reply}\""}])
            except Exception as exc:
                _failed(exc)
                text = ""
            hit = {"text": (text or "").strip().strip('"')}
            with self._lock:
                self._cache[key] = hit
        text = hit.get("text", "")
        kept = self._reflect_kept(reply, text)
        if self.log_path:
            self._log({"kind": "generation", "task": "reflect", "system": self._reflect_system,
                       "user": f"The rep said: \"{reply}\"", "output": {"text": text, "kept": kept},
                       "model": getattr(self._speaker, "model_id", "?")})
        return kept

    def _reflect_kept(self, reply: str, text: str) -> str:
        if not text or "?" in text or len(text.split()) > 20 or not text.lower().startswith("noted"):
            return ""
        if self._guard is not None and self._guard(text) != text:
            return ""                  # restating a rep's claim would be the BOT making it: say the plain line
        # the same faithfulness check the recap has: live, "For the approved patient, he's proceeding ..." was said back
        # as "Noted - the visit is for the approved patient." An unfaithful restatement is dropped for the plain line.
        if not self._faithful(reply, text):
            return ""
        return text if text.endswith(".") else text + "."

    def summarise(self, topic: str, words: str) -> str:
        """A LONG answer restated in one sentence for the recap the rep confirms - or "" (the caller then reads back the
        rep's own words). Cutting a long answer at N words is a blind rule: the first review call's recap read back
        'He initially talked about 3 patients, then added ...' and dropped 'the remaining 3 are not scheduled yet'.
        Generated speech, so it is held to what `reflect` is held to (no question, no name, the compliance guard) AND
        to a faithfulness check: every statement must be in the rep's words, no number, place or negation changed."""
        system = (f"A sales rep told a note-taking assistant the words below about: {topic}. Restate them in ONE sentence of at "
                  "most 20 words, to be read back to the rep. Keep ONLY the one or two points that matter most for that subject "
                  "and drop the rest. Use the rep's own verbs and keep their uncertainty: 'wants' stays 'wants', 'I believe' and "
                  "'may' stay. Every number, date, place and named step you keep must be exactly as said. If the rep corrected "
                  "themselves, give only the final version. Plain words. No person's name - say 'the doctor', 'a patient'. Add "
                  "nothing and judge nothing. Reply with the sentence only.")
        for attempt in range(2):                   # off the latency path: a second try is cheap, a bad recap is not
            key = hashlib.sha1((f"summarise{attempt}\n" + system + words).encode("utf-8")).hexdigest()
            with self._lock:
                hit = self._cache.get(key)
            if hit is None:
                try:
                    # prepared BETWEEN turns, so the stronger reading model writes it: the phrasing model rewrote
                    # instead of compressing (13 of 40 came out longer than allowed)
                    text = self._llm.complete(system=system, messages=[{"role": "user", "content": f"The rep said: \"{words}\""}])
                except Exception as exc:
                    _failed(exc)
                    text = ""
                hit = {"text": (text or "").strip().strip('"')}
                with self._lock:
                    self._cache[key] = hit
            text = hit.get("text", "")
            ok = bool(text) and "?" not in text and len(text.split()) <= 30 and not (
                self._guard is not None and self._guard(text) != text) and self._faithful(words, text)
            if self.log_path:
                self._log({"kind": "generation", "task": "summarise", "attempt": attempt, "system": system,
                           "user": f"The rep said: \"{words}\"", "output": {"text": text, "kept": ok},
                           "model": getattr(self._llm, "model_id", "?")})
            if ok:
                return text.rstrip(".")
        return ""

    def _faithful(self, words: str, summary: str, llm=None) -> bool:
        return self._check(words, summary, llm).outcome.strip().upper() == "FAITHFUL"

    def _check(self, words: str, summary: str, llm=None) -> FaithReading:
        system = ("A summary of what a sales rep said will be read back to them and stored in a call log. First write what, if "
                  "anything, the summary says that the rep did NOT say, or says differently: a number, a date, a place, a name, a "
                  "'not', who did what - or the rep's UNCERTAINTY turned into a fact ('I believe he has one coming' restated as "
                  "'he has one coming'; 'wants to' restated as 'plans to' or 'will'). Then lead_in: the words, if any, with "
                  "which the summary attributes the point to the rep rather than simply stating it - 'you said', 'as you "
                  "noted', 'from what you shared', 'per our chat'; '' when it just states the point. "
                  "outcome = \"FAITHFUL\" if the summary changes or adds nothing - leaving details out is fine. "
                  "outcome = \"CHANGES_OR_ADDS\" otherwise. Return JSON.")
        user = f'The rep said: "{words}"\nThe summary: "{summary}"'
        return self._call(system, user, FaithReading, llm)

    # ---- the memory of the conversation, heard per question ----
    def hear(self, convo: list[str], node_id: str, question: str) -> dict:
        """What the rep has ALREADY said, anywhere in the call, to ONE upcoming question - and whether the rep ruled out what
        the question presumes. The decision about the next line is made from THIS (`policy.decide`), not from the question's
        id coming up next: "That did not come up" is an answer, "nothing is scheduled yet" makes the timing question moot,
        and "the main issue is coverage" is what the blocker question builds on.
        Returns {words, gives: NOTHING|PART|ALL, restated, ruled_out: {words, restated} | None}.
        PROOF, not trust: words that are not the rep's own (not found in the conversation) count as nothing heard."""
        asks_for, premise = self.tree.asks_for(node_id), self.tree.premise(node_id)
        said = "\n".join(convo)
        if not asks_for or not any(line.startswith("REP:") for line in convo):
            return {"words": "", "gives": "NOTHING", "restated": "", "ruled_out": None}
        node = self.tree.node(node_id)
        parts = self.tree.parts(node_id)
        about = (f"Conversation so far:\n{said}\n\nThe question is about: {node.topic if node else ''}\n"
                 f"As worded: \"{question}\"\nWhat it asks for: {asks_for}")
        if parts:
            about += ("\nIts PARTS (still_missing = the ids of the parts the rep has NOT given yet, e.g. 'site'):\n"
                      + "\n".join(f"  {pid}: {p.get('asks_for', '')}" for pid, p in parts.items()))
        f_heard = self._pool.submit(self._call, self._heard_system, about + "\n\nReturn the JSON.", HeardReading, self._memory)
        f_prem = (self._pool.submit(self._call, self._premise_system, about + f"\nWhat it presumes: {premise}\n\nReturn the JSON.",
                                    PremiseReading, self._memory) if premise else None)
        got = f_heard.result()
        rep_said = " ".join(line[4:] for line in convo if line.startswith("REP:"))
        words = (got.rep_words or "").strip()
        gives = (got.gives or "").strip().upper()
        if gives not in ("PART", "ALL") or not words or not _all_in(words, rep_said):
            words, gives = "", "NOTHING"                           # no proof in the rep's own words: nothing was heard
        else:
            # the label FOLLOWS what the reading itself says is missing: 'she is proceeding' heard and nothing named as
            # missing is ALL - live, that was said back and then asked ('... is she proceeding, delaying, ...?')
            gives = "PART" if (got.still_missing or "").strip() else "ALL"
            if gives == "ALL" and not self._nothing_left(asks_for, question, words):
                gives = "PART"             # a skipped question is a LOST question: taken only when a second look agrees
        if words and node is not None and node.ask_always and self.tree.after_heard(node_id):
            # A catch-all sweep builds on what was heard with 'Any OTHER challenges?': the heard words are then said back
            # AS a challenge. Only passages that RAISE one may be ('no they don't need any kind of support' was said back
            # before 'Any other challenges?' - reviewer note, 2026-09-30). None left: the plain sweep question is asked.
            kept = self._challenges_in(words)
            words, gives = (kept, gives) if kept else ("", "NOTHING")
        named = set(_WORD.findall((got.still_missing or "").lower()))
        missing = [pid for pid in parts if pid.lower() in named] if (parts and gives == "PART") else []
        out = {"words": words, "gives": gives, "restated": self._speakable(words, got.restated) if words else "",
               "missing": missing, "ruled_out": None}
        if f_prem is not None:
            p = f_prem.result()
            ruling, confirming = (p.ruling_words or "").strip(), (p.confirming_words or "").strip()
            # anything that CONFIRMS what is presumed wins, and a proposed drop gets a second look of its own: a dropped
            # question is a LOST question, one question too many is only a question
            if ((p.premise or "").strip().upper() == "RULED_OUT" and ruling and not confirming and _all_in(ruling, rep_said)
                    and self._rules_out(premise, ruling)):
                out["ruled_out"] = {"words": ruling, "restated": self._speakable(ruling, p.restated)}
        return out

    def hear_ahead(self, convo: list[str], questions: list[tuple[str, str]]) -> None:
        """Start the memory reading for the questions likely to come next, without waiting: it depends only on the
        conversation and the question, so it runs WHILE the reply is being read. `hear` then finds it cached or joins it."""
        for node_id, question in questions:
            self._ahead.submit(self._hear_quietly, list(convo), node_id, question)

    def _hear_quietly(self, convo: list[str], node_id: str, question: str) -> None:
        try:
            self.hear(convo, node_id, question)
        except Exception:                                      # a guess that fails costs nothing: the decision reads it itself
            pass

    def _nothing_left(self, asks_for: str, question: str, words: str) -> bool:
        user = f'The question: "{question}"\nWhat it asks for: {asks_for}\nThe rep said: "{words}"\n\nReturn the JSON.'
        return (self._call(NOTHING_LEFT_SYSTEM, user, NothingLeftReading, self._memory).verdict or "").strip().upper() == "NOTHING_NEW"

    def _ends_call(self, question: str, reply: str) -> bool:
        """Does the rep ask to END the call now? The second look before a stop is acted on - proof, not trust: the rep's
        own words must say it ('I gotta run', 'let's end it here'); a reply that only sounds final ('that's it', 'fine',
        'all good') gives visit information and the debrief goes on."""
        from callbot.core.record import EndsCallReading
        system = ("A pharmaceutical sales rep is debriefing a doctor visit to a note-taking assistant. Decide whether the "
                  "rep's reply asks to END THIS CALL NOW - they have to go, are out of time, want to stop or wrap up the "
                  "call. First copy the rep's exact words that ask for it (quote), then the verdict. A reply that describes "
                  "the visit, however short or final it sounds ('that's it', 'all fine', 'nothing else'), does not ask to "
                  "end the call: quote '' and GOES_ON. Verdicts: ENDS_THE_CALL or GOES_ON. Return ONLY the JSON.")
        got = self._call(system, self._exchange(question, reply) + "\n\nReturn the JSON.", EndsCallReading)
        return ((got.verdict or "").strip().upper() == "ENDS_THE_CALL" and bool((got.quote or "").strip())
                and _all_in(got.quote, reply))

    def about_item(self, item: str, words: str) -> bool:
        """Do the rep's words say where THIS item on the account's file stands? The second look before a documented
        barrier is passed over on what the rep said EARLIER in the call. Live: 'they're good, no support needed' (about
        the procedure day) was taken as the nursing-training barrier RESOLVED and the question was never asked."""
        from callbot.core.record import AboutItemReading
        system = ("A pharmaceutical sales rep is debriefing a doctor visit to a note-taking assistant. An item is on the "
                  "account's file. Decide whether the rep's words talk about THAT SAME item - the same problem, not merely "
                  "the same general area (support for the procedure day is not staff training; 'no challenges' is not an "
                  "update on any item). First say what the words are about, then the verdict: ABOUT_THIS_ITEM or "
                  "ABOUT_SOMETHING_ELSE. Return ONLY the JSON.")
        user = f'The item on the account\'s file: "{item}"\nThe rep said: "{words}"\n\nReturn the JSON.'
        got = self._call(system, user, AboutItemReading, self._memory)
        return (got.verdict or "").strip().upper() == "ABOUT_THIS_ITEM"

    def raises_item(self, item: str, words: str, topic: str = "") -> bool:
        """Did the rep bring up THIS item on the account's file, unprompted? Stricter than `about_item` (which judges a
        reply to the item's own question): naming the same PLACE or area is not raising the problem - 'planned for next
        month at the surgery center' was matched to 'no buy-and-bill process at the surgery center' (demo run, 2026-10-08).
        PROOF, not trust: the quoted words must be the rep's own."""
        from callbot.core.record import RaisesItemReading
        system = ("A pharmaceutical sales rep is debriefing a doctor visit. An item is on the account's file, about a TOPIC. "
                  "Copy, as `quote`, the rep's exact words that talk about that TOPIC ('' if no words do). Then the verdict: "
                  "RAISES_THIS_ITEM if those words state the item's problem or say where it stands now; DOES_NOT if no words "
                  "are about the topic - merely naming the same place, person or product is not the topic. Return ONLY the JSON.")
        user = ((f"The TOPIC: {topic}\n" if topic else "") + f'The item on the account\'s file: "{item}"\n'
                f'The rep said: "{words}"\n\nReturn the JSON.')
        got = self._call(system, user, RaisesItemReading, self._memory)
        if not ((got.verdict or "").strip().upper() == "RAISES_THIS_ITEM" and _in_reply(got.quote, words)):
            return False
        # A second look at the QUOTE ALONE, out of the reply: live, 'planned for next month at the surgery center' was
        # matched to 'no buy-and-bill process at the surgery center' 1 time in 3 when read in the whole reply.
        check = ("Answer about the quoted words only. outcome = \"ON_TOPIC\" if they talk about the topic given; "
                 "\"OTHER_TOPIC\" if they talk about something else (the same place or person is not the topic). Return JSON.")
        return self._call(check, f'Topic: {topic or item}\nQuoted words: "{got.quote}"', OutcomeReading,
                          self._memory).outcome.strip().upper() == "ON_TOPIC"

    def _rules_out(self, premise: str, words: str) -> bool:
        got = self._call(RULES_OUT_SYSTEM, f'The question presumes: {premise}\nThe rep said: "{words}"\n\nReturn the JSON.',
                         RulesOutReading, self._memory)
        return (got.verdict or "").strip().upper() == "NOT_THE_CASE"

    def _speakable(self, words: str, restated: str) -> str:
        """The restatement the bot may SAY: short, no question, passes the compliance guard and the recap's faithfulness
        check - else "" and the caller falls back to a line that claims nothing."""
        text = re.sub(r"\s*(\.\.\.|…)\s*", ", and ", (restated or "").strip().strip('"')).rstrip(".")   # never a spoken ' ... '
        if not text or "?" in text or len(text.split()) > 18 or _attributes(text):
            return ""                          # backstop only: the judgement below is by meaning, not by a list of openers
        if self._guard is not None and self._guard(text) != text:
            return ""
        got = self._check(words, text, self._memory)
        if got.lead_in.strip():
            return ""                          # it attributes for itself: spliced in, that gives 'You mentioned as you noted ...'
        return text if got.outcome.strip().upper() == "FAITHFUL" else ""

    # ---- one reply ----
    def _route_raw(self, topics: dict[str, str], reply: str, said_before: str = "") -> list[Filed]:
        """Return the topics the reply plainly speaks to, each with the rep's exact words, without a second look.

        Args:
            topics: topic id -> what the topic is about.
            reply: the rep's reply.
            said_before: the assistant's line just before the reply. When given, words such as 'this' or 'it' in the
                reply are read as pointing at that line. The pre-call prep passes it; the debrief does not.

        Returns:
            The filed topics whose quoted words are actually in the reply."""
        if not topics:
            return []
        system = (self._context + "For each topic below that the reply PLAINLY "
                  "speaks to, give the topic id and the rep's exact words - ONLY the sentence or clause that speaks to "
                  "that topic, never the whole reply when only part of it does. The test: if the assistant later "
                  "asked about that topic, would the rep say 'I just told you'? Only then. Never infer.\n"
                  + _lines(topics) + "\nReturn JSON; `filed` is [] when none apply.")
        user = f"Rep said: \"{reply}\"\n\nReturn the JSON."
        if said_before:
            system += ("\nWords in the reply such as 'this', 'that', 'it' or 'those' refer to what the assistant had just "
                       "said (given below): a reply that points at a topic that way speaks to it.")
            user = f"The assistant had just said: \"{said_before}\"\n" + user
        got = self._call(system, user, RouteReading)
        return [f for f in got.filed if f.node in topics and _in_reply(f.quote, reply)]

    def acts_on(self, item: str, words: str, said_before: str = "") -> bool:
        """Return True when the rep will act on the item at the visit, False when their words only report its status.

        'I'll check on the PA' acts on the item; 'the P&T approved it yesterday' only reports it. An item goes on the
        plan only when the rep will act on it. A failed reading counts as no."""
        system = ("A pharmaceutical sales rep is preparing for a visit to a doctor; an assistant is building their visit "
                  "plan. An item on the account's file is given, and the rep's words about it. First say what the words "
                  "say about the item, then the verdict: WILL_ACT if the rep says they will do something about it at the "
                  "visit (check on it, ask about it, follow up, get an update, push it forward); STATUS_ONLY if the words "
                  "only report where it stands, or say it is done or no longer an issue. Return JSON.")
        user = (f"The assistant had just said: \"{said_before}\"\n" if said_before else "") + \
               f'The item on file: "{item}"\nThe rep said: "{words}"\n\nReturn the JSON.'
        from callbot.core.record import ActsOnReading
        got = self._call(system, user, ActsOnReading)
        return (got.verdict or "").strip().upper() == "WILL_ACT"

    def as_action(self, words: str, about: str = "", already: tuple[str, ...] = ()) -> tuple[str, str]:
        """Rewrite the rep's words as one short to-do for their visit plan.

        The to-do is generated text, so it must contain no question, stay short, pass the compliance guard and pass
        `_same_task` against the rep's words.

        Args:
            words: what the rep said they will do.
            about: what 'this' or 'that' in the words refers to, if anything.
            already: to-dos already on the plan; only what the words add beyond them is written.

        Returns:
            A (status, text) tuple:
              ('ok', to-do)  - a faithful to-do was made.
              ('none', '')   - the words add nothing beyond `already`.
              ('fail', '')   - no faithful to-do could be made."""
        system = ("A pharmaceutical sales rep is preparing for a visit to a doctor. Rewrite what the rep says they will do "
                  "as ONE short to-do for their visit plan: start with a verb, at most 12 words, plain words. Use ONLY "
                  "what the rep said; keep any uncertainty ('maybe', 'try to'); drop filler like 'yes', 'I'll just', "
                  "'real quick'. Words like 'this' or 'that' mean what is given as the subject. No patient names. "
                  + ("These are already on the plan - write the to-do only for what the rep says BEYOND them, and reply "
                     "NONE if the rep says nothing beyond them: " + "; ".join(already) + ". " if already else "")
                  + "Reply with the to-do only.")
        user = (f"The subject: {about}\n" if about else "") + f'The rep said: "{words}"'
        try:
            text = (self._speaker.complete(system=system, messages=[{"role": "user", "content": user}]) or "").strip()
        except Exception as exc:
            _failed(exc)
            return "fail", ""
        text = text.strip().strip('"').rstrip(".")
        if already and text.upper().startswith("NONE"):
            return "none", ""
        if not text or "?" in text or len(text.split()) > 16:
            return "fail", ""
        if self._guard is not None and self._guard(text) != text:
            return "fail", ""
        todo = text[:1].lower() + text[1:]
        if not self._same_task(words, todo, about):
            return "fail", ""
        return "ok", todo

    def _same_task(self, words: str, todo: str, about: str = "") -> bool:
        """Return True when the to-do is the same action on the same thing the rep said, with nothing added.

        Uncertainty must be kept. This is a separate check from the restatement check (`_check`), because dropping
        'I will' or filler words is expected here and must not count as a change. A failed reading counts as no."""
        system = ("A sales rep said what they will do at a visit; an assistant turned it into a short to-do. First write what "
                  "the to-do changes, if anything: a different action, a different thing or person, an added fact, number, "
                  "date or name, or uncertainty dropped ('maybe ask' made 'ask'). Turning 'I will check' into 'check', fixing "
                  "spelling, and dropping filler ('yes', 'just', 'real quick', 'as well') change nothing. Words like 'this' "
                  "mean the subject given. outcome = \"SAME_TASK\" if nothing is changed or added, else \"CHANGES_TASK\". "
                  "Return JSON.")
        user = (f"The subject: {about}\n" if about else "") + f'The rep said: "{words}"\nThe to-do: "{todo}"'
        from callbot.core.record import TaskCheckReading
        got = self._call(system, user, TaskCheckReading)
        return (got.outcome or "").strip().upper() == "SAME_TASK"

    def read(self, node_id: str, question: str, reply: str, record: VisitRecord, on_wave1=None) -> TurnReading:
        """Everything read from one reply, in two PARALLEL waves - a turn costs about two model calls
        of wall-clock, however many small readings it needs.

          wave 1   events | move | the node's own reading (placement / outcome / identity) | routing
          wave 2   only if something was volunteered, a new patient came up, or the rep left the
                   question:   second looks | mid-call placement | the restatement
        """
        t0 = time.perf_counter()
        node = self.tree.node(node_id)
        topic = node.topic if node is not None else ""
        at_opener = node_id in self.tree.placement_at
        # 'walking' (said-facts, routing, mid-call placement, the restatement) starts once the IDENTITY is settled, not
        # once the opener is asked: a documented barrier raised before the opener ('still pending, and she's got two new
        # patients') must be read in full (domain flow review, finding 1)
        walking = ("opener_broad" in record.asked or record.identity.confirmed) and not at_opener
        open_question = walking and node is not None and bool(node.topic) and not node.outcomes
        followed_up = tuple(e for e in record.events_seen if not self.tree.events[e].control)
        pool = self._pool

        f_events = pool.submit(self.events, question, reply, followed_up, dict(record.event_words))
        f_move = pool.submit(self.move, question, reply, record.summary(), topic)
        f_said = pool.submit(self.said, reply, tuple(record.facts)) if (walking or at_opener) else None
        f_waits = pool.submit(self.waits, reply)
        f_scoped = None
        if at_opener:
            f_scoped = pool.submit(self.placement, question, reply)
        elif node_id in ("id_confirm_match", "id_what_differs"):
            pass                                       # read by MEANING below (match_reply), not as a bare yes / no
        elif node is not None and node.outcomes:
            f_scoped = pool.submit(self.outcome, node, question, reply)
        elif node_id in _IDENTITY_INTAKE:
            f_scoped = pool.submit(self.identity, question, reply)
        f_answers = pool.submit(self.answers, question, reply, topic) if open_question else None
        # "no, account is Boston Medical Center": the reply to the roster match may carry the rep's own version
        # ...and 'one of his partners, Dr. Lee, also had a patient' names the other physician before being asked
        f_ident = pool.submit(self.identity, question, reply) if node_id == "closing_insights" else None
        ident = record.identity
        offered = (ident.roster_doctor or ident.hcp_name, ident.roster_account or ident.account, ident.roster_location or ident.location)
        f_match = pool.submit(self.match_reply, *offered, reply) if node_id in ("id_confirm_match", "id_what_differs") else None
        # an open question whose answer ALSO tells us something later questions build on (scheduled or not ...)
        f_tells = pool.submit(self.outcome, node, question, reply, node.tells) if (open_question and node.tells) else None
        f_spoken = pool.submit(self.reflect, reply) if walking and len(reply.split()) >= 5 else None

        def restate(text: str):
            return f_spoken if (text == reply and f_spoken is not None) else pool.submit(self.reflect, text)

        f_route = None
        if open_question:
            # Which open questions does this reply answer? The question just asked is ONE candidate among
            # them: "No support needed, team is set" said to "what is the status of the next patients?" was
            # called an answer, and the support question was then asked anyway.
            still_open = tuple(n for n in record.unanswered + [record.reask] if n and n != node_id)
            # a question the rep ALREADY answered unasked is no longer open: 'No other challenges.' was filed under the
            # barriers question a second time, and the recap then read back that instead of the real barrier
            settled = record.asked + [node_id] + record.volunteered
            topics = {node_id: topic, **self.tree.open_topics(settled, record.present(), still_open)}
            f_route = pool.submit(self._route_raw, topics, reply)

        out = TurnReading(events=f_events.result())
        mv = f_move.result()
        if mv.move == "stop" and not self._ends_call(question, reply):
            # A stop ENDS the call, so it needs the rep to SAY it. Live, 'One on INLEXZO, fine.' and 'Good visit, that's
            # it.' to the broad opener were read as stop under some of its wordings and the bot went straight to the close.
            mv.move = "answers"
        out.move, out.also_says_more, out.about_patients = mv.move, mv.also_says_more, mv.about_patients
        scoped = f_scoped.result() if f_scoped is not None else None
        if at_opener:
            out.placement = scoped
        elif isinstance(scoped, str):
            # A question may say that a reply which does not ANSWER it states none of its outcomes (tree
            # `questions[*].no_outcome_unless_answered`): 'Sorry, which barrier?' was read as 'does not know' = no_update,
            # and a status the rep never gave would have been written to the account.
            # 'Hang on, let me pull up my notes' was read as no_update the same way: a rep asking to WAIT states nothing.
            spec = self.tree.questions.get(node_id) or {}
            not_an_answer = mv.move in ("question", "off_topic", "stop", "will_do") or bool(f_waits.result())
            if not (spec.get("no_outcome_unless_answered") and not_an_answer):
                out.outcome = scoped
        elif scoped is not None:
            out.identity = scoped
        out.said = f_said.result() if f_said is not None else []
        out.waits = f_waits.result()
        out.tells = f_tells.result() if f_tells is not None else ""
        if f_ident is not None:
            out.identity = f_ident.result()
        if f_match is not None:
            out.match = f_match.result()
            if node_id == "id_confirm_match":          # the node's yes / no, derived from what the reply MEANS
                out.outcome = {"CONFIRMS": "yes", "UNCLEAR": ""}.get(out.match.verdict, "no")
        hits = f_route.result() if f_route is not None else []
        out.ms_wave1 = int((time.perf_counter() - t0) * 1000)
        if on_wave1 is not None:
            # the first wave says enough to know the next question: its memory reading can start NOW, while the second
            # wave runs. A COPY is handed over - the caller simulates the turn on it, and this reading goes on.
            try:
                on_wave1(out.model_copy(deep=True))
            except Exception:
                pass                                   # a guess that fails costs nothing; decide hears for itself

        # ---- wave 2: only when the reply did more than answer ----
        # 'yes he has a patient on INLEXZO ... and a new eligible patient': the visit told WITH the roster confirmation. It
        # is read as the open question reads it (patients placed, answers filed), and the walk goes on from it. Read only
        # against the confirmation, the patients were lost and the bot asked 'Did any patients come up as well?' (demo
        # run, 2026-10-13).
        told_with_yes = (node_id == "id_confirm_match" and out.match is not None and out.match.verdict == "CONFIRMS"
                         and out.move in ("answers", "more_info") and (mv.also_says_more or mv.about_patients))
        if told_with_yes:
            # placed only when the reply is ABOUT patients: on 'yes that's him. He's keen on INLEXZO, but ...' the placement
            # took 'him' for a patient and the walk asked whether the doctor was proceeding 'for that case'
            opened = set()
            if mv.about_patients:
                out.placement = self.placement(self.tree.canonical("opener_broad"), reply)
                opened = {c.phase for c in out.placement.cases} | set(out.placement.flags)
            hits = self._route_raw(self.tree.open_topics(record.asked + [node_id, "opener_broad"], opened), reply)
        elif at_opener and out.placement is not None:
            # The opening narrative is where reps volunteer the most ("...and the main barrier he raised is
            # X"): filed against the branches the narrative itself opens.
            opened = {c.phase for c in out.placement.cases} | set(out.placement.flags)
            hits = self._route_raw(self.tree.open_topics(record.asked + [node_id], opened), reply)
        elif out.move not in ("answers", "more_info"):
            hits = []
        # A CLOSED question (yes / no, proceeding / delaying ...) still hears the REST of the reply: 'yes, and he also asked
        # for samples' said to 'shall I close the note?' was a yes - and the samples were lost.
        # ...and so does the answer to a documented barrier that brings up a NEW patient ('still pending for one patient -
        # and she has identified a new eligible patient'): the patient is visit news, even when `move` reads it as the
        # answer. Routed, restated and said back with the status (engine `_barrier_said_back`).
        news = mv.also_says_more or (node_id.startswith("account_barrier_") and out.about_patients)
        if (walking and not open_question and node is not None and node.outcomes and news
                and out.move == "answers"):
            settled = record.asked + [node_id] + record.volunteered
            still = tuple(n for n in record.unanswered + [record.reask] if n and n != node_id)
            hits = self._route_raw(self.tree.open_topics(settled, record.present(), still), reply)
            out.says_more = True
        others = [f for f in hits if f.node != node_id][:3]
        f_kind = pool.submit(self.asks_about, question, reply) if out.move == "question" else None
        known_patients = node is not None and node.describes_patients      # the reply is ABOUT patients on record
        corrects = out.move == "correction" or (node_id == "close" and out.outcome != "yes")
        replace = walking and ((out.about_patients and not known_patients and out.move in ("answers", "more_info")) or corrects)
        f_checks = [pool.submit(self._makes_pointless, f) for f in others]        # skipping a question: a second look
        f_place = pool.submit(self.placement, question, reply, record.summary()) if replace else None
        # A correction is filed against the question it CORRECTS, so the note (and the recap read back before
        # closing) carries the corrected words - "I've corrected that" with the old site still in the recap.
        f_fix = None
        amends = node_id == "close" and out.outcome != "yes" and out.move in ("answers", "more_info")
        if (out.move == "correction" or amends) and walking:
            # a documented barrier answered up front is a recorded answer like any other: a correction can reach it
            recorded = {nid: self.tree.node(nid).topic for nid in record.said
                        if (nid not in self.tree.frame or nid.startswith("account_barrier_"))
                        and self.tree.node(nid) is not None and self.tree.node(nid).topic}
            f_fix = pool.submit(self._route_raw, recorded, reply) if recorded else None
        say_back = " ".join(f.quote for f in others) or (reply if (out.move in ("more_info", "correction") or out.says_more
                                                                   or told_with_yes) else "")
        if say_back == reply and news and node_id.startswith("account_barrier_") and out.outcome:
            # Only the NEWS is restated: the status is said by its own line. Restating the whole mixed reply ('still pending
            # for one patient. Doctor has identified a patient who is eligible') merged the two - live, 'Eligibility for
            # Inlexzo is still pending for one patient' - and that passed the faithfulness check 1 time in 3.
            rest = _without(reply, self._outcome_quote(node, question, reply))
            say_back = rest if rest != reply and len(_WORD.findall(rest.lower())) >= 4 else ""
        f_reflect = restate(say_back) if say_back else None
        out.filed = [f for f, ok in zip(others, f_checks) if ok.result()]
        # A volunteered answer to a question whose follow-ups DEPEND on the answer ('he chose cystectomy, that is final'):
        # which outcome it states is read too, else the walk would go on as if nothing had been decided.
        f_out = {}
        for f in out.filed:
            n = self.tree.node(f.node)
            if n is not None and (n.outcomes or n.tells):
                q = re.sub(r"\{\w+\}", "the doctor", n.ask[0])
                f_out[f.node] = pool.submit(self.outcome, n, q, f.quote, n.outcomes or n.tells)
        if f_fix is not None:
            out.filed = f_fix.result()[:2]
        out.filed_outcomes = {k: v for k, v in ((k, fut.result()) for k, fut in f_out.items()) if v}
        if f_place is not None:
            placed = f_place.result()
            if corrects and not out.about_patients:
                # A correction that is not ABOUT patients may only correct a COUNT (proved by its quote): live, 'sorry, he
                # tries another product first, due to cost' re-placed 'one or two patients in mind' as eligible with the
                # decision open, and the bot asked whether the doctor was proceeding with that case.
                placed.cases, placed.flags = [], []
            out.placement = placed
        if f_kind is not None:
            out.asks_about = f_kind.result()
        if f_reflect is not None:
            if others and len(out.filed) != len(others):                          # say back only what was KEPT
                kept = " ".join(f.quote for f in out.filed) or (reply if out.move in ("more_info", "correction") else "")
                out.reflection = restate(kept).result() if kept else ""
            else:
                out.reflection = f_reflect.result()
        if open_question:
            out.addresses_asked = f_answers.result()
            # Tried and REMOVED (2026-09-19): 'its words were wholly filed under another question, so it did not answer this
            # one'. Measured on the answers bank it caught 3 points more out-of-step replies (79 -> 82%) and rejected 7.5
            # points more REAL answers (99.1 -> 91.6%); on the script gate it re-asked real two-part answers.
            # `move` is left as it was READ: fold() decides what an unanswered question means, and a cut-off
            # reply ("Now,") must still reach its clarification - it answers nothing by definition.
            if not out.addresses_asked and out.move == "answers":
                if not out.reflection:
                    out.reflection = restate(" ".join(f.quote for f in out.filed) or reply).result()
        out.ms = int((time.perf_counter() - t0) * 1000)
        return out
