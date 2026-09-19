"""The visit record: everything known about this visit. State is WHAT IS KNOWN, never a position.

What the bot asks next is computed from this record by walking the debrief tree (policy.py).
The record keeps the rep's OWN WORDS against every node - asked or volunteered - and whatever
the tree has no place for under `unscripted`. That is the log.
"""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field

CASE_PHASES = ("U", "B", "C", "M", "D")


class Case(BaseModel):
    """One patient, or a group of patients in the same state, placed on the tree's phases."""
    who: str = Field("", description="a few of the rep's words: 'the patient on hold', '2nd patient'")
    phase: str = Field("", description="U | B | C | M | D")
    count: Optional[int] = None


# ---- what the model reports. Each is small and is asked for on its own. ----

class EventsReading(BaseModel):
    events: list[str] = Field(default_factory=list, description="ids from the list; [] is normal")
    identifier_quote: str = Field("", description="ONLY for patient_identifier: the exact words that identify the patient")


class MoveReading(BaseModel):
    move: str = Field("answers", description="one id from the list")
    also_says_more: bool = Field(False, description="the reply answers the question AND adds other visit information")
    about_patients: bool = Field(False, description="the reply mentions a patient, or group of patients, NOT mentioned before in this call")


class PlacementReading(BaseModel):
    cases: list[Case] = Field(default_factory=list)
    flags: list[str] = Field(default_factory=list, description="ids from the flag list")
    identified: Optional[int] = Field(None, description="patients identified, when a count is stated (the corrected number)")
    started: Optional[int] = Field(None, description="patients already started, when a count is stated")
    count_retracted: bool = Field(False, description="the rep says a patient COUNT given earlier was WRONG, without giving a new number")


class OutcomeReading(BaseModel):
    outcome: str = Field("", description='one id from the list, or "" when the reply states none of them')


class AnswersReading(BaseModel):
    """Field ORDER matters: the model names what the reply is about BEFORE it labels it."""
    reply_is_about: str = Field("", description="a few words: the subject the reply speaks to")
    outcome: str = Field("", description="one of the two labels named in the instruction")


class FaithReading(BaseModel):
    """Field ORDER matters: what differs is written BEFORE the label, and '' is a normal answer."""
    differs: str = Field("", description="what the summary says that the rep did NOT say, or says differently; '' when nothing does")
    outcome: str = Field("", description="FAITHFUL or CHANGES_OR_ADDS")


class StatedReading(BaseModel):
    """Field ORDER matters: the words that state it come BEFORE the label, and '' is a normal answer."""
    quote: str = Field("", description="the rep's exact words that STATE it; '' when the reply states none of them")
    outcome: str = Field("", description='one id from the list, or "" when the reply states none of them')


MATCH_VERDICTS = ("CONFIRMS", "SAME_DOCTOR_OTHER_PLACE", "OTHER_DOCTOR", "REJECTS_NO_DETAIL", "UNCLEAR")


class MatchReading(BaseModel):
    """What the rep's reply to a roster match MEANS. Field order: what differs is written before the verdict."""
    doctor: str = Field("", description="ONLY if the rep says they met a DIFFERENT doctor: that doctor's name as said, else ''")
    account: str = Field("", description="ONLY if the rep gives a DIFFERENT account / practice / hospital than offered: its name as said, else ''")
    location: str = Field("", description="ONLY if the rep gives a DIFFERENT city, office or site than offered: as said, else ''")
    verdict: str = Field("UNCLEAR", description="one of the verdicts named in the instruction")


class IdentityReading(BaseModel):
    hcp_name: str = Field("", description="the doctor's name exactly as said, if any")
    last_name: str = Field("", description="the doctor's LAST name when it can be told ('Shah' from 'Dr. Shah'), else ''")
    other_names: list[str] = Field(default_factory=list, description="every OTHER physician the rep names, one full name per item; [] is normal")
    has_first_and_last_name: bool = False
    account: str = ""
    location: str = ""


class Filed(BaseModel):
    node: str = Field("", description="a topic id from the list")
    quote: str = Field("", description="the rep's exact words that speak to that topic")


class SaidFact(BaseModel):
    fact: str = Field("", description="an id from the list")
    quote: str = Field("", description="the rep's exact words that say it")


class SaidReading(BaseModel):
    said: list[SaidFact] = Field(default_factory=list, description="[] is normal")


class RouteReading(BaseModel):
    filed: list[Filed] = Field(default_factory=list, description="[] when the reply speaks to none of the listed topics")


class TurnReading(BaseModel):
    """Everything read from one reply (the union of the scoped readings that were needed)."""
    events: list[str] = Field(default_factory=list)
    acted: list[str] = Field(default_factory=list)   # the events the call ACTED on (a follow-up is asked)
    move: str = "answers"
    also_says_more: bool = False
    about_patients: bool = False
    placement: Optional[PlacementReading] = None
    outcome: str = ""
    tells: str = ""                       # an OPEN question's answer, also read against the node's `tells`
    says_more: bool = False               # a CLOSED question's reply that says more than its answer
    waits: bool = False                   # when the reply ends, the rep is still asking the assistant to wait
    filed_outcomes: dict[str, str] = Field(default_factory=dict)   # a volunteered answer to a question WITH outcomes: which one
    identity: Optional[IdentityReading] = None
    match: Optional[MatchReading] = None  # the reply to the roster match (or to 'what should I change?'), by meaning
    filed: list[Filed] = Field(default_factory=list)
    said: list[SaidFact] = Field(default_factory=list)   # facts the reply states, each with the rep's words as proof
    changed_record: bool = False          # a correction that really changed something
    addresses_asked: bool = True          # the reply speaks to the question that was asked
    reflection: str = ""                  # the short restatement, when the reply did more than answer
    ms_wave1: int = 0
    ms: int = 0                           # wall-clock of reading this reply


def _as_written(text: str) -> str:
    """A name typed in lower case is said back the way it is written: 'shah gouse' -> 'Shah Gouse'."""
    text = (text or "").strip()
    return " ".join(w[:1].upper() + w[1:] for w in text.split()) if text and text == text.lower() else text


class Identity(BaseModel):
    hcp_name: str = ""
    last_name: str = ""                   # as the rep gave it ('Dr. Shah', or spelled out) - what 'Doctor X' is built from
    has_first_and_last_name: bool = False
    account: str = ""
    location: str = ""
    confirmed: bool = False
    # THE REP'S WORD WINS. The roster is a lookup aid: when the rep says the match is wrong, what they say replaces it
    match_rejected: bool = False
    gave_detail: bool = False             # ...and they said what is different (a doctor, an account, a place)
    doctor_changed: bool = False          # a different doctor than the roster match: nobody's record may be written
    roster: str = ""                      # what the roster had, kept for the call log
    roster_doctor: str = ""               # the match as OFFERED (the rep's reply is read against exactly this)
    roster_account: str = ""
    roster_location: str = ""

    def who(self) -> str:
        name = _as_written(self.hcp_name)
        return name if not name or name.lower().startswith(("dr", "doctor")) else f"Dr. {name}"

    def surname(self) -> str:
        words = self.hcp_name.replace("Dr.", " ").replace("Doctor", " ").split()
        return _as_written(self.last_name or (words[-1] if words else ""))

    def where(self) -> str:
        account, location = _as_written(self.account), _as_written(self.location)
        return f"{account} in {location}" if account and location else (account or location)


class VisitRecord(BaseModel):
    rep_name: str = ""
    ready: Optional[bool] = None
    identity: Identity = Field(default_factory=Identity)
    cases: list[Case] = Field(default_factory=list)           # the rep's patients, placed on the tree
    flags: list[str] = Field(default_factory=list)
    identified: Optional[int] = None
    started: Optional[int] = None
    asked: list[str] = Field(default_factory=list)            # nodes asked, in order
    passed: list[str] = Field(default_factory=list)           # replay only: proposed, never asked by the script
    outcomes: dict[str, str] = Field(default_factory=dict)    # node -> which of its outcomes the rep stated
    said: dict[str, list[str]] = Field(default_factory=dict)  # node -> the rep's own words
    volunteered: list[str] = Field(default_factory=list)      # nodes the rep spoke to before being asked
    facts: dict[str, list[str]] = Field(default_factory=dict) # what the rep SAID that a question may build on -> the words
    unscripted: list[str] = Field(default_factory=list)       # visit information the tree has no place for
    corrections: list[str] = Field(default_factory=list)
    corrected: list[str] = Field(default_factory=list)     # nodes whose latest words are a correction
    reask: str = ""                                           # a node asked but not answered: asked once more
    reask_free: bool = False                                  # ...because the rep asked / drifted / corrected, not evaded
    reasked: list[str] = Field(default_factory=list)
    unanswered: list[str] = Field(default_factory=list)
    not_asked: list[str] = Field(default_factory=list)        # no wording of it could be said honestly (never: 'not answered')
    others: list[dict] = Field(default_factory=list)          # other physicians the rep named: {name, matched (None = not looked up)}
    events_open: list[str] = Field(default_factory=list)
    events_seen: list[str] = Field(default_factory=list)
    event_words: dict[str, list[str]] = Field(default_factory=dict)   # event -> the replies that raised it (same one again?)
    wants_to_stop: bool = False
    reopen: bool = False                                      # the rep did not confirm the recap
    closed: bool = False

    def present(self) -> set[str]:
        """What the tree's `applies` / flag conditions are tested against."""
        return {c.phase for c in self.cases} | set(self.flags)

    def place(self, p: PlacementReading, known_flags: dict[str, str], merge: bool = False) -> None:
        """Put the rep's patients on the tree. `merge`: a later remark or a correction ADDS to the
        picture (a new patient, a new count) instead of replacing what the opener established."""
        cases = [c for c in p.cases if c.phase in CASE_PHASES]
        # Stated counts are patients too: "4 identified, 1 started" puts one on treatment and three
        # not yet started - but only when the model placed nobody beyond those on treatment, so an
        # "additional patient being evaluated" it DID place is never overwritten by arithmetic.
        if (not merge and p.identified is not None and p.started is not None and p.identified > p.started
                and not any(c.phase in ("U", "B", "C") for c in cases)):
            if p.started > 0 and not any(c.phase == "M" for c in cases):
                cases.append(Case(who="already started", phase="M", count=p.started))
            cases.append(Case(who="identified, not started yet", phase="B", count=p.identified - p.started))
        if merge:
            have = {c.phase for c in self.cases}
            self.cases += [c for c in cases if c.phase not in have]
        elif cases:
            self.cases = cases
        for f in p.flags:
            if f in known_flags and f not in self.flags:
                self.flags.append(f)
        if p.count_retracted and p.identified is None:
            self.identified = None                   # 'not 2 identified' with no new number: the old count is not read back
        self.identified = p.identified if p.identified is not None else self.identified
        self.started = p.started if p.started is not None else self.started

    def stage(self, persist: dict) -> str:
        """The Flow NBQ stage to persist for this HCP: the most advanced phase any patient is in, refined
        by the decision the rep reported. Derived from the record - never asked."""
        phases = {c.phase for c in self.cases}
        stage = next((persist.get("stage_by_phase", {}).get(ph) for ph in persist.get("order", []) if ph in phases), "")
        if not stage:
            return persist.get("no_patients", "") if ("no_current_patients" in self.flags or "prospects" in self.flags) else ""
        if not phases & {"M", "C"}:                      # an eligible patient: the reported decision refines it
            for node, by in (persist.get("by_outcome") or {}).items():
                stage = by.get(self.outcomes.get(node, ""), stage)
        return stage

    def recap_words(self, node: str) -> str:
        """What the rep said on that question, for the recap: a CORRECTION replaces what it corrects; otherwise the first
        thing they said on it stands."""
        said = self.said.get(node) or [""]
        return said[-1] if node in self.corrected else said[0]

    def recap(self, spec: dict, summaries: Optional[dict] = None) -> str:
        """What is read back before closing - who, the patients, then a few key answers in the rep's own
        first sentence. Nothing here is generated."""
        import re as _re
        who = " at ".join(x for x in (self.identity.who(), _as_written(self.identity.account)) if x)
        parts = [x for x in (who, self.summary()) if x]
        for node, label in list((spec.get("nodes") or {}).items()):
            if self.said.get(node) and len(parts) < 2 + int(spec.get("max_items", 4)):
                # a CORRECTION replaces what it corrects; otherwise the first thing the rep said on it stands
                kept: list[str] = []
                words = self.recap_words(node)
                if (summaries or {}).get(node):                 # a long answer, restated faithfully (engine.summaries)
                    parts.append(f"{label[:1].upper()}{label[1:]}: {summaries[node]}")
                    continue
                for sentence in _re.split(r"(?<=[.!?])\s+", words.strip()):
                    if kept and len(" ".join(kept + [sentence]).split()) > int(spec.get("max_words", 28)):
                        break
                    kept.append(sentence)
                parts.append(f"{label[:1].upper()}{label[1:]}: {' '.join(kept).rstrip('.')}")
        if "adverse_event" in self.events_seen:
            parts.append("An adverse event came up" + (f": {self.said['ae_reported'][-1].rstrip('.')}" if self.said.get("ae_reported") else ""))
        if self.unscripted:
            n = len(self.unscripted)
            parts.append(f"I also noted {n} other point{'s' if n > 1 else ''} you mentioned")
        return ". ".join(parts) + "." if parts else ""

    def summary(self) -> str:
        """The patients as recorded, in the rep's words - what a recap reads back."""
        counts = ", ".join(f"{v} {k}" for k, v in (("identified", self.identified), ("started", self.started)) if v is not None)
        # with counts on record the groups they describe are not repeated; a patient still being evaluated is
        who = [c.who for c in self.cases if c.who and (not counts or c.phase == "U")]
        return "; ".join(x for x in [counts] + who if x)
