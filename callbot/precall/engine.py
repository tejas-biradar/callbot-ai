"""The pre-call prep engine for one call: the record of what is known, the walk that picks the next line, the reading
of each reply, and the line said back. It follows the debrief's design on a smaller scale:

  greet -> who the rep is seeing (roster check, confirmed) -> the brief (from data, no model) -> the goal question ->
  at most `budget - 1` more questions, each only when it has a basis and is not already answered ->
  the plan read back -> sign-off.

Replies are read with the debrief's `Comprehender` readings, run in parallel. A question the rep already answered is not
asked. The model never writes a question or a fact about the account; the only generated text is a to-do restating the
rep's words, held to a faithfulness check."""

from __future__ import annotations

import random
import re
import time
from typing import Callable, Optional

from pydantic import BaseModel, Field

from callbot.core.record import Filed, Identity, IdentityReading, MatchReading, OnFile
from callbot.core.tree import DebriefTree
from callbot.precall import brief as briefing
from callbot.precall.brief import REMINDABLE, SPOKEN, BriefItem

QUESTIONS = ("visit_goal", "followup_items", "meeting_who", "support_needed")
IDENTITY = ("greet_ready", "id_who", "id_confirm_match", "id_not_found")
# the questions whose replies are routed against other open questions and items. Replies to closed questions are not
# routed: a short reply belongs to the question it answered.
_ROUTED_AT = ("brief", "visit_goal")
# how an item on file is phrased as a to-do on the plan
_TODO = {"barrier": "check on {t}", "account_barrier": "check on {t}", "scheduling": "confirm {t}",
         "ae_followup": "follow up on the adverse event from last time ({t})", "support": "follow up on {t}", "commitment": "{t}",
         "team_note": "act on this from another rep: {t}"}
_WORD = re.compile(r"[a-z0-9']+")


class PlanItem(BaseModel):
    """One entry on the visit plan."""
    kind: str            # goal | followup | meet | support | note | rep_reported
    text: str            # what the recap says
    words: str = ""      # the rep's own words, when it came from them
    item: str = ""       # the brief item it came from
    raw: bool = False    # `text` is the rep's words verbatim (no faithful to-do was made); read back as their words


class PrepReading(BaseModel):
    """Everything read from one reply."""
    events: list[str] = Field(default_factory=list)
    move: str = "answers"
    waits: bool = False
    outcome: str = ""
    identity: Optional[IdentityReading] = None
    match: Optional[MatchReading] = None
    filed: list[Filed] = Field(default_factory=list)
    acts: dict[str, bool] = Field(default_factory=dict)   # item on file -> True if the rep will act on it
    ms: int = 0


class PrepRecord(BaseModel):
    """What is known in one prep: the conversation, identity, the brief, the plan and which questions are done."""
    rep_name: str = ""
    rep_id: str = ""
    convo: list[str] = Field(default_factory=list)
    asked: list[str] = Field(default_factory=list)
    said: dict[str, list[str]] = Field(default_factory=dict)
    outcomes: dict[str, str] = Field(default_factory=dict)
    identity: Identity = Field(default_factory=Identity)
    hcp: dict = Field(default_factory=dict)           # the roster match {hcp_id, name, account, location}
    not_found: int = 0
    rejected: int = 0
    unmatched: bool = False                            # nobody in the roster: prep without notes, nothing saved
    ready: Optional[bool] = None
    waiting: bool = False
    on_file: Optional[OnFile] = None
    brief: list[BriefItem] = Field(default_factory=list)
    spoken: list[str] = Field(default_factory=list)    # brief items said
    covered: list[str] = Field(default_factory=list)   # brief items already on the plan
    offered: list[str] = Field(default_factory=list)   # brief items offered at followup_items
    plan: list[PlanItem] = Field(default_factory=list)
    taken: list[str] = Field(default_factory=list)     # questions answered before they were asked
    events_open: list[str] = Field(default_factory=list)
    events_seen: list[str] = Field(default_factory=list)
    wants_to_stop: bool = False
    closed: bool = False

    def settled(self) -> bool:
        """Return True once the HCP is confirmed or the prep goes on without a roster match."""
        return self.identity.confirmed or self.unmatched

    def item(self, item_id: str) -> Optional[BriefItem]:
        return next((i for i in self.brief if i.id == item_id), None)

    def rep_words(self) -> str:
        """Return everything the rep has said in the call, lower-cased."""
        return " ".join(line[5:] for line in self.convo if line.startswith("REP: ")).lower()


# ---- the walk ----

def _open(rec: PrepRecord, q: str) -> bool:
    return q not in rec.asked and q not in rec.taken


def remindable(rec: PrepRecord) -> list[BriefItem]:
    """Return up to two open items on file that are not on the plan yet (offered together in one question)."""
    return [i for i in rec.brief if i.kind in REMINDABLE and i.id not in rec.covered][:2]


def contact_to_ask(rec: PrepRecord) -> str:
    """Return the contact of a plan item that neither the rep nor the to-do itself has named yet, else ''."""
    said = rec.rep_words()
    for p in rec.plan:
        it = rec.item(p.item) if p.item else None
        if it is None or not it.contact:
            continue
        if not _named(it.contact, said) and not _named(it.contact, p.text.lower()):
            return it.contact
    return ""


def _named(contact: str, said: str) -> bool:
    """Return True when the text names the contact.

    A contact with a proper name matches on that name; a contact without one matches on the words of its role
    ('the nurse manager' matches 'her nurses')."""
    names = re.findall(r"\b[A-Z][a-z]+\b", contact)
    words = names or [w for w in re.findall(r"[a-z]+", contact.lower()) if len(w) > 3]
    return any(w.lower() in said for w in words)


def support_relevant(rec: PrepRecord) -> bool:
    """Return True when something on file makes a support question relevant (scheduling, support or AE follow-up)."""
    return any(i.kind in ("scheduling", "support", "ae_followup") for i in rec.brief)


def next_node(rec: PrepRecord, tree: DebriefTree, budget: int = 3) -> Optional[str]:
    """Return the next node to say from the record, or None when the call is over."""
    if rec.waiting:
        return "pause"
    if "greet_ready" not in rec.asked:
        return "greet_ready"                          # still the open question after a pause at the greeting
    if rec.closed or rec.ready is False:
        return None
    for e in tree.events:                                  # the tree's order is the priority
        if e in rec.events_open:
            return tree.events[e].node
    if rec.waiting:
        return "pause"
    if rec.wants_to_stop:
        return "close" if ("close" not in rec.asked and rec.plan) else None
    if not rec.settled():
        if rec.hcp:
            return "id_confirm_match"
        if rec.identity.hcp_name and rec.not_found:
            return "id_not_found"
        return "id_who"
    if "brief" not in rec.asked:
        return "brief"
    if _open(rec, "visit_goal"):
        return "visit_goal"
    asked = sum(1 for q in QUESTIONS if q in rec.asked)
    if asked < budget:
        if _open(rec, "followup_items") and remindable(rec):
            return "followup_items"
        if _open(rec, "meeting_who") and contact_to_ask(rec):
            return "meeting_who"
        if _open(rec, "support_needed") and support_relevant(rec):
            return "support_needed"
    if "close" not in rec.asked:
        return "close"
    return None


# ---- the engine ----

class PrepEngine:
    """Runs one pre-call prep: reads each reply, folds it into the `PrepRecord` and says the next line."""

    def __init__(self, tree: DebriefTree, comprehender, rep_name: str, rep_id: str = "", budget: int = 3,
                 lookup: Optional[Callable[[Identity], Optional[dict]]] = None,
                 load: Optional[Callable[[str], tuple[Optional[OnFile], list[dict]]]] = None,
                 file_days: int = 0, seed: Optional[int] = None,
                 context: Optional[Callable[[str], dict]] = None) -> None:
        self.tree, self.comp = tree, comprehender
        self.budget, self.file_days = budget, file_days
        self._lookup, self._load, self._context = lookup, load, context
        self._dep: dict = {}                          # the HCP's DEP priority and call goal, said before the history
        self.record = PrepRecord(rep_name=rep_name, rep_id=rep_id)
        self._rng = random.Random(seed)
        self._last: tuple[str, str] = ("", "")        # (node, the line it was asked with)
        self._barriers: list[dict] = []
        self._asked_contact = ""
        self._goal_todo = None                        # future for the goal's to-do, prepared between turns
        self._said_before = ""                        # the line the reply being folded answered
        self.last_reading: Optional[PrepReading] = None

    # ---- wording ----
    def _bridge(self, name: str, **slots) -> str:
        """Return the first wording of a tree bridge that renders with the given slots, else ''."""
        for wording in (self.tree.bridges.get(name) or {}).get("say", []):
            try:
                text = wording.format(**{k: v for k, v in slots.items() if v})
            except (KeyError, IndexError):
                continue
            if text.strip():
                return text.strip()
        return ""

    def _dr(self) -> str:
        """Return how the doctor is named aloud ('Doctor <last name>')."""
        name = self.record.hcp.get("name") or self.record.identity.who()
        words = name.replace("Dr.", " ").replace("Doctor", " ").split()
        return f"Doctor {words[-1]}" if words else "the doctor"

    def _ask(self, node_id: str, **slots) -> str:
        """Return one of the node's wordings that renders with the given slots, chosen at random."""
        node = self.tree.node(node_id)
        base = {"rep": (self.record.rep_name or "").split()[0] if self.record.rep_name else "", "dr": self._dr(), **slots}
        usable = []
        for w in node.ask if node is not None else []:
            try:
                usable.append(w.format(**{k: v for k, v in base.items() if v}))
            except (KeyError, IndexError):
                continue
        if not usable:
            raise KeyError(f"{node_id}: no wording can be said")
        return self._rng.choice(usable)

    # ---- reading one reply ----
    def _topics(self, asked: str) -> dict[str, str]:
        """Return the topics a reply may also answer: the open questions and the open items on file, by id."""
        rec = self.record
        out: dict[str, str] = {}
        if not rec.settled() or asked not in _ROUTED_AT:
            return out
        for q in ("visit_goal", "support_needed"):
            if q != asked and _open(rec, q) and (q != "support_needed" or support_relevant(rec)):
                out[q] = (self.tree.questions.get(q) or {}).get("asks_for") or self.tree.node(q).topic
        for it in rec.brief:
            if it.kind in REMINDABLE and it.id not in rec.covered:
                out[it.id] = f"the rep will deal with this at the visit: {it.text}"
        return out

    def read(self, asked: str, question: str, reply: str) -> PrepReading:
        """Read one reply to `question` with the readings the asked node needs, run in parallel."""
        t0 = time.perf_counter()
        comp, pool, node = self.comp, self.comp._pool, self.tree.node(asked)
        f_events = pool.submit(comp.events, question, reply, tuple(self.record.events_seen), {})
        f_move = pool.submit(comp.move, question, reply, "", node.topic if node is not None else "")
        f_waits = pool.submit(comp.waits, reply)
        f_out = f_ident = f_match = None
        if asked in ("greet_ready", "id_who", "id_not_found"):
            f_ident = pool.submit(comp.identity, question, reply)
        if asked == "id_confirm_match":
            h = self.record.hcp
            f_match = pool.submit(comp.match_reply, h.get("name", ""), h.get("account", ""), h.get("location", ""), reply)
        elif node is not None and node.outcomes:
            f_out = pool.submit(comp.outcome, node, question, reply)
        topics = self._topics(asked)
        f_route = pool.submit(comp._route_raw, topics, reply, question) if topics else None
        out = PrepReading(events=f_events.result(), waits=f_waits.result())
        mv = f_move.result()
        out.move = mv.move
        if out.move == "stop" and not comp._ends_call(question, reply):
            out.move = "answers"
        out.outcome = f_out.result() if f_out is not None else ""
        out.identity = f_ident.result() if f_ident is not None else None
        out.match = f_match.result() if f_match is not None else None
        hits = f_route.result() if f_route is not None else []
        # a question is skipped only after the debrief's second look agrees; items on file need no second look
        questions = [f for f in hits if f.node in QUESTIONS]
        looks = [pool.submit(comp._makes_pointless, f) for f in questions]
        items = [f for f in hits if f.node not in QUESTIONS]
        # for each item on file the reply speaks to, read whether the rep will act on it or only report its status
        acts = ({f.node: pool.submit(comp.acts_on, self.record.item(f.node).text, f.quote, question)
                 for f in items if self.record.item(f.node) is not None}
                if callable(getattr(comp, "acts_on", None)) else {})
        out.filed = items + [f for f, ok in zip(questions, looks) if ok.result()]
        out.acts = {k: bool(v.result()) for k, v in acts.items()}
        out.ms = int((time.perf_counter() - t0) * 1000)
        return out

    # ---- folding it into the record ----
    def _apply_identity(self, got: Optional[IdentityReading]) -> None:
        rec = self.record
        if got is None or not (got.hcp_name or got.last_name):
            return
        rec.identity.hcp_name = got.hcp_name or got.last_name
        rec.identity.last_name = got.last_name or rec.identity.last_name
        rec.identity.account = got.account or rec.identity.account
        rec.identity.location = got.location or rec.identity.location
        hit = self._lookup(rec.identity) if callable(self._lookup) else None
        if hit:
            rec.hcp = dict(hit)
        else:
            rec.hcp = {}
            rec.not_found += 1
            if rec.not_found >= 2:
                rec.unmatched = True                   # prep without a file; nothing is saved
                self._load_brief("")

    def _load_brief(self, hcp_id: str) -> None:
        rec = self.record
        file, barriers = self._load(hcp_id) if (hcp_id and callable(self._load)) else (None, [])
        ctx = (self._context(hcp_id) or {}) if (hcp_id and callable(self._context)) else {}
        hidden = set(ctx.get("hide_barriers") or [])
        barriers = [b for b in barriers if b.get("id") not in hidden]
        rec.on_file, self._barriers, self._dep = file, barriers, dict(ctx.get("dep") or {})
        rec.brief = briefing.items(file, barriers, rec.rep_id, self.file_days, team_notes=ctx.get("team_notes"))

    def _confirm(self) -> None:
        rec = self.record
        rec.identity.confirmed = True
        self._load_brief(rec.hcp.get("hcp_id", ""))

    def _plan(self, kind: str, text: str, words: str = "", item: str = "") -> None:
        """Add an entry to the plan; the goal goes first, and an item already on the plan is not added twice."""
        if item and any(p.item == item for p in self.record.plan):
            return
        p = PlanItem(kind=kind, text=text.strip().rstrip("."), words=words, item=item)
        if kind == "goal":
            self.record.plan.insert(0, p)                  # the rep's goal leads the plan read back
        else:
            self.record.plan.append(p)

    def fold(self, asked: str, line: str, reply: str, r: PrepReading) -> None:
        """Fold one reading into the record: events, pauses, answers, skipped questions and plan entries."""
        rec = self.record
        rec.asked.append(asked)
        rec.events_open = []
        self._said_before = line
        if line:
            rec.convo.append(f"AI : {line}")
        events = [e for e in r.events if e in self.tree.events
                  and not (self.tree.events[e].not_during == "identity" and asked in IDENTITY)]
        identifier = "patient_identifier" in events
        rec.convo.append("REP: " + ("[the rep named a patient - those words are not kept]" if identifier else reply.strip()))
        rec.events_open = [e for e in events if e not in rec.events_seen or self.tree.events[e].repeatable]
        rec.events_seen += [e for e in events if e not in rec.events_seen]
        if any(self.tree.events[e].control for e in rec.events_open):
            self._unask(asked)                         # not an answer; the question is asked again
            return
        content = bool(r.outcome or r.filed or (r.identity and r.identity.hcp_name) or
                       (r.match and r.match.verdict != "UNCLEAR"))
        rec.waiting = bool(r.waits and not content)
        if rec.waiting:
            self._unask(asked)                         # 'hold on': the question stays open until after the pause
            return
        if r.move in ("resume", "will_do") and not content and not r.filed:
            self._unask(asked)                         # 'ok, go ahead' / 'sure': nothing given yet, still open
            return
        if r.move == "stop":
            rec.wants_to_stop = True
        rec.said.setdefault(asked, []).append(reply)
        if r.outcome:
            rec.outcomes[asked] = r.outcome
        # what the reply also answered or named (routing): those questions are skipped and items may go on the plan.
        # A request for the brief's details is not routed.
        filed = [] if (asked == "brief" and r.outcome == "details") else r.filed
        for f in filed:
            if f.node in QUESTIONS:
                if f.node not in rec.taken:
                    rec.taken.append(f.node)
                self._take(f.node, f.quote)
            else:
                it = rec.item(f.node)
                if it is not None and it.id not in rec.covered:
                    # the rep spoke about it, so it is not offered again. It goes on the plan only when the rep will
                    # act on it; words that only report its status keep it off the plan.
                    rec.covered.append(it.id)
                    if r.acts.get(it.id):
                        self._plan("followup", _TODO.get(it.kind, "{t}").format(t=it.text), words=f.quote, item=it.id)
        if r.move in ("off_topic", "question") and not content:
            return                                     # nothing to file; the line steers back / says the question again
        getattr(self, f"_after_{asked}", lambda *_: None)(reply, r)

    def _unask(self, asked: str) -> None:
        """Mark the last question as not asked, so it is asked again."""
        if asked not in ("pause", "presence_repeat", "no_identifiers") and self.record.asked and self.record.asked[-1] == asked:
            self.record.asked.pop()

    def _take(self, q: str, words: str) -> None:
        """Record a question the rep answered before it was asked."""
        if q == "visit_goal":
            self._goal(words)
        elif q == "support_needed" and not self._in_goal(words):
            self._plan("support", words, words=words)          # read back with the goal instead
        elif q == "meeting_who":
            self._plan("meet", f"see {contact_to_ask(self.record)}", words=words)

    def _goal(self, words: str) -> None:
        """Put the rep's goal at the head of the plan and start turning it into a to-do in the background."""
        self._plan("goal", words, words=words)
        self.record.plan[0].raw = True
        if callable(getattr(self.comp, "as_action", None)):
            # restated as a to-do between turns, off the latency path: only what it adds beyond plan items from the same
            # words. The subject is the line the rep answered, so 'this' refers to what was just said.
            already = tuple(p.text for p in self.record.plan if p.kind == "followup" and p.words and p.words in words)
            self._goal_todo = self.comp._pool.submit(self.comp.as_action, words, self._said_before, already)
        # entries filed from these same words are dropped, so they are read back once, with the goal
        norm = lambda t: " ".join(_WORD.findall((t or "").lower()))
        self.record.plan = [p for p in self.record.plan
                            if p.kind == "goal" or p.item or not p.words or norm(p.words) not in norm(words)]

    def _in_goal(self, words: str) -> bool:
        """Return True when the words are already part of the rep's goal."""
        norm = lambda t: " ".join(_WORD.findall((t or "").lower()))
        return any(norm(words) in norm(p.words or p.text) for p in self.record.plan if p.kind == "goal")

    # one handler per question: what its answer means for the record
    def _after_greet_ready(self, reply: str, r: PrepReading) -> None:
        rec = self.record
        named = r.identity is not None and bool(r.identity.hcp_name or r.identity.last_name)
        if r.outcome == "no" and not named and r.move in ("answers", "stop"):
            rec.ready = False
            return
        rec.ready = True
        self._apply_identity(r.identity)

    def _after_id_who(self, reply: str, r: PrepReading) -> None:
        if r.identity is None or not (r.identity.hcp_name or r.identity.last_name):
            if self.record.asked.count("id_who") >= 2:
                self.record.unmatched = True
                self._load_brief("")
            return
        self._apply_identity(r.identity)

    _after_id_not_found = _after_id_who

    def _after_id_confirm_match(self, reply: str, r: PrepReading) -> None:
        rec, m = self.record, r.match
        if m is None or m.verdict == "UNCLEAR":
            return
        if m.verdict in ("CONFIRMS", "SAME_DOCTOR_OTHER_PLACE"):
            self._confirm()                            # the same doctor, so their file is read
            return
        rec.rejected += 1
        rec.hcp = {}
        if rec.rejected >= 2:
            rec.unmatched = True
            self._load_brief("")
            return
        if m.verdict == "OTHER_DOCTOR" and m.doctor:
            self._apply_identity(IdentityReading(hcp_name=m.doctor, account=m.account, location=m.location))
        else:
            rec.identity = Identity()                  # ask who, again

    def _after_brief(self, reply: str, r: PrepReading) -> None:
        # a reply to the brief that says what the rep will do is the goal, so the goal question is not asked.
        # This is decided by the readings (routing filed something, or the reply gives more information), not by words.
        if r.outcome != "details" and (r.filed or r.move == "more_info") and _open(self.record, "visit_goal"):
            self.record.taken.append("visit_goal")
            self._goal(reply)

    def _after_visit_goal(self, reply: str, r: PrepReading) -> None:
        if r.move in ("answers", "more_info", "correction"):
            self._goal(reply)

    def _after_followup_items(self, reply: str, r: PrepReading) -> None:
        rec = self.record
        if r.outcome == "yes" and not any(f.node in rec.offered for f in r.filed):
            for item_id in rec.offered:                # 'yes' to the items offered, as offered
                it = rec.item(item_id)
                if it is not None and it.id not in rec.covered:
                    rec.covered.append(it.id)
                    self._plan("followup", _TODO.get(it.kind, "{t}").format(t=it.text), item=it.id)

    def _after_meeting_who(self, reply: str, r: PrepReading) -> None:
        if r.outcome == "yes":
            self._plan("meet", f"see {self._asked_contact}", words=reply)

    def _after_support_needed(self, reply: str, r: PrepReading) -> None:
        # only a reply READ as naming support goes on the plan: with an unread outcome, 'No, I'm fine.' was put on the plan
        # as a support item and read back in the plan (demo run, 2026-12-14)
        if r.outcome == "needs":
            self._plan("support", reply, words=reply)

    def _after_close(self, reply: str, r: PrepReading) -> None:
        rec = self.record
        if r.outcome == "more" or (r.move in ("more_info", "correction") and r.outcome != "done"):
            # an addition stands on its own, so it is restated with no subject; this runs after the reply is read
            status, todo = self._todo(reply, "", timeout=4.0)
            self._plan("note", todo or reply, words=reply)
            rec.plan[-1].raw = status != "ok"
            rec.outcomes["close"] = "more"
        rec.closed = True

    def _after_ae_reported(self, reply: str, r: PrepReading) -> None:
        self._plan("note", f"adverse event heard before the visit - {'reported' if r.outcome == 'reported' else 'to be reported'}")

    def _after_pqc_reported(self, reply: str, r: PrepReading) -> None:
        self._plan("note", f"possible product quality issue - {'reported' if r.outcome == 'reported' else 'to be reported'}")

    # ---- the next line ----
    def _todo(self, words: str, about: str, timeout: float = 3.0) -> tuple[str, str]:
        """Turn the rep's words into a to-do now, waiting up to `timeout`. Returns `as_action`'s (status, text), or
        ('fail', '') on time-out or error."""
        if not callable(getattr(self.comp, "as_action", None)):
            return "fail", ""
        try:
            return self.comp._pool.submit(self.comp.as_action, words, about).result(timeout=timeout)
        except Exception:
            return "fail", ""

    def _settle_goal(self, timeout: float = 2.0) -> None:
        """Apply the goal's pending to-do: use it when faithful, drop the goal when it adds nothing beyond other plan
        items, otherwise keep the rep's own words."""
        fut, self._goal_todo = self._goal_todo, None
        goal = next((p for p in self.record.plan if p.kind == "goal"), None)
        if fut is None or goal is None:
            return
        try:
            status, todo = fut.result(timeout=timeout)
        except Exception:
            return
        if status == "ok":
            goal.text, goal.raw = todo, False
        elif status == "none":
            self.record.plan.remove(goal)

    @staticmethod
    def _join(xs: list[str]) -> str:
        return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + ", and " + xs[-1]

    def _recap(self) -> str:
        """Return the plan read back as to-dos. Entries with no faithful to-do are said as the rep's own words, never
        reworded."""
        self._settle_goal()
        rec = self.record
        raw = [p.text for p in rec.plan if p.raw]
        todo = [p.text for p in rec.plan if not p.raw]
        if not raw and not todo:
            return self._bridge("plan_empty", dr=self._dr())
        if not raw:
            return self._bridge("plan_recap", dr=self._dr(), items=self._join(todo))
        lines = [self._bridge("plan_goal", dr=self._dr(), goal="; ".join(raw))]
        if todo:
            lines.append(self._bridge("plan_also", items=self._join(todo)))
        return " ".join(x for x in lines if x)

    def _brief_line(self) -> tuple[str, bool]:
        """Return the brief's spoken text and whether more is on file than was said."""
        rec = self.record
        # a note another rep logged is always said (it is what the rep does not know yet); the cap counts the rest
        team = [i for i in rec.brief if i.kind == "team_note"]
        say = [i for i in rec.brief if i.kind != "team_note"][:SPOKEN] + team
        say.sort(key=lambda i: rec.brief.index(i))
        rec.spoken = [i.id for i in say]
        lines = [briefing.opening(rec.on_file, rec.brief, self._bridge, self._dr(), rec.rep_id, self._dep)]
        lines += [briefing.sentence(i, self._bridge, self._barriers) for i in say]
        rest = len(rec.brief) - len(say)
        return " ".join(x for x in lines if x), rest > 0

    def _details_line(self) -> str:
        """Return the brief items not yet said, and mark them as said."""
        rec = self.record
        rest = [i for i in rec.brief if i.id not in rec.spoken]
        rec.spoken += [i.id for i in rest]
        return " ".join(briefing.sentence(i, self._bridge, self._barriers) for i in rest)

    def _say(self, node_id: str, r: Optional[PrepReading]) -> str:
        """Return the line for a node, filling its slots from the record."""
        rec = self.record
        pending = self._last[1]
        if node_id == "presence_repeat":
            return self._ask(node_id, pending_question=pending)
        if node_id == "id_confirm_match":
            h = rec.hcp
            where = f"{h.get('account')} in {h.get('location')}" if h.get("location") else h.get("account", "")
            return self._ask(node_id, dr_full=h.get("name", ""), account=where)
        if node_id == "id_not_found":
            return self._ask(node_id, said=rec.identity.who() or "that name")
        if node_id == "followup_items":
            offer = remindable(rec)
            rec.offered = [i.id for i in offer]
            # an AE follow-up on file is a STATUS ('the team reported it to the safety line'), not a to-do: offered by what it
            # is about. Offered as its words, it read 'Should I put these on your plan too: the team reported it ...?'
            names = ["the follow-up on last time's adverse event" if i.kind == "ae_followup" else i.text for i in offer]
            return self._ask(node_id, items=names[0] if len(names) == 1 else f"{names[0]}, and {names[1]}")
        if node_id == "meeting_who":
            self._asked_contact = contact_to_ask(rec)
            return self._ask(node_id, contact=self._asked_contact)
        if node_id == "close":
            return f"{self._recap()} {self._ask(node_id)}"
        return self._ask(node_id)

    def _prefix(self, asked: str, r: Optional[PrepReading]) -> str:
        """Return what is said before the next question: a steer-back, or the brief's remaining details."""
        if r is None:
            return ""
        if r.move == "off_topic":
            return self._bridge("steer_back")
        if asked == "brief" and r.outcome == "details":
            return self._details_line()
        return ""

    def _next(self, r: Optional[PrepReading] = None, asked: str = "") -> Optional[str]:
        """Return the next line to say, or None when nothing more is said."""
        rec = self.record
        prefix = self._prefix(asked, r)
        again = r is not None and r.move in ("off_topic", "question") and asked in rec.asked and not r.filed \
            and not r.outcome and asked not in ("close",) and not rec.waiting
        if again and self._last[1]:
            line = self._last[1]                        # the same question again, after a steer-back or 'what was that?'
            return " ".join(x for x in (prefix, line) if x)
        node_id = next_node(rec, self.tree, self.budget)
        if node_id is None:
            if rec.ready is False:
                return None if rec.closed else self._finish(self._bridge("not_ready"))
            rep = (rec.rep_name or "").split()[0] if rec.rep_name else ""
            parts = []
            if rec.outcomes.get("close") == "more" and rec.plan:
                last = rec.plan[-1]
                parts.append(self._bridge("added_what", what=last.text) if not last.raw else self._bridge("added"))
                parts.append(self._recap())             # the plan changed, so it is read back again
            parts.append(self._bridge("signoff", rep=rep))
            return self._finish(" ".join(x for x in parts if x))
        if node_id == "brief":
            text, more = self._brief_line()
            if more:
                line = f"{text} {self._bridge('brief_more', n=str(len(rec.brief) - len(rec.spoken)))}"
                self._last = ("brief", line)
                return " ".join(x for x in (prefix, line) if x)
            rec.asked.append("brief")                   # nothing more to offer: straight on to the goal
            rec.convo.append(f"AI : {text}")
            follow = self._next()
            return " ".join(x for x in (prefix, text, follow) if x)
        line = self._say(node_id, r)
        ack = None if (prefix or node_id in ("greet_ready", "pause", "presence_repeat", "close", "id_confirm_match")
                       or r is None) else self._rng.choice(list(self.tree.acks) + [None])
        self._last = (node_id, line)
        return " ".join(x for x in (prefix, ack, line) if x)

    def _finish(self, line: str) -> Optional[str]:
        """Close the call with a final line."""
        self.record.closed = True
        self._last = ("", line)
        return line or None

    # ---- the call ----
    def open(self) -> str:
        """Return the bot's opening line."""
        line = self._next() or ""
        self._spoken = line
        return line

    def turn(self, reply: str) -> Optional[str]:
        """Read one rep reply and return the bot's next line, or None once the call is closed."""
        asked, line = self._last
        if not asked or self.record.closed:
            return None
        # the reply is read against the whole line the rep heard, including any details said before the question.
        # `_last` keeps the bare question, for saying it again.
        line = getattr(self, "_spoken", "") or line
        if asked in ("pause", "presence_repeat"):
            # after a pause the reply is read against the question that was left open, as in the debrief
            self.record.waiting = False
            self.record.asked.append(asked)
            asked = next_node(self.record, self.tree, self.budget) or asked
        r = self.read(asked, line, reply)
        self.last_reading = r
        self.fold(asked, line, reply, r)
        out = self._next(r, asked)
        self._spoken = out or ""
        return out