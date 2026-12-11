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
    # the words come BEFORE the numbers: a count is a claim about the visit like any other, and needs the rep's own proof
    identified_quote: str = Field("", description="the rep's exact words that STATE how many patients are identified; '' if they state no such count")
    identified: Optional[int] = Field(None, description="that count (the corrected number); null when identified_quote is ''")
    started_quote: str = Field("", description="the rep's exact words that STATE how many have already started; '' if they state no such count")
    started: Optional[int] = Field(None, description="that count; null when started_quote is ''")
    count_retracted: bool = Field(False, description="the rep says a patient COUNT given earlier was WRONG, without giving a new number")


class OutcomeReading(BaseModel):
    outcome: str = Field("", description='one id from the list, or "" when the reply states none of them')


class AnswersReading(BaseModel):
    """Field ORDER matters: the model names what the reply is about BEFORE it labels it."""
    reply_is_about: str = Field("", description="a few words: the subject the reply speaks to")
    outcome: str = Field("", description="one of the two labels named in the instruction")


class TaskCheckReading(BaseModel):
    """Whether a pre-call to-do is the same task the rep described. The change is written before the label."""
    changes: str = Field("", description="what the to-do changes or adds; '' when nothing")
    outcome: str = Field("", description="SAME_TASK or CHANGES_TASK")


class FaithReading(BaseModel):
    """Field ORDER matters: what differs is written BEFORE the label, and '' is a normal answer."""
    differs: str = Field("", description="what the summary says that the rep did NOT say, or says differently; '' when nothing does")
    lead_in: str = Field("", description="the words with which the summary attributes this to the rep ('you said', 'as you "
                                         "noted', 'from what you shared'); '' when it simply states the point")
    outcome: str = Field("", description="FAITHFUL or CHANGES_OR_ADDS")


def _days_since(day: str) -> int:
    """Whole days between a YYYY-MM-DD date and today; a huge number when the date is missing or unreadable."""
    from datetime import date as _date
    try:
        y, m, d = (int(x) for x in (day or "").split("-"))
        return (_date.today() - _date(y, m, d)).days
    except Exception:
        return 10 ** 6


class FileEntry(BaseModel):
    """One fact on file, with where it came from. Provenance is not decoration: the bot says these words back to a rep, so
    it must know whose words they were, from which call, and how old they are."""
    words: str = ""          # the rep's own words, verbatim - what makes saying it back checkable
    restated: str = ""       # the ONLY form the bot may speak: short, checked, made after the call ('' = say nothing)
    as_of: str = ""          # the date of the call it came from
    rep_id: str = ""         # who logged it: 'you' only when it is this rep
    call: str = ""           # interaction id

    def fresh(self, days: int) -> bool:
        return days <= 0 or _days_since(self.as_of) <= days


class OpenItem(FileEntry):
    """Something left unfinished at the last call - the thing a rep expects a colleague to remember."""
    kind: str = ""          # barrier | commitment | support | scheduling | ae_followup
    node: str = ""          # the question it was recorded under
    contact: str = ""       # who at the account it goes through, e.g. 'the office manager, Maureen'; '' = the doctor


class OnFile(BaseModel):
    """The state of play for one HCP x product, left by the calls before this one (`store.get_visit_state`).

    EXPECTATIONS, never answers: nothing here is treated as something the rep said in THIS call, and the rep's word always
    wins. It exists so a question with an answer on file is asked as a confirmation ('Last time you logged 4 identified and
    1 started - what changed since the earlier count?') instead of being extracted again from free narrative."""
    schema_version: int = 1                                    # a reader that does not know a version leaves the file alone
    version: int = 0                                           # writes so far - two calls at once cannot silently drop one
    as_of: str = ""                                            # the date of the most recent call
    from_call: str = ""                                        # its interaction id
    rep_id: str = ""                                           # the rep on that call
    visits: int = 0
    stage: str = ""
    identified: Optional[int] = None
    started: Optional[int] = None
    counts_as_of: str = ""                                     # when the counts were last confirmed (they age fastest)
    counts_rep: str = ""
    cases: list[Case] = Field(default_factory=list)
    outcomes: dict[str, str] = Field(default_factory=dict)     # question -> the outcome recorded then
    said: dict[str, FileEntry] = Field(default_factory=dict)   # question -> what was answered, with its provenance
    open_items: list[OpenItem] = Field(default_factory=list)
    others: list[dict] = Field(default_factory=list)           # other physicians named at the account
    # The latest pre-call plan for this HCP x product: {as_of, rep_id, call, items: [{kind, text, words}]}.
    # Written by the pre-call prep (callbot/precall/); the debrief does not read it.
    plan: dict = Field(default_factory=dict)

    def counts_fresh(self, days: int) -> bool:
        return days <= 0 or _days_since(self.counts_as_of or self.as_of) <= days

    def mine(self, rep_id: str, entry_rep: str) -> bool:
        """'you logged' only for this rep's own words; another rep's are said as the account's last call."""
        return bool(rep_id) and entry_rep == rep_id

    def counts(self) -> str:
        """'4 identified, 1 started' - '' when no count is on file."""
        parts = [f"{self.identified} identified" if self.identified is not None else "",
                 f"{self.started} started" if self.started is not None else ""]
        return ", ".join(p for p in parts if p)


class HeardReading(BaseModel):
    """What the rep has ALREADY said, anywhere in the call, that speaks to ONE upcoming question. Field ORDER matters: the
    rep's words come BEFORE the label, and '' is a normal answer."""
    rep_words: str = Field("", description="the rep's own words, copied from the conversation, that SPEAK TO what this question asks "
                                           "for; '' when the rep has not spoken to it at all")
    # restated comes BEFORE the judgement of what is missing: written after it, the restatement picked up the model's own
    # remark ('... but you do not yet know the specific step'), which the faithfulness check then rightly threw away
    restated: str = Field("", description="rep_words as the assistant says them back TO THE REP after 'You mentioned': one short "
                                          "clause, at most 14 words, lower-case start, no names; '' when rep_words is ''")
    still_missing: str = Field("", description="the specific information this question asks for that rep_words do NOT give - for a "
                                               "question with PARTS, the ids of the missing parts; '' when nothing is missing")
    gives: str = Field("", description="NOTHING, PART or ALL")


class PremiseReading(BaseModel):
    """Did the rep rule out what a question PRESUMES? The ruling words come BEFORE the label; '' is the normal answer."""
    confirming_words: str = Field("", description="the rep's own words, copied, that CONFIRM what the question presumes or speak of "
                                                  "it as real; '' when none do")
    ruling_words: str = Field("", description="the rep's own words, copied, that say the presumed thing is NOT the case; '' when none do")
    premise: str = Field("", description="STANDS or RULED_OUT")
    restated: str = Field("", description="ruling_words restated in ONE short clause (at most 14 words); no names; '' when none")


class NothingLeftReading(BaseModel):
    """The second look before a question is TAKEN as already answered. What the rep would SAY comes before the label: asking
    'what is still missing?' always has an answer in the abstract, and it overturned every 'that did not come up'."""
    would_say: str = Field("", description="what the rep would say if the assistant asked this question now")
    verdict: str = Field("", description="NOTHING_NEW or SOMETHING_NEW")


class EndsCallReading(BaseModel):
    """The second look before a reply ENDS the call (the one thing the bot cannot take back). The rep's words come first."""
    quote: str = Field("", description="the rep's exact words that ask to end the call now; '' when none do")
    verdict: str = Field("", description="ENDS_THE_CALL or GOES_ON")


class ActsOnReading(BaseModel):
    """Whether the rep will act on an item on file or only reports its status. The words come before the label."""
    words_say: str = Field("", description="what the rep's words say about the item, in a few words")
    verdict: str = Field("", description="WILL_ACT or STATUS_ONLY")


class RaisesItemReading(BaseModel):
    """Did the rep, unprompted, RAISE an item that is on the account's file? The rep's own words that state the problem
    come first (proof: they must be found in the reply), then the label."""
    quote: str = Field("", description="the rep's exact words that state the problem itself; '' if none")
    verdict: str = Field("", description="RAISES_THIS_ITEM or DOES_NOT")


class AboutItemReading(BaseModel):
    """The second look before a documented account barrier is passed over on EARLIER words: are they about THIS item?
    What the words are about comes BEFORE the label."""
    words_are_about: str = Field("", description="what the rep's words talk about, in a few words")
    verdict: str = Field("", description="ABOUT_THIS_ITEM or ABOUT_SOMETHING_ELSE")


class RulesOutReading(BaseModel):
    """The second look before a question is dropped as not applicable. What the words say comes BEFORE the label."""
    says_about_it: str = Field("", description="what the rep's words say about the presumed thing, in a few words")
    verdict: str = Field("", description="NOT_THE_CASE or STILL_POSSIBLE")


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
    asks_about: str = ""                  # move `question`: ABOUT_THE_QUESTION | REPEAT | WHAT_IS_RECORDED | OTHER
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
    """A name typed in lower case is said back the way it is written: 'shah gouse' -> 'Shah Gouse', 'dr.gary bose' ->
    'Dr. Gary Bose' (the bot's own speech; the log keeps the rep's words). A word in capitals or mixed case is left alone."""
    import re as _re
    text = (text or "").strip()
    m = _re.match(r"^(dr|doctor)\b\.?\s*(.*)$", text, _re.I)
    if m and m.group(2).strip():
        text = ("Dr." if m.group(1).lower() == "dr" else "Doctor") + " " + m.group(2).strip()
    return " ".join(w[:1].upper() + w[1:] if w.islower() else w for w in text.split())


class Identity(BaseModel):
    hcp_name: str = ""
    last_name: str = ""                   # as the rep gave it ('Dr. Shah', or spelled out) - what 'Doctor X' is built from
    has_first_and_last_name: bool = False
    account: str = ""
    location: str = ""
    confirmed: bool = False
    spelled: bool = False                 # the last name was SPELLED by the rep - 'sure' to the request spells nothing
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
    unscripted_said: dict[str, str] = Field(default_factory=dict)  # unscripted reply -> its checked restatement ('Noted - ...')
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
    # ---- the MEMORY of the conversation: the decision about the next line reads THIS, not a node id ----
    memory: bool = False                                      # a memory is kept and DECIDES (policy.decide with a `hear`)
    on_file: Optional[OnFile] = None                          # what the calls before this one left (None = first contact)
    rep_id_key: str = ""                                      # which rep is on this call: 'you logged' only for their own words
    convo: list[str] = Field(default_factory=list)            # every line so far, 'AI : ...' / 'REP: ...'
    heard: dict[str, dict] = Field(default_factory=dict)      # question -> {words, gives, restated, at}: what the rep already said to it
    taken: list[str] = Field(default_factory=list)            # questions answered by what the rep had ALREADY said (never asked)
    not_applicable: dict[str, dict] = Field(default_factory=dict)   # question -> {words, restated}: the rep ruled out what it presumes
    say_back: list[dict] = Field(default_factory=list)        # {restated, words}: what the next line must SAY BACK so a wrong reading is heard
    said_back: list[str] = Field(default_factory=list)        # the rep's sentences the bot has ALREADY said back: said once, not every line
    file_voiced: list[str] = Field(default_factory=list)      # what of the FILE the bot has already said aloud ('counts', a node id)
    # documented account barriers bound to this call's slots: {slot, id, say, mine, about_doctor, when}
    # (docs/ACCOUNT_BARRIERS.md). Bound at the VISITED doctor's roster lookup; raised only on a confirmed identity.
    account_barriers: list[dict] = Field(default_factory=list)
    defaulted: list[str] = Field(default_factory=list)         # questions whose outcome is the tree's `unread_means` default
    # documented barriers raised UP FRONT (right after the identity) or at the END (before the close) - docs/postcall/DOMAIN_FLOW.md
    barrier_position: str = "end"
    barrier_deferred: list[str] = Field(default_factory=list)  # asked up front, no status given: comes back before the close
    barrier_answer_at: dict[str, int] = Field(default_factory=dict)   # barrier -> len(convo) when its status was recorded
    barrier_rechecked: list[str] = Field(default_factory=list)
    # the follow-up budget (tree `budget.max_followups`, setting override); 0 = no budget
    max_followups: int = 0
    cut: list[str] = Field(default_factory=list)               # questions the budget left out
    blocked: list[str] = Field(default_factory=list)           # new questions the compliance check did not clear: never asked
    patients_said: bool = False                                # the rep spoke of a patient (read by meaning, `about_patients`)
    wants_to_stop: bool = False
    reopen: bool = False                                      # the rep did not confirm the recap
    closed: bool = False

    def past_opener(self) -> bool:
        """The open question is behind us: asked, or not needed because the answer to the barrier raised up front already
        told the visit (patients, an event, an answer to a later question) - docs/postcall/DOMAIN_FLOW.md section 8."""
        return "opener_broad" in self.asked or "opener_broad" in self.taken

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
        if node in self.corrected:
            return said[-1]
        # The FULLEST single answer, not all of them joined. The defect this solves is that the first fragment filed
        # under a question ('the main issue is coverage') hid the fuller answer given when it was asked. Joining them
        # instead put two claims in one breath - 'he decided to use INLEXZO for one of them For that second case, he is
        # delaying' - and a recap the rep must confirm has to read as one clean statement per topic.
        return max((w.strip() for w in said if w and w.strip()), key=lambda w: len(w.split()), default="")

    def recap(self, spec: dict, summaries: Optional[dict] = None) -> str:
        """What is read back before closing - who, the patients, then a few key answers in the rep's own
        first sentence. Nothing here is generated."""
        import re as _re
        who = " at ".join(x for x in (self.identity.who(), _as_written(self.identity.account)) if x)
        summary = self.summary()
        parts = [x for x in (who, summary[:1].upper() + summary[1:]) if x]
        # One answer is often filed under several questions (an opener that also gave the decision and the blocker): read
        # back once. Live: 'The visit: he has a patient ... Decision: he has a patient ... Blocker: it's still not on the
        # formulary ...' - the same words three times (client demo run, 2026-11-03).
        said_back: list[str] = [_plain(summary)] if summary else []

        def repeats(text: str) -> bool:
            t = _plain(text)
            return bool(t) and any(t in s for s in said_back)
        for node, label in list((spec.get("nodes") or {}).items()):
            if self.said.get(node) and len(parts) < 2 + int(spec.get("max_items", 4)):
                # a CORRECTION replaces what it corrects; otherwise the first thing the rep said on it stands
                kept: list[str] = []
                words = self.recap_words(node)
                if (summaries or {}).get(node):                 # a long answer, restated faithfully (engine.summaries)
                    if repeats(summaries[node]):
                        continue
                    said_back.append(_plain(summaries[node]))
                    parts.append(f"{label[:1].upper()}{label[1:]}: {summaries[node]}")
                    continue
                if repeats(words):
                    continue
                for sentence in _recap_sentences(words):
                    if kept and len(" ".join(kept + [sentence]).split()) > int(spec.get("max_words", 28)):
                        break
                    kept.append(sentence)
                parts.append(f"{label[:1].upper()}{label[1:]}: {' '.join(kept).rstrip('.')}")
                said_back.append(_plain(words))
        if summary and len(parts) > 2 and any(_plain(summary) in s for s in said_back[1:]):
            parts.remove(summary[:1].upper() + summary[1:])   # the patients line, when an answer read back says it in full
        if "adverse_event" in self.events_seen:
            parts.append("An adverse event came up" + (f": {self.said['ae_reported'][-1].rstrip('.')}" if self.said.get("ae_reported") else ""))
        for b in self.account_barriers:
            if self.outcomes.get(f"account_barrier_{b.get('slot')}") == "no_update" and b.get("say"):
                parts.append(str(spec.get("next_visit") or "For your next visit: {barrier}").format(barrier=b["say"]))
        # What the tree has no place for is read back by its checked restatement - 'I also noted 1 other point' read back
        # nothing the rep could confirm (frustrated transcript 6: the insurance barrier). Without one it is only counted.
        named = [_re.sub(r"^(noted|understood|got it)\s*[-,:]\s*", "", self.unscripted_said[u], flags=_re.I).rstrip('.')
                 for u in self.unscripted if self.unscripted_said.get(u)]
        if named:
            parts.append("You also mentioned: " + "; ".join(named))
        n = len(self.unscripted) - len(named)
        if n > 0:
            parts.append(f"I also noted {n} other point{'s' if n > 1 else ''} you mentioned")
        return ". ".join(parts) + "." if parts else ""

    def summary(self) -> str:
        """The patients as recorded, in the rep's words - what a recap reads back."""
        counts = ", ".join(f"{v} {k}" for k, v in (("identified", self.identified), ("started", self.started)) if v is not None)
        # with counts on record the groups they describe are not repeated; a patient still being evaluated is
        who = [c.who for c in self.cases if c.who and (not counts or c.phase == "U")]
        return "; ".join(x for x in [counts] + who if x)


_TITLES = ("dr", "mr", "mrs", "ms", "st", "prof", "vs", "e.g", "i.e")


def _plain(text: str) -> str:
    """Words only, lower case: for telling whether the recap already read something back."""
    import re as _re
    return " ".join(_re.findall(r"[a-z0-9']+", (text or "").lower()))


def _recap_sentences(words: str) -> list[str]:
    """The rep's sentences, for the recap's word budget - a title is not a sentence end: 'Dr. Irene Kowalski said ...' was
    cut to 'The visit: Dr.' (frustrated-transcript replay #5)."""
    import re as _re
    out: list[str] = []
    for piece in _re.split(r"(?<=[.!?])\s+", (words or "").strip()):
        if out and out[-1].rsplit(" ", 1)[-1].rstrip(".").lower() in _TITLES and out[-1].endswith("."):
            out[-1] = f"{out[-1]} {piece}"
        else:
            out.append(piece)
    return [p for p in out if p]