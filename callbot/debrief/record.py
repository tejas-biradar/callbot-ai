"""The visit record: everything known about this visit. State is WHAT IS KNOWN, never a position.

What the bot asks next is computed from this record by walking the debrief tree (policy.py).
The record keeps the rep's OWN WORDS against every node that was asked - that is the log.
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
    already_stated: list[str] = Field(default_factory=list,
                                      description="events whose follow-up the reply itself already answers")


class PlacementReading(BaseModel):
    cases: list[Case] = Field(default_factory=list)
    flags: list[str] = Field(default_factory=list, description="ids from the flag list")
    identified: Optional[int] = Field(None, description="patients identified, when a count is stated (the corrected number)")
    started: Optional[int] = Field(None, description="patients already started, when a count is stated")


class OutcomeReading(BaseModel):
    outcome: str = Field("", description='one id from the list, or "" when the reply states none of them')


class IdentityReading(BaseModel):
    hcp_name: str = Field("", description="the doctor's name exactly as said, if any")
    has_first_and_last_name: bool = False
    account: str = ""
    location: str = ""


class TurnReading(BaseModel):
    """Everything read from one reply (the union of the scoped readings that were needed)."""
    events: list[str] = Field(default_factory=list)
    already_stated: list[str] = Field(default_factory=list)
    placement: Optional[PlacementReading] = None
    outcome: str = ""
    identity: Optional[IdentityReading] = None


class Identity(BaseModel):
    hcp_name: str = ""
    has_first_and_last_name: bool = False
    account: str = ""
    location: str = ""
    confirmed: bool = False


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
    events_open: list[str] = Field(default_factory=list)
    events_seen: list[str] = Field(default_factory=list)
    closed: bool = False

    def present(self) -> set[str]:
        """What the tree's `applies` / flag conditions are tested against."""
        return {c.phase for c in self.cases} | set(self.flags)

    def place(self, p: PlacementReading, known_flags: dict[str, str]) -> None:
        cases = [c for c in p.cases if c.phase in CASE_PHASES]
        # Stated counts are patients too: "4 identified, 1 started" puts one on treatment and three
        # not yet started - but only when the model placed nobody beyond those on treatment, so an
        # "additional patient being evaluated" it DID place is never overwritten by arithmetic.
        if (p.identified is not None and p.started is not None and p.identified > p.started
                and not any(c.phase in ("U", "B", "C") for c in cases)):
            if p.started > 0 and not any(c.phase == "M" for c in cases):
                cases.append(Case(who="already started", phase="M", count=p.started))
            cases.append(Case(who="identified, not started yet", phase="B", count=p.identified - p.started))
        if cases:
            self.cases = cases
        for f in p.flags:
            if f in known_flags and f not in self.flags:
                self.flags.append(f)
        self.identified = p.identified if p.identified is not None else self.identified
        self.started = p.started if p.started is not None else self.started
