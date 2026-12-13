"""Build the pre-call brief: what is on file for one HCP, as sentences to say before the visit.

The module is pure (data in, sentences out); no model writes a fact about the account. Only authored spoken forms are
said: a visit file entry's `restated`, an account barrier's `say`, and counts. Items are ordered: patients, scheduling,
the rep's commitments, open barriers (the visit file's, then the account's), AE follow-ups, support asks, and a question
the doctor asked last time (a heads-up only, never an answer to it). At most `SPOKEN` items are said up front; the rest
are said on request."""

from __future__ import annotations

from datetime import date
from typing import Optional

from pydantic import BaseModel

from callbot.core.record import OnFile

SPOKEN = 3
_ORDER = ("patients", "scheduling", "team_note", "commitment", "barrier", "account_barrier", "ae_followup", "support", "question")
# item kinds that may be offered for the visit plan (patients and a heads-up question are context only)
REMINDABLE = ("scheduling", "team_note", "commitment", "barrier", "account_barrier", "ae_followup", "support")
_PHASE_WORDS = {"M": "on INLEXZO", "C": "decided and moving to treatment", "B": "eligible with the decision open",
                "U": "being evaluated", "D": "discontinued"}


class BriefItem(BaseModel):
    id: str
    kind: str
    text: str              # the authored spoken form, as a clause
    line: str = ""         # the sentence said in the brief
    short: str = ""        # how it is named in a question or the plan
    contact: str = ""      # who at the account it goes through
    mine: bool = False     # logged by this rep
    who: str = ""          # a team note: the other rep who logged it
    as_of: str = ""        # a team note: the day it was logged


def spoken_day(day: str) -> str:
    """Return an ISO date as it is spoken ('September 22'), or '' when it cannot be parsed."""
    try:
        d = date.fromisoformat(day)
    except (TypeError, ValueError):
        return ""
    return f"{d:%B} {d.day}"


def _patients(file: OnFile) -> str:
    entry = file.said.get("patients")
    if entry is not None and entry.restated:
        return entry.restated
    from callbot.demo import words as _demo_words
    parts = []
    # The COUNT of patients on treatment, when the call stated one, says it once: one reply often places the same patients
    # several times ('two more got it ... that makes three on it ... one of them had ...'), and listing each case read
    # back '2 patients on X, 3 patients on X, 1 patient on X' (demo run, 2026-12-14).
    started = file.started if isinstance(file.started, int) and file.started > 0 else None
    if started:
        parts.append(f"{started} patient{'s' if started != 1 else ''} {_demo_words(_PHASE_WORDS['M'])}")
    for c in file.cases:
        if started and c.phase == "M":
            continue
        words = _demo_words(_PHASE_WORDS.get(c.phase) or "") or None
        if not words:
            continue
        n = c.count
        parts.append(f"{n} patient{'s' if n != 1 else ''} {words}" if n else f"patients {words}")
    if not parts:
        return ""
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def _fresh(day: str, days: int) -> bool:
    if days <= 0:
        return True
    try:
        return (date.today() - date.fromisoformat(day)).days <= days
    except (TypeError, ValueError):
        return False


def items(file: Optional[OnFile], barriers: list[dict], rep_id: str, file_days: int = 0,
          team_notes: Optional[list[dict]] = None) -> list[BriefItem]:
    """Return the brief items for the HCP in priority order: fresh visit-file entries and speakable account barriers."""
    out: list[BriefItem] = []
    if file is not None and _fresh(file.as_of, file_days):
        p = _patients(file)
        if p:
            out.append(BriefItem(id="patients", kind="patients", text=p))
        for i, it in enumerate(file.open_items):
            if not it.restated or it.kind not in _ORDER or not _fresh(it.as_of or file.as_of, file_days):
                continue
            out.append(BriefItem(id=f"file:{i}", kind=it.kind, text=it.restated.rstrip("."), contact=it.contact,
                                 mine=bool(rep_id) and it.rep_id == rep_id))
    for b in barriers:
        if not b.get("say"):
            continue
        out.append(BriefItem(id=f"barrier:{b.get('id')}", kind="account_barrier", text=b["say"].rstrip("."),
                             mine=bool(b.get("mine")), contact=""))
    for n in team_notes or []:                        # another rep's notes: said even when this rep has no file
        if n.get("text") and n.get("rep_id") != rep_id and _fresh(n.get("as_of", ""), file_days):
            out.append(BriefItem(id=f"team:{n.get('id')}", kind="team_note", text=n["text"].rstrip("."),
                                 contact=n.get("contact", ""), who=n.get("rep_name", ""), as_of=n.get("as_of", "")))
    out.sort(key=lambda x: _ORDER.index(x.kind))
    return out


def sentence(item: BriefItem, bridge, barriers: list[dict]) -> str:
    """Return the brief's sentence for one item. `bridge(name, **slots)` renders a tree bridge wording."""
    t = item.text
    if item.kind == "team_note":
        return bridge("item_team_note", text=t, who=item.who, when=spoken_day(item.as_of))
    if item.kind == "commitment":
        return bridge("item_commitment_mine" if item.mine else "item_commitment_other", text=t)
    if item.kind == "account_barrier":
        b = next((x for x in barriers if f"barrier:{x.get('id')}" == item.id), {})
        if b.get("detected"):
            return bridge("account_barrier_detected", text=t)
        if b.get("mine") and b.get("when"):
            return bridge("account_barrier_mine", text=t, when=b["when"].replace("in ", "", 1))
        return bridge("account_barrier_file", text=t)
    return bridge(f"item_{item.kind}", text=t[:1].upper() + t[1:] if item.kind == "patients" else t)


def opening(file: Optional[OnFile], its: list[BriefItem], bridge, dr: str, rep_id: str, dep: Optional[dict] = None) -> str:
    """Return the brief's opening: the DEP priority when one is supplied, then whose last visit it was and when, or
    that nothing is on file."""
    first = dep_line(dep, bridge, dr)
    rest = _opening(file, its, bridge, dr, rep_id)
    return " ".join(x for x in (first, rest) if x)


def dep_line(dep: Optional[dict], bridge, dr: str) -> str:
    """Return the sentence for the HCP's DEP priority and monthly call goal, or ' when none is supplied."""
    if not dep or not dep.get("priority"):
        return ""
    n = int(dep.get("monthly_call_goal") or 0)
    calls = f"{n} call" if n == 1 else f"{n} calls" if n else ""
    return bridge("brief_dep", dr=dr, priority=str(dep["priority"]).lower(), calls=calls)


def _opening(file: Optional[OnFile], its: list[BriefItem], bridge, dr: str, rep_id: str) -> str:
    if not its:
        return bridge("brief_nothing", dr=dr)
    if file is None or not any(i.id == "patients" or i.id.startswith("file:") for i in its):
        return bridge("brief_open_barriers_only", dr=dr)
    when = spoken_day(file.as_of)
    mine = bool(rep_id) and file.rep_id == rep_id
    return bridge("brief_open_mine" if mine else "brief_open_other", dr=dr, when=when)