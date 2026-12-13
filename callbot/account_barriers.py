"""Barriers DOCUMENTED at an account (CRM call notes, account managers, field reimbursement managers), for the debrief to
bring up (docs/ACCOUNT_BARRIERS.md).

One repository per process, not a field on the per-rep stores: a barrier at an account is the same for every rep who
calls on it, and per-rep copies made what a rep saw depend on which store had been warmed. It is seeded from a fixture
and every update is persisted to a JSON file of status and history per barrier, so a restart keeps them.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import date
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field

SEED = "fixtures/jnj/accounts/inlexzo_os_accounts.json"
# Kept on the record and in the log, never spoken to a rep until the compliance team rules on it (review finding 7):
# reimbursement information is commonly firewalled from sales, and reading a doctor's clinical preference to a rep as
# something to overcome is a promotional risk.
NOT_SPOKEN_CATEGORIES = {"clinical_preference"}
NOT_SPOKEN_SOURCES = {"field reimbursement manager"}
# Where a barrier may come from (a FIXED set: an unknown source is never spoken). The detection engine is a backend that
# detects barriers and logs them against the account: its records are spoken only when a person reviewed them or its
# confidence reaches the threshold, and always as a QUESTION, never as a fact (docs/postcall/DOMAIN_FLOW.md section 6).
SOURCES = {"rep call note", "another rep", "account manager", "field reimbursement manager", "detection engine"}
DETECTION = "detection engine"


class AccountBarrier(BaseModel):
    """One documented barrier. `say` is the only form a bot may speak; `documented` is never spoken."""
    id: str
    account_id: str
    product_id: str = ""
    hcp_id: str = ""                 # '' = the whole account; else the one doctor it concerns
    category: str = ""
    documented: str = ""
    say: str = ""
    as_of: str = ""                  # YYYY-MM-DD logged
    review_by: str = ""              # after this date the record may be out of date ('P&T review in November')
    logged_by: str = ""              # rep id, '' when not logged by a rep
    source: str = ""
    status: str = "open"             # open | reported_resolved | resolved
    confidence: Optional[float] = None   # detection engine only: its confidence in the barrier
    reviewed: bool = False               # detection engine only: a person confirmed it
    evidence: str = ""                   # detection engine only: what it detected from (never spoken)
    history: list[dict] = Field(default_factory=list)   # {date, rep_id, call, outcome, words, next_visit}

    def speakable(self, min_confidence: float = 0.8) -> bool:
        if not self.say.strip() or self.category in NOT_SPOKEN_CATEGORIES:
            return False
        if self.source not in SOURCES or self.source in NOT_SPOKEN_SOURCES:
            return False
        if self.source == DETECTION and not self.reviewed and (self.confidence or 0.0) < min_confidence:
            return False                     # an unconfirmed, low-confidence detection is not put to a rep
        return True

    def last_confirmed(self) -> str:
        """The latest date it was known to be open: when logged, or the last debrief that found it still open."""
        dates = [self.as_of] + [h.get("date", "") for h in self.history if h.get("outcome") in ("still_open", "partly_resolved")]
        return max((d for d in dates if d), default="")

    def last_raised(self) -> str:
        return max((h.get("date", "") for h in self.history), default="")


def _day(text: str) -> Optional[date]:
    try:
        return date.fromisoformat(text)
    except (TypeError, ValueError):
        return None


class BarrierRepository:
    def __init__(self, seed: str | Path = SEED, state_path: str | Path | None = None) -> None:
        self._lock = threading.Lock()
        from callbot.demo import resolve
        seed = resolve(seed) if str(seed).replace("\\", "/").endswith(SEED) else seed   # a demo pack has its own
        self._seed = seed
        self._state_path = Path(state_path) if state_path else None
        self._by_id: dict[str, AccountBarrier] = {}
        raw = json.loads(Path(seed).read_text(encoding="utf-8")) if Path(seed).exists() else {}
        product = raw.get("product_id", "")
        for b in raw.get("barriers") or []:
            rec = AccountBarrier(id=b["id"], account_id=b["account"], product_id=b.get("product_id", product),
                                 hcp_id=b.get("hcp", ""), category=b.get("category", ""), documented=b.get("documented", ""),
                                 say=b.get("say", ""), as_of=b.get("as_of", ""), review_by=b.get("review_by", ""),
                                 logged_by=b.get("logged_by", ""), source=b.get("source", ""), status=b.get("status", "open"),
                                 confidence=b.get("confidence"), reviewed=bool(b.get("reviewed")), evidence=b.get("evidence", ""))
            self._by_id[rec.id] = rec
        if self._state_path is not None and self._state_path.exists():
            try:
                saved = json.loads(self._state_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                saved = {}                   # an unreadable state file is ignored, never guessed at
            for bid, st in (saved or {}).items():
                if bid in self._by_id and isinstance(st, dict):
                    self._by_id[bid].status = st.get("status", self._by_id[bid].status)
                    self._by_id[bid].history = list(st.get("history") or [])

    def for_account(self, account_id: str, product_id: str = "") -> list[AccountBarrier]:
        """Every barrier on file at the account (copies: editing what was read never changes the repository)."""
        with self._lock:
            return [b.model_copy(deep=True) for b in self._by_id.values()
                    if b.account_id == account_id and (not product_id or b.product_id in ("", product_id))]

    def for_visit(self, account_id: str, product_id: str, hcp_id: str, rep_id: str, today: Optional[date] = None,
                  max_age_days: int = 180, cooldown_days: int = 14, min_confidence: float = 0.8) -> list[AccountBarrier]:
        """The barriers a debrief of this visit may bring up, best first (section 4 of the design)."""
        today = today or date.today()
        out = []
        for b in self.for_account(account_id, product_id):
            if b.status != "open" or not b.speakable(min_confidence) or b.hcp_id not in ("", hcp_id):
                continue
            confirmed, review_by = _day(b.last_confirmed()), _day(b.review_by)
            if confirmed is None or (max_age_days > 0 and (today - confirmed).days > max_age_days):
                continue                     # too old to say as a fact about the account
            if review_by is not None and today > review_by:
                continue
            quiet = [h for h in b.history if h.get("rep_id") == rep_id
                     and _day(h.get("date", "")) is not None and (today - _day(h["date"])).days < cooldown_days]
            if quiet:
                continue                     # this rep answered on it just now: not again at every call (other reps still hear it)
            out.append(b)
        # about this doctor first, then the one raised least recently, then the newest
        out.sort(key=lambda b: b.as_of, reverse=True)                              # newest ...
        out.sort(key=lambda b: (b.hcp_id != hcp_id, b.last_raised()))              # ... within: this doctor, least recently raised
        return out

    def record(self, barrier_id: str, entry: dict) -> Optional[AccountBarrier]:
        """One debrief's answer on a barrier: appended to its history. Status: `resolved` only when the rep who logged it
        says so; another rep's 'resolved' is `reported_resolved`, for the owner to confirm. Persisted at once."""
        with self._lock:
            rec = self._by_id.get(barrier_id)
            if rec is None:
                return None
            rec.history.append(dict(entry))
            if entry.get("outcome") == "resolved":
                rec.status = "resolved" if rec.logged_by and rec.logged_by == entry.get("rep_id") else "reported_resolved"
            self._persist()
            return rec.model_copy(deep=True)

    def _persist(self) -> None:
        if self._state_path is None:
            return
        state = {bid: {"status": b.status, "history": b.history} for bid, b in self._by_id.items() if b.history}
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self._state_path)    # a crash mid-write leaves the previous file whole

    def reset(self) -> int:
        """TEST SUPPORT: forget everything written while the server ran and go back to the seed.

        Clears the in-memory per-barrier status/history back to their seed defaults AND deletes the
        persisted state file. Both are needed: deleting the file alone does nothing while the server
        is up, because the loaded repository keeps the dirty history and the next _persist() would
        just write it back. Returns how many barriers had runtime history that was cleared."""
        with self._lock:
            cleared = sum(1 for b in self._by_id.values() if b.history)
            raw = json.loads(Path(self._seed).read_text(encoding="utf-8")) if Path(self._seed).exists() else {}
            seed_status = {b["id"]: b.get("status", "open") for b in (raw.get("barriers") or [])}
            for bid, b in self._by_id.items():
                b.status = seed_status.get(bid, "open")
                b.history = []
            if self._state_path is not None and self._state_path.exists():
                try:
                    self._state_path.unlink()
                except OSError:
                    pass                      # the in-memory reset already happened; a stale file is harmless
            return cleared


# How the bot names a barrier when it says what it is WRITING to the account ('I'll note the prior authorization item
# on the account's file as resolved'): repeating the full spoken form there ('... still pending ... as resolved') reads
# as a contradiction.
LABELS = {"prior_auth": "the prior authorization", "coverage": "the coverage question", "formulary": "the formulary review",
          "buy_and_bill": "the buy-and-bill setup", "site_of_care": "the credentialing", "capacity": "the scheduling capacity",
          "staff_training": "the staff training", "patient_cost": "the patient cost concern", "contracting": "the ordering issue"}


def label_for(category: str) -> str:
    return LABELS.get(category, "that item")


def spoken_when(as_of: str) -> str:
    """'in August' / 'in August 2025' - how old a record is, said plainly (never 'last time')."""
    d = _day(as_of)
    if d is None:
        return ""
    return f"in {d.strftime('%B')}" + ("" if d.year == date.today().year else f" {d.year}")