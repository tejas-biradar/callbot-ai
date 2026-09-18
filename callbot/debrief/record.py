"""The visit record: everything the bot knows about this visit, and the one reading of a reply.

State is WHAT IS KNOWN, never a position in a questionnaire. The next question is computed from
this record every turn (policy.py), so a later statement simply overwrites an earlier one, a
narrative that covers three questions covers three questions, and there is nothing to jump,
bank, drain or undo.
"""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field

# Things a reply can DO besides carrying visit content. Closed set - the policy's interrupts.
EVENTS = {
    "presence_check": "the reply is ONLY the rep checking the line is alive ('hello, are you there?', 'are you still there?') and answers nothing",
    "not_ready": "answering the ready-check: not now / not yet / later",
    "patient_identifier": "the reply contains a patient's name or another identifier (or a [REDACTED] marker)",
    "fragment": "the reply is cut off after a word or two and cannot be read either way ('Now,')",
    "adverse_event": "a specific patient adverse event, side effect, tolerability problem, or a treatment hold/break because of one",
    "product_quality": "a possible product quality problem: damaged shipment or box, device possibly compromised",
    "ae_education": "the reply says someone asked for or needs education specifically about ADVERSE EVENTS / AE management / side-effect management. Workflow, insertion, removal, instructions-for-use, anatomical-model or general procedure training is NOT this",
    "vague_process_issue": "the reply's whole explanation is the literal label 'a process issue' / 'an access process issue' ('It was mainly a process issue.'). If the reply explains anything concrete - coverage, prior auth, benefits, payment, candidates, training - it is NOT this",
}

# What the rep's narrative says about this HCP's funnel. Closed set - picks the agendas.
SITUATIONS = {
    "no_opportunity": "no current or upcoming INLEXZO patient for this HCP; nothing active to capture",
    "prospects_not_ready": "patients in mind / possibly later, but still on BCG or not confirmed BCG-unresponsive; the visit was education or an in-service",
    "possible_case": "ONE specific possible or candidate patient who has not started, typically waiting on an access / approval / coverage step",
    "ramping": "the rep gives COUNTS of patients identified versus already started ('4 identified, 2 started') - a growing pipeline whose next patients are moving to scheduling",
    "active_with_additional": "the rep talks about patients ACTIVE on INLEXZO and how they are doing (continuing, a hold, a break) AND mentions one additional patient being evaluated",
    "current_patient_only": "one existing patient on INLEXZO and no new patients being considered",
    "maintenance_ambiguous": "the words 'maintenance phase' appear in the reply (report it whatever therapy they attach it to - it is always clarified; it can hold together with another situation)",
}

# The questions whose answers describe the HCP's patients. Known limit: a situation first
# mentioned in reply to anything else is kept in the record's words but opens no agenda.
SITUATION_SOURCES = ("opener_broad", "other_patients", "maintenance_clarify", "closing_insights")

# An event's own follow-up question: a reply to it does not raise the event again.
RESOLVES = {"ae_reported": "adverse_event", "pqc_reported": "product_quality",
            "ae_education_clarify": "ae_education", "blocker_step": "vague_process_issue"}

IDENTITY_INTENTS = ("greet_ready", "id_who", "id_name", "id_spell_last", "id_city_state",
                    "id_confirm_match", "id_confirm_as_provided", "other_hcps_names", "other_hcps_confirm")

# Smaller facts that switch individual agenda items.
FACTS = {
    "limited_knowledge": "the REP says they do not know of opportunities (their own knowledge), rather than the HCP having none",
    "other_physicians": "other physicians at the same account are mentioned as having patients / insertions",
    "other_prospects_not_ready": "other possible patients exist but are still on BCG / not confirmed candidates",
    "no_other_candidates": "there are no other candidate patients besides the current one",
}

# Information units. A topic the rep has already spoken to is not asked about again.
TOPICS = {
    "next_status": "which identified patient moves next and what is still pending for them",
    "timing": "rough timing of the next insertion or dose (including 'date not known yet')",
    "site": "where the insertion takes place",
    "support": "day-of or preparation support the account needs (including 'none, the team is set')",
    "pipeline_barriers": "barriers or delays for the specific upcoming patients",
    "scheduled": "whether an insertion or dose is on the calendar",
    "decision": "for a possible patient: proceeding, delaying, not starting, or undecided",
    "blocker_detail": "WHAT exactly the access / approval blocker is and what it is waiting for",
    "addl_bcg_status": "the additional patient's BCG status (post BCG failure / unresponsive / still on BCG)",
    "addl_barrier": "access, ordering or scheduling barrier for the additional patient",
    "current_status": "the patient on treatment: continuing as planned, or on hold",
    "other_patients": "whether any other possible patients were mentioned besides the current one",
    "prospects_bcg_status": "whether the patients 'in mind' are BCG-unresponsive now or still being watched on BCG",
    "maintenance_meaning": "what 'maintenance phase' referred to",
    "no_candidate_reason": "why there is no candidate: simply no appropriate patients, or another blocker",
    "future_barrier": "the main barrier once a future patient becomes eligible",
    "education_topics": "which education or prep topics the account asked for",
    "profile_criteria": "which patients the HCP sees as appropriate for INLEXZO / the criteria used",
    "profile_post_bcg": "what the HCP usually does after BCG failure / before INLEXZO",
    "other_challenges": "any other challenge that could affect the upcoming insertion or dose",
    "ae_reporting": "whether the adverse event has been / will be reported through the company process",
    "pqc_reporting": "whether the product quality issue has been / will be reported",
    "ae_education_scope": "whether the AE-education request was general education only or tied to a specific event",
    "account_insights": "additional insights about the HCP or account",
    "other_hcps_names": "full names of the other physicians mentioned",
    "other_hcps_status": "how the other physicians' patients are proceeding",
    "recent_insertion": "where the most recent insertion at the account took place and whether support was needed",
    "account_challenges": "challenges affecting upcoming procedures at the account",
}


class ReplyReading(BaseModel):
    """What ONE rep reply says. Every list is a subset of a closed set; nothing is free-form
    except what the rep literally said about who they met."""

    answer: str = Field("", description='"yes" | "no" | "" - only when the question was a yes/no check (ready? same HCP? close the note?)')
    events: list[str] = Field(default_factory=list)
    situations: list[str] = Field(default_factory=list)
    facts: list[str] = Field(default_factory=list)
    covered: list[str] = Field(default_factory=list, description="TOPICS this reply gives information on")
    hcp_name: str = Field("", description="the doctor's name exactly as said, if any")
    has_first_and_last_name: bool = False
    account: str = ""
    location: str = ""
    identified: Optional[int] = Field(None, description="patients identified, if a count is given (the corrected number)")
    started: Optional[int] = Field(None, description="patients already started, if a count is given")


class Identity(BaseModel):
    hcp_name: str = ""
    has_first_and_last_name: bool = False
    account: str = ""
    location: str = ""
    roster_match: Optional[bool] = None
    confirmed: bool = False


class VisitRecord(BaseModel):
    rep_name: str = ""
    ready: Optional[bool] = None
    identity: Identity = Field(default_factory=Identity)
    situations: list[str] = Field(default_factory=list)       # in the order first heard
    facts: list[str] = Field(default_factory=list)
    covered: dict[str, list[str]] = Field(default_factory=dict)   # topic -> the rep's own words
    identified: Optional[int] = None
    started: Optional[int] = None
    events_open: list[str] = Field(default_factory=list)      # interrupts not yet handled
    events_seen: list[str] = Field(default_factory=list)
    asked: list[str] = Field(default_factory=list)            # intents asked, in order
    passed: list[str] = Field(default_factory=list)           # replay only: proposed, not asked by the script
    closed: bool = False

    def apply(self, asked_intent: str, reply: str, reading: ReplyReading, needs: dict[str, list[str]]) -> None:
        """Fold one reply into the record. Only closed-set values are kept."""
        # A control event only counts when the reply carries nothing else: "Yes, I can capture it
        # now" was once read as a presence check, and the whole reply was thrown away with it.
        if asked_intent != "greet_ready":          # "not yet" only means "not ready" at the ready-check
            reading.events = [e for e in reading.events if e != "not_ready"]
        # the question that was just asked IS the follow-up to that event - do not raise it again
        resolved = RESOLVES.get(asked_intent)
        reading.events = [e for e in reading.events if e != resolved]
        if asked_intent in IDENTITY_INTENTS:       # the doctor's name is not a patient identifier
            reading.events = [e for e in reading.events if e != "patient_identifier"]
        has_content = bool(reading.answer or reading.situations or reading.covered or reading.hcp_name
                           or reading.account)
        if has_content:
            reading.events = [e for e in reading.events if e not in ("presence_check", "fragment")]
        control = [e for e in reading.events if e in ("presence_check", "fragment", "patient_identifier")]
        for e in reading.events:
            if e in EVENTS and (e not in self.events_seen or e in ("presence_check", "fragment", "patient_identifier")):
                self.events_open.append(e)
                if e not in self.events_seen:
                    self.events_seen.append(e)
        if control:
            return                      # the question was not answered; nothing else to keep
        # The funnel situation comes from the narrative (the broad opener, or a question that
        # asks about patients). Read from every reply, stray ones piled up ("the current patient
        # is dosed every three weeks" -> current_patient_only) and added questions at the end.
        if asked_intent in SITUATION_SOURCES:
            heard = [s for s in reading.situations if s in SITUATIONS]
            # When the model reports BOTH for one narrative, stated counts break the tie:
            # "6 identified, 1 started" is a practice ramping up, not 'active plus an additional'.
            if ("ramping" in heard and "active_with_additional" in heard
                    and reading.identified is not None and reading.started is not None
                    and reading.identified > reading.started):
                heard = [s for s in heard if s != "active_with_additional"]
            for s in heard:
                if s not in self.situations:
                    self.situations.append(s)
        for f in reading.facts:
            if f in FACTS and f not in self.facts:
                self.facts.append(f)
        # the question that was asked has now been answered (even by "I don't know")
        for topic in list(needs.get(asked_intent, [])) + [t for t in reading.covered if t in TOPICS]:
            self.covered.setdefault(topic, [])
            if reply and reply not in self.covered[topic]:
                self.covered[topic].append(reply)
        ident = self.identity
        if reading.hcp_name:
            ident.hcp_name = reading.hcp_name
        ident.has_first_and_last_name = ident.has_first_and_last_name or reading.has_first_and_last_name
        ident.account = reading.account or ident.account
        ident.location = reading.location or ident.location
        if reading.identified is not None:
            self.identified = reading.identified
        if reading.started is not None:
            self.started = reading.started
        if asked_intent == "greet_ready":
            if reading.answer == "yes":                  # a plain yes wins over any event flag
                self.ready = True
                self.events_open = [e for e in self.events_open if e != "not_ready"]
            elif "not_ready" in reading.events or reading.answer == "no":
                self.ready = False
        if asked_intent in ("id_confirm_match", "id_confirm_as_provided") and reading.answer == "yes":
            ident.confirmed = True
        if asked_intent == "close" and reading.answer == "yes":
            self.closed = True
