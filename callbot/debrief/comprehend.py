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

import hashlib
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional, Type

from pydantic import BaseModel

from callbot.debrief.record import (MATCH_VERDICTS, AnswersReading, FaithReading, MatchReading, StatedReading, EventsReading, Filed, IdentityReading, MoveReading, OutcomeReading,
                                    PlacementReading, RouteReading, SaidFact, SaidReading, TurnReading, VisitRecord)
from callbot.debrief.tree import DebriefTree, Node

_CONTEXT = ("You read ONE reply from a pharmaceutical sales rep who is logging a visit to a urologist "
            "about INLEXZO (a bladder-cancer therapy used after BCG failure). ")
_IDENTITY_INTAKE = ("id_who", "id_name", "id_spell_last", "id_city_state", "other_hcps_names")
_WORD = re.compile(r"[a-z0-9]+")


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
# Sized by `apps/filing_eval` on its REAL input (what routing proposes while replaying the domain scripts; only ~15%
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


class Comprehender:
    """Scoped readings with the CLASSIFIER-role model, cached on disk by prompt - replaying the
    domain scripts again costs nothing unless the tree text that built the prompt changed."""

    def __init__(self, llm, tree: DebriefTree, cache_path: Optional[str] = ".debrief_cache/readings.jsonl",
                 speaker=None, guard=None) -> None:
        self._llm, self._speaker, self.tree = llm, speaker or llm, tree
        self._guard = guard            # the compliance output guard: text -> text with claim sentences removed
        self._lock = threading.Lock()
        self._cache: dict[str, dict] = {}
        self._path = Path(cache_path) if cache_path else None
        if self._path and self._path.exists():
            for line in self._path.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                    self._cache[row["k"]] = row["v"]
                except Exception:
                    continue
        self.calls = self.hits = 0
        self._pool = ThreadPoolExecutor(max_workers=32)        # the readings of one reply run side by side

        self._events_system = (
            _CONTEXT + "Report ONLY whether the reply does one of these things. Usually it does none.\n"
            + _lines({e.id: e.means for e in tree.events.values() if e.read_by == "events"})
            + "\nFor patient_identifier also copy the identifying words into identifier_quote; if you cannot "
            "point at such words, it is not one.\nUse only the ids above. Return JSON.")
        self._move_system = (
            _CONTEXT + "Say what the reply DOES in the conversation - one id:\n" + _lines(tree.moves)
            + "\nalso_says_more: the reply answers the question AND adds other information about the visit.\n"
            "about_patients: the reply brings up a patient, or group of patients, that was NOT mentioned before "
            "in this call ('oh, and there is another patient they are evaluating'). More detail about a "
            "patient already being discussed is NOT this.\n"
            "`answers` means the reply addresses WHAT THE QUESTION WAS ABOUT - a short or negative answer, or "
            "'I don't know', still does. Information about something else, however relevant to the visit, is "
            "`more_info`. Return JSON.")
        self._placement_system = (
            _CONTEXT + "The rep is describing this HCP's patients. Place them on the treatment pathway.\n"
            "cases: one entry per patient, or per group of patients in the same state - who (a few of the "
            "rep's words), count when stated, and phase:\n" + _lines(tree.case_phases())
            + "\n  Eligibility decides between U and B: a patient described as BCG-unresponsive, post BCG "
            "failure or after BCG failure IS eligible - B (or later), even when the rep calls them "
            "'possible' or says something is 'under review'. A patient 'identified' for INLEXZO is B. One "
            "being scheduled, ready to go or decided is C. One who has started, is active or on treatment "
            "is M. U is ONE SPECIFIC additional patient 'being evaluated', or one still on BCG, about whom "
            "nothing says they are BCG-unresponsive yet.\nflags - ids that hold:\n" + _lines(tree.flags)
            + "\n  Vague possible or future patients are the `prospects` flag, never a case.\n"
            "identified / started: patient counts when stated; if the rep corrects a number, the corrected one.\n"
            "count_retracted: true when the rep says a count given earlier was WRONG without giving a new number.\n"
            "Report only what the reply says. Return JSON.")
        self._identity_system = (
            _CONTEXT + "Copy who they met: hcp_name, last_name, account, location - exactly as said, \"\" when absent. When the "
            "rep SPELLS a name letter by letter, write the name those letters make ('s-h-a-h' -> Shah). "
            "other_names = every OTHER physician the rep names besides the one visited. "
            "has_first_and_last_name is true only when BOTH a first and a last name of a person are given "
            "(\"Dr. Lawrence Kim\", \"Michael Patel\"); an account or a city alone is not a name. Return JSON.")
        self.second_look_system = SECOND_LOOK_SYSTEM
        self.answers_system = ANSWERS_SYSTEM          # swappable: sized by apps/answers_eval
        self._reflect_system = (
            "A sales rep just told a note-taking assistant something about a visit. Write the assistant's "
            "acknowledgement: ONE short clause (at most 14 words) that restates the rep's point in plain "
            "words, starting with 'Noted - '. No question. No advice. No new fact. No medical claim. NEVER "
            "include any person's name - say 'the doctor', 'a patient', 'the practice'.")

    # ---- plumbing ----
    def _call(self, system: str, user: str, model: Type[BaseModel]) -> BaseModel:
        key = hashlib.sha1((model.__name__ + "\n" + system + "\n" + user).encode("utf-8")).hexdigest()
        with self._lock:
            hit = self._cache.get(key)
        if hit is not None:
            self.hits += 1
            return model(**hit)
        self.calls += 1
        with _FAIL_LOCK:
            FAILURES["calls"] += 1
        try:
            out = self._llm.complete(system=system, messages=[{"role": "user", "content": user}], response_model=model)
            if isinstance(out, str):
                out = json.loads(out)
            if isinstance(out, list):                  # a bare JSON list for a reading whose only list is its payload
                lists = [k for k, f in model.model_fields.items() if "list" in str(f.annotation).lower()]
                out = {lists[0]: out} if lists else {}
            reading = out if isinstance(out, model) else model(**out)
        except Exception as exc:
            _failed(exc)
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
        say it. Sized by `apps/facts_eval`: 28 invented per 100 replies with fuzzy facts, 9 with literal ones,
        6.5 once the negated forms had their own items, and the second look takes it from there.
        `known`: facts already on record are not looked at again."""
        if not self.tree.facts:
            return []
        system = (_CONTEXT + "From the list below, return what the REP SAYS in this reply - each with the rep's exact words. "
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
        'I only have two minutes' is short of time. Sized by the sealed kinds of `apps/deviation_random`."""
        system = ("A sales rep is dictating visit notes to a voice assistant.\n"
                  "outcome = \"ASKS_TO_WAIT\": the rep asks the ASSISTANT to wait, hold on or give them a moment, and the reply "
                  "ends there. Saying WHY they need the moment ('I'm pulling over', 'let me find the page', 'another call is "
                  "coming in') or that they will be ready afterwards still ends there - also when it comes with a 'yes'.\n"
                  "outcome = \"GOES_ON\": no such request is made to the assistant; or after asking for a moment the rep goes on, "
                  "in the same reply, to REPORT something about the visit; or it is someone ELSE who was told to wait; or the rep "
                  "is only short of time; or the rep wants to END the call; or the rep is asking the assistant a QUESTION or to repeat "
                  "something ('wait, say that again'). Return JSON.")
        return self._call(system, f'The rep said: "{reply}"', OutcomeReading).outcome.strip().upper() == "ASKS_TO_WAIT"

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
        if any(c.phase == "U" for c in got.cases) and not self._speaks_of_a_patient(reply):
            got.cases = [c for c in got.cases if c.phase != "U"]
        return got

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
        value it returns must be the rep's own words. Sized by `apps/identity_eval`."""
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
        that counts. Sized by `apps/outcome_eval` on replies the large model wrote (hypotheticals, reversals, someone
        else's situation): without proof 6.5% invented on the dev bank."""
        options = options or node.outcomes
        system = (_CONTEXT + f"The assistant's question was about: {node.topic}.\n"
                  "Which ONE of these does the reply STATE as how things stand NOW?\n" + _lines(options)
                  + "\nJudge the FINAL situation: something planned and then cancelled, or decided and then reversed, counts as "
                  "where it ENDED. A hypothetical ('if ...', 'would', 'might', 'once they ...') states NONE of them, and neither "
                  "does the situation of a different doctor, account or patient. First copy the rep's exact words that state it "
                  "(`quote`), then give its id (`outcome`). Return \"\" for both when the reply states none of them clearly. "
                  "Never guess.")
        got = self._call(system, self._exchange(question, reply), StatedReading)
        return got.outcome if got.outcome in options and _in_reply(got.quote, reply) else ""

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
        system = ("A sales rep answered a question about barriers or challenges. outcome = \"BARRIER\" if their words "
                  "name any barrier, delay, concern or open issue. outcome = \"NOTHING_RAISED\" if they say there is "
                  "none, or nothing new. Return JSON.")
        return self._call(system, f'The rep said: "{text}"', OutcomeReading).outcome.strip().upper() != "NOTHING_RAISED"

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
            if not text or "?" in text or len(text.split()) > 30:
                continue
            if self._guard is not None and self._guard(text) != text:
                continue
            if self._faithful(words, text):
                return text.rstrip(".")
        return ""

    def _faithful(self, words: str, summary: str) -> bool:
        system = ("A summary of what a sales rep said will be read back to them and stored in a call log. First write what, if "
                  "anything, the summary says that the rep did NOT say, or says differently: a number, a date, a place, a name, a "
                  "'not', who did what - or the rep's UNCERTAINTY turned into a fact ('I believe he has one coming' restated as "
                  "'he has one coming'; 'wants to' restated as 'plans to' or 'will'). outcome = \"FAITHFUL\" if there is nothing "
                  "of the kind - leaving details out is fine. outcome = \"CHANGES_OR_ADDS\" otherwise. Return JSON.")
        user = f'The rep said: "{words}"\nThe summary: "{summary}"'
        return self._call(system, user, FaithReading).outcome.strip().upper() == "FAITHFUL"

    # ---- one reply ----
    def _route_raw(self, topics: dict[str, str], reply: str) -> list[Filed]:
        """The routing reading alone (the rep's exact words checked, no second look yet)."""
        if not topics:
            return []
        system = (_CONTEXT + "For each topic below that the reply PLAINLY "
                  "speaks to, give the topic id and the rep's exact words - ONLY the sentence or clause that speaks to "
                  "that topic, never the whole reply when only part of it does. The test: if the assistant later "
                  "asked about that topic, would the rep say 'I just told you'? Only then. Never infer.\n"
                  + _lines(topics) + "\nReturn JSON; `filed` is [] when none apply.")
        got = self._call(system, f"Rep said: \"{reply}\"\n\nReturn the JSON.", RouteReading)
        return [f for f in got.filed if f.node in topics and _in_reply(f.quote, reply)]

    def read(self, node_id: str, question: str, reply: str, record: VisitRecord) -> TurnReading:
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
        walking = "opener_broad" in record.asked and not at_opener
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
        out.move, out.also_says_more, out.about_patients = mv.move, mv.also_says_more, mv.about_patients
        scoped = f_scoped.result() if f_scoped is not None else None
        if at_opener:
            out.placement = scoped
        elif isinstance(scoped, str):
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

        # ---- wave 2: only when the reply did more than answer ----
        if at_opener and out.placement is not None:
            # The opening narrative is where reps volunteer the most ("...and the main barrier he raised is
            # X"): filed against the branches the narrative itself opens.
            opened = {c.phase for c in out.placement.cases} | set(out.placement.flags)
            hits = self._route_raw(self.tree.open_topics(record.asked + [node_id], opened), reply)
        elif out.move not in ("answers", "more_info"):
            hits = []
        # A CLOSED question (yes / no, proceeding / delaying ...) still hears the REST of the reply: 'yes, and he also asked
        # for samples' said to 'shall I close the note?' was a yes - and the samples were lost.
        if (walking and not open_question and node is not None and node.outcomes and mv.also_says_more
                and out.move == "answers"):
            settled = record.asked + [node_id] + record.volunteered
            still = tuple(n for n in record.unanswered + [record.reask] if n and n != node_id)
            hits = self._route_raw(self.tree.open_topics(settled, record.present(), still), reply)
            out.says_more = True
        others = [f for f in hits if f.node != node_id][:3]
        known_patients = node is not None and node.describes_patients      # the reply is ABOUT patients on record
        replace = walking and ((out.about_patients and not known_patients and out.move in ("answers", "more_info"))
                               or out.move == "correction" or (node_id == "close" and out.outcome != "yes"))
        f_checks = [pool.submit(self._makes_pointless, f) for f in others]        # skipping a question: a second look
        f_place = pool.submit(self.placement, question, reply, record.summary()) if replace else None
        # A correction is filed against the question it CORRECTS, so the note (and the recap read back before
        # closing) carries the corrected words - "I've corrected that" with the old site still in the recap.
        f_fix = None
        amends = node_id == "close" and out.outcome != "yes" and out.move in ("answers", "more_info")
        if (out.move == "correction" or amends) and walking:
            recorded = {nid: self.tree.node(nid).topic for nid in record.said
                        if nid not in self.tree.frame and self.tree.node(nid) is not None and self.tree.node(nid).topic}
            f_fix = pool.submit(self._route_raw, recorded, reply) if recorded else None
        say_back = " ".join(f.quote for f in others) or (reply if (out.move in ("more_info", "correction") or out.says_more) else "")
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
            out.placement = f_place.result()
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
