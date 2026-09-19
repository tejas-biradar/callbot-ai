"""The debrief engine: fold a reply into the record, walk the tree, say it in approved words.

Discipline and intelligence are kept apart on purpose. WHAT is asked comes only from the tree
(policy.next_node) and every question is a domain wording. What makes the bot sensible when the
rep leaves the script lives in `fold`: it works out what the reply DID - answered, said more,
corrected, asked back, drifted, wants to stop - files the content where it belongs on the tree
(or under `unscripted`), and leaves an unanswered question open to be asked once more. The only
generated speech is a short restatement of what the rep said, in front of a tree question.

`DebriefEngine` runs a live call. `ReplaySystem` drives the same record + walk over the domain
team's scripted calls for the gate (apps/replay_eval): teacher-forced, roster result taken from
the script because it is a fact about the world.
"""

from __future__ import annotations

import random
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from callbot.debrief.comprehend import Comprehender
from callbot.debrief.corpus import Script
from callbot.debrief.inventory import Inventory, strip_ack
from callbot.debrief.policy import RE_ASKS_PENDING, Env, next_node, pending_question
from callbot.debrief.record import TurnReading, VisitRecord
from callbot.debrief.tree import DebriefTree

# Replies to these carry nothing to read ("Okay." while the roster is checked).
_NO_CONTENT = ("id_lookup", "pause")


def fold(record: VisitRecord, tree: DebriefTree, comprehender: Comprehender,
         asked: str, question: str, reply: str) -> TurnReading:
    """One exchange into the record: the node that was asked, then what the rep said.

    It only orchestrates; each step below owns one concern and says what it does NOT touch:
      _begin            bookkeeping on the line that was just asked
      _read_against     WHICH question the reply is read against (a line that asked nothing; a pause)
      _raise_events     interrupts (adverse event, identifier, cut-off reply, 'hold on') - never the content
      _only_flow        'hold on' / 'okay, go ahead': about the flow of the call, nothing to record
      _take_content     corrections, patients, volunteered answers, the answer itself
      _take_identity    who was visited, the roster match, other physicians
      _take_closure     ready / confirmed / closed
    """
    _begin(record, asked)
    if not (reply or "").strip():
        return TurnReading()
    node_id, unasked = _read_against(record, tree, asked)
    reading = comprehender.read(node_id, question, reply, record)
    at_opener = node_id in tree.placement_at
    has_content = bool(reading.outcome
                       or (at_opener and reading.placement and (reading.placement.cases or reading.placement.flags))
                       or (reading.identity and (reading.identity.hcp_name or reading.identity.account))
                       or (reading.match is not None and reading.match.verdict != "UNCLEAR"))
    events = _raise_events(record, tree, reading, asked, node_id, has_content, reply)
    if any(tree.events[e].control for e in events):
        return reading                                         # not an answer - and an identifier is never stored
    for x in reading.said:                                     # what the rep SAID, whatever else the reply did
        record.facts.setdefault(x.fact, [])
        if x.quote not in record.facts[x.fact]:
            record.facts[x.fact].append(x.quote)
    if _only_flow(record, tree, reading, events, asked, node_id, unasked, has_content):
        return reading
    if not _take_content(record, tree, reading, node_id, unasked, has_content, at_opener, reply):
        return reading                                         # stopped, drifted, or did not answer: nothing more to take
    _take_identity(record, reading, node_id)
    _take_closure(record, tree, reading, node_id, reply)
    return reading


def _begin(record: VisitRecord, asked: str) -> None:
    record.asked.append(asked)
    record.events_open.clear()            # an event is followed up on the reply just heard, or not at all
    if asked == "close":
        record.reopen = False
    if asked == record.reask:
        if not record.reask_free:
            record.reasked.append(asked)      # only an evasion uses up the one re-ask
        record.reask, record.reask_free = "", False
    if asked == "no_identifiers" and "identifier_case" not in record.flags:
        record.flags.append("identifier_case")


def _read_against(record: VisitRecord, tree: DebriefTree, asked: str) -> tuple[str, bool]:
    """(the question the reply is read against, whether that question has not been asked yet).
    Whatever is said is READ - even in reply to a line that asked nothing: an adverse event or a patient's name said
    while 'the roster is being checked' must never be thrown away, and no word count decides that 'Okay.' carries
    nothing. After a pause the rep asked for, the reply is read against the question still open; when that one is
    settled, against the one that comes next ('okay - I met Dr. Fulton' answers it before it is asked)."""
    node_id = pending_question(record) if (asked in RE_ASKS_PENDING or asked in _NO_CONTENT) else asked
    if asked == "pause" and node_id and node_id != record.reask and record.said.get(node_id):
        ahead = next_node(record, tree, None, None)
        if ahead and ahead not in RE_ASKS_PENDING and ahead not in _NO_CONTENT and ahead != "close":
            return ahead, True
    return node_id, False


def _raise_events(record: VisitRecord, tree: DebriefTree, reading: TurnReading, asked: str, node_id: str,
                  has_content: bool, reply: str) -> list[str]:
    events = []
    for e in reading.events:
        ev = tree.events[e]
        if ev.node == asked and not ev.control:                # this reply ANSWERS that event's follow-up
            continue                                           # (a second 'are you there?' is a second one)
        if ev.not_during == "identity" and node_id in tree.identity_nodes():
            continue                                           # the doctor's name is not a patient identifier
        canon = tree.node(node_id).id if tree.node(node_id) is not None else node_id
        if ev.only_after and canon not in ev.only_after:
            continue                                           # 'which step?' belongs to barrier questions
        if ev.control and e != "patient_identifier" and (has_content or reading.move not in ("answers", "question", "resume")):
            continue        # "Yes, I can capture it now" / "did you catch the game?" are not presence checks
        if e in record.events_seen and not ev.repeatable:
            continue
        events.append(e)
    # priority between two readings, by measurement: having to go ENDS the call, a question to the assistant is ANSWERED -
    # neither is a pause ('let me end it there, another meeting in a minute'; 'wait, repeat that for me')
    if reading.waits and reading.move not in ("stop", "question") and "hold_on" in tree.events and "hold_on" not in events:
        events.append("hold_on")          # the rep is STILL asking for a moment when the reply ends (its own reading, by meaning)
    record.events_open = events
    reading.acted = list(events)
    record.events_seen += [e for e in events if e not in record.events_seen]
    for e in events:
        if tree.events[e].repeatable and not tree.events[e].control:
            record.event_words.setdefault(e, []).append(reply)
    return events


def _only_flow(record: VisitRecord, tree: DebriefTree, reading: TurnReading, events: list[str], asked: str, node_id: str,
               unasked: bool, has_content: bool) -> bool:
    """'hold on a second' / 'okay, go ahead': about the FLOW of the call, nothing to record. A question the rep left
    hanging stays open and is simply asked again (it does not use up the one re-ask)."""
    silent = asked in _NO_CONTENT or unasked                   # the line just said asked nothing of its own
    waits = "hold_on" in events and not has_content and not reading.filed
    if not (waits or (silent and not has_content and not reading.filed and reading.move != "correction")):
        return False
    if waits and not silent and node_id in tree.identity_nodes() + tuple(tree.branch_node_ids()) and not record.said.get(node_id):
        _leave_open(record, tree, node_id, free=True)
    return True


def _take_content(record: VisitRecord, tree: DebriefTree, reading: TurnReading, node_id: str, unasked: bool,
                  has_content: bool, at_opener: bool, reply: str) -> bool:
    """What the reply SAID about the visit. Returns whether it ANSWERED the question it was read against."""
    if reading.move == "answers" and not reading.addresses_asked:
        reading.move = "more_info"                             # relevant, but not an answer to what was asked
    move = reading.move
    if node_id == "close" and reading.outcome != "yes" and move != "stop":
        record.reopen = True                                   # the recap was not confirmed: correct, then offer again
    if move == "stop" and node_id != "greet_ready":
        record.wants_to_stop = True
        return False
    if move in ("off_topic", "question") and not has_content:
        _leave_open(record, tree, node_id, free=True)          # nothing to file; the question stays open
        return False
    # filed under another question and NOT under the one asked: it did not answer the one asked
    answered = has_content or (move == "answers" and reading.addresses_asked)
    if move == "correction" or (node_id == "close" and reading.outcome != "yes" and reading.filed):
        move = reading.move = "correction"                     # a change to the note at the close IS a correction
        record.corrections.append(reply)
    if reading.placement is not None:                          # patients can change at ANY point in the call
        before = (record.identified, record.started, [c.phase for c in record.cases], list(record.flags))
        record.place(reading.placement, tree.flags, merge=not at_opener)
        reading.changed_record = before != (record.identified, record.started, [c.phase for c in record.cases], list(record.flags))
    for f in reading.filed:                                    # volunteered: filed where it belongs on the tree
        record.said.setdefault(f.node, []).append(f.quote)
        if f.node not in record.volunteered:
            record.volunteered.append(f.node)
        if f.node in record.unanswered:                        # a question left open earlier is now answered
            record.unanswered.remove(f.node)
        if f.node == record.reask:
            record.reask, record.reask_free = "", False
        if reading.filed_outcomes.get(f.node):
            record.outcomes[f.node] = reading.filed_outcomes[f.node]
        if move == "correction":                               # the rep's latest words on that question
            reading.changed_record = True
            if f.node not in record.corrected:
                record.corrected.append(f.node)
    # A reply that ANSWERED is already kept, verbatim, against its question. Only a reply that did not
    # answer, and that the tree has no place for, is 'unscripted'.
    if move == "more_info" and not at_opener and not reading.filed and reading.placement is None:
        record.unscripted.append(reply)
    if not answered:
        if not unasked:
            _leave_open(record, tree, node_id, free=move == "correction")
        return False
    if unasked:
        record.asked.append(node_id)                           # answered before it was asked: it will not be asked
    record.said.setdefault(node_id, []).append(reply)
    if reading.outcome or reading.tells:
        record.outcomes[node_id] = reading.outcome or reading.tells
    return True


def _take_identity(record: VisitRecord, reading: TurnReading, node_id: str) -> None:
    """Who was visited. The roster match is applied by MEANING (`_rep_wins`); other physicians are never merged into who
    was visited; nothing here touches the visit's content."""
    if node_id in ("id_confirm_match", "id_what_differs") and reading.match is not None:
        _rep_wins(record, reading.match)
    elif node_id == "id_spell_last" and reading.identity is not None and reading.identity.last_name:
        record.identity.last_name = reading.identity.last_name      # the spelling settles the last name
    if reading.identity is None or node_id in ("id_confirm_match", "id_what_differs"):
        return
    got = reading.identity
    if node_id in ("closing_insights", "other_hcps_names"):
        names = list(got.other_names) or ([got.hcp_name] if node_id == "other_hcps_names" and got.hcp_name else [])
        for name in names:
            if name and name.lower() not in [o["name"].lower() for o in record.others]:
                record.others.append({"name": name, "matched": None})
        return
    ident = record.identity
    ident.last_name = ident.last_name or got.last_name         # 'Dr. Shah' said first stands; a later 'shah gouse' does not move it
    ident.hcp_name = got.hcp_name or ident.hcp_name
    ident.has_first_and_last_name = ident.has_first_and_last_name or got.has_first_and_last_name
    ident.account = got.account or ident.account
    ident.location = got.location or ident.location


def _take_closure(record: VisitRecord, tree: DebriefTree, reading: TurnReading, node_id: str, reply: str) -> None:
    """Ready, confirmed, closed - the three yes/no moments of the call, each with what ELSE the rep said kept."""
    if node_id == "greet_ready" and reading.outcome:
        # 'yes - give me a second to park': a rep who asks for a moment is never 'not ready' (that would END the call)
        record.ready = True if reading.outcome == "yes" else (None if reading.waits else False)
    if (node_id in ("id_confirm_match", "id_confirm_as_provided") and reading.outcome == "yes"
            and not (node_id == "id_confirm_match" and record.identity.match_rejected)):
        record.identity.confirmed = True
    if reading.says_more and not reading.filed and node_id in tree.frame and reply not in record.unscripted:
        record.unscripted.append(reply)                        # 'yes, and also ...': the 'also' is kept word for word
    if node_id == "close" and reading.outcome == "yes":
        # 'yes, close it - and no training is needed': the rep SAID yes. What they added is kept and said back, and the
        # note is closed; reading the whole recap out again (live gate) was the robot, not the listener.
        record.closed = True


def _rep_wins(record: VisitRecord, match) -> None:
    """THE REP'S WORD WINS. What the reply to the roster match MEANS (a `MatchReading`) is applied: whatever the rep
    gives replaces the roster's version, which is kept for the log. Nothing here compares strings."""
    ident = record.identity
    if match.verdict in ("CONFIRMS", "UNCLEAR"):
        return                                                 # confirmed below / asked once more
    ident.roster = ident.roster or " at ".join(x for x in (ident.hcp_name, ident.where()) if x)
    ident.match_rejected = True
    ident.gave_detail = ident.gave_detail or bool(match.doctor or match.account or match.location)
    if match.verdict == "OTHER_DOCTOR" and match.doctor:
        ident.doctor_changed, ident.hcp_name, ident.last_name = True, match.doctor, ""
        ident.has_first_and_last_name = len(match.doctor.replace("Dr.", " ").replace("Doctor", " ").split()) >= 2
        ident.account, ident.location = match.account, match.location      # the roster's place belonged to the roster's doctor
    else:                                                      # the SAME doctor, somewhere else
        if match.account:
            ident.account, ident.location = match.account, match.location  # the roster's city belonged to the roster's account
        elif match.location:
            ident.location = match.location                    # same account, another office or city


def _ordinal(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def _leave_open(record: VisitRecord, tree: DebriefTree, node_id: str, free: bool = False) -> None:
    """The question was not answered: ask it once more, then let the walk move on. `free`: the rep
    asked something, drifted or corrected - that is not an evasion and does not use up the re-ask
    (bounded, so a call can never loop)."""
    if node_id in tree.identity_nodes() or node_id == "close":
        return                                  # identity has its own flow; a close is simply offered again later
    if free and record.asked.count(node_id) < 3:      # never the same question more than three times
        record.reask, record.reask_free = node_id, True
    elif node_id not in record.reasked and record.asked.count(node_id) < 3:
        record.reask, record.reask_free = node_id, False
    elif node_id not in record.unanswered:
        record.unanswered.append(node_id)


class DebriefEngine:
    def __init__(self, tree: DebriefTree, inventory: Inventory, comprehender: Comprehender, rep_name: str,
                 env: Optional[Env] = None, richness: Optional[int] = None, seed: Optional[int] = None) -> None:
        self.tree, self.inv, self.comprehender = tree, inventory, comprehender
        self.env, self.richness = env or Env(), richness
        self.record = VisitRecord(rep_name=rep_name)
        self._rng = random.Random(seed)
        self._last: tuple[str, str] = ("", "")
        self._pending_line = ""
        self._asked_as: dict[str, str] = {}             # node -> the exact wording it was asked in
        self.pronouns: tuple[str, str] = ("", "")      # ("she", "her") from the roster, when it has them
        self.recap_on_close = True                     # read the note back before the close question
        self.roster_hit: Optional[dict] = None
        self._summaries: dict[tuple[str, str], object] = {}   # (node, words) -> the restatement being prepared
        self.turn_ms = 0

    def _slots(self) -> dict:
        r, ident = self.record, self.record.identity
        surname, full, account = ident.surname(), ident.who(), ident.where()   # said back as written: 'Doctor Shah', never 'Doctor gouse'
        nxt = (r.started + 1) if r.started is not None and r.identified and r.identified > r.started else None
        return {"rep": r.rep_name.split()[0] if r.rep_name else "", "dr": f"Doctor {surname}" if surname else "",
                # 'the 2nd or 3rd patient': the next to start and the newest identified, from the counts
                "nth": _ordinal(nxt) if nxt else "",
                # ...only when those two ARE the patients in between: '4 identified, 1 started' gave 'the 2nd or 4th'
                "nth2": _ordinal(r.identified) if nxt and r.identified == nxt + 1 else "",
                # a wording that needs the HCP's pronoun is only used when the pronoun is KNOWN
                "dr_full": full, "account": account, "he": self.pronouns[0], "his": self.pronouns[1]}

    def _bridge(self, name: str, **slots) -> str:
        """The glue around a tree question; the first wording whose slots can all be filled."""
        for wording in (self.tree.bridges.get(name) or {}).get("say", []):
            try:
                text = wording.format(**{k: v for k, v in slots.items() if v})
            except KeyError:
                continue
            if text.strip():
                return text.strip()
        return ""

    def _prefix(self, reading: Optional[TurnReading], reply: str) -> str:
        """What the bot says about the reply it just heard, before its next question."""
        if reading is None:
            return ""
        if reading.move == "question":
            recap = self.record.summary()            # the patients as recorded, in the rep's own words
            return self._bridge("recap", recap=recap + ".") if recap else self._bridge("recap_nothing")
        if reading.move == "off_topic":
            return self._bridge("steer_back")
        if reading.move == "correction":                      # never claim a correction that changed nothing
            return self._bridge("corrected") if reading.changed_record else self._bridge("noted", reflection=reading.reflection)
        if reading.move == "resume":
            return ""                                          # 'okay, go ahead': nothing to acknowledge, just carry on
        if reading.filed or reading.move == "more_info" or reading.says_more:
            # say back WHAT WAS VOLUNTEERED - the part that skips a question (restated in wave 2)
            return self._bridge("noted", reflection=reading.reflection)
        return ""

    def _say(self, node_id: str, reading: Optional[TurnReading] = None, reply: str = "") -> tuple[str, str]:
        """(the spoken line, the bare tree question inside it - "" when none was freshly asked)."""
        slots = self._slots()
        prefix = self._prefix(reading, reply)
        if node_id == "presence_repeat":
            return self.inv.render(node_id, {**slots, "pending_question": self._pending_line}, rng=self._rng), ""
        if node_id == self.record.reask:                       # the SAME wording, flagged as a return to it
            again = self._bridge("reask", pending_question=self._asked_as.get(node_id) or self._pending_line)
            return f"{prefix} {again}".strip(), ""
        bare = None
        for tier in self.tree.tiers(node_id, self.record.present(), self.record):
            try:                                      # a tier nobody can fill (an unknown pronoun) must not lose the question
                bare = self.inv.render(node_id, slots, rng=self._rng, only=tier)
                break
            except KeyError:
                continue
        if bare is None:
            raise KeyError(f"{node_id}: no wording can be said")
        if node_id == "close":
            if reading is not None and reading.outcome == "no" and not prefix:
                return self._bridge("correct_what"), ""         # the pending question stays the close
            if self.recap_on_close and not self.record.wants_to_stop:
                prefix = " ".join(x for x in (prefix, self._bridge("recap_close", recap=self.record.recap(self.tree.recap, self.summaries()))) if x)
        ack = None if (prefix or node_id in ("greet_ready", "pause")) else self._rng.choice(self.inv.acks + [None, None])
        return " ".join(x for x in (prefix, ack, bare) if x), bare

    def _next(self, reading: Optional[TurnReading] = None, reply: str = "") -> Optional[str]:
        for _ in range(8):
            node_id = next_node(self.record, self.tree, self.env, self.richness)
            if node_id is None:
                return None
            try:
                line, bare = self._say(node_id, reading, reply)
                break
            except KeyError:
                # No wording of this question can be filled from what is known. A live call never dies
                # on that: the question is skipped, the gap is on record, the walk goes on.
                self.record.asked.append(node_id)
                self.record.not_asked.append(node_id)             # NOT 'unanswered': the rep was never asked
        else:
            return None
        if bare and node_id not in RE_ASKS_PENDING and node_id != "id_lookup":
            self._pending_line = strip_ack(bare)
            self._asked_as[node_id] = self._pending_line
        self._last = (node_id, line)
        if node_id == "id_lookup" and self.record.others and self.record.asked.count("id_lookup") >= 1:
            for o in self.record.others:               # the OTHER physicians are really looked up: 'I found matches' must be true
                if o.get("matched") is None:
                    o["matched"] = (bool(self.env.lookup_name(o["name"])) if callable(self.env.lookup_name)
                                    else self.env.others_matched)
        if node_id == "id_lookup" and callable(self.env.lookup) and self.record.asked.count("id_lookup") == 0:
            hit = self.env.lookup(self.record.identity)
            self.env.roster_match, self.roster_hit = hit is not None, hit
            if hit:                                    # what is said back is the ROSTER's record, in full
                ident = self.record.identity
                ident.hcp_name, ident.account = hit.get("name") or ident.hcp_name, hit.get("account") or ident.account
                ident.location, ident.has_first_and_last_name = hit.get("location") or ident.location, True
                ident.roster_doctor, ident.roster_account, ident.roster_location = ident.hcp_name, ident.account, ident.location
            self.record.asked.append("id_lookup")
            after = self._next()
            return f"{line} {strip_ack(after)}" if after else line
        return line

    def open(self) -> Optional[str]:
        return self._next()

    def _prepare_recap(self) -> None:
        """Long answers on the recap's questions are restated BETWEEN turns (off the latency path): by the time the rep
        is asked to confirm the note, the restatements are ready."""
        pool, make = getattr(self.comprehender, "_pool", None), getattr(self.comprehender, "summarise", None)
        if pool is None or make is None:
            return
        limit = int(self.tree.recap.get("max_words", 28))
        for node in self.tree.recap.get("nodes") or {}:
            words = self.record.recap_words(node)
            if len(words.split()) > limit and (node, words) not in self._summaries:
                n = self.tree.node(node)
                self._summaries[(node, words)] = pool.submit(make, n.topic if n is not None else node, words)

    def summaries(self, wait: float = 2.5) -> dict[str, str]:
        """node -> the restatement of what is on record NOW (a correction made since is a different text, so an old
        restatement is never used); missing when it failed its checks or is not ready: the rep's own words are read."""
        out = {}
        for node in self.tree.recap.get("nodes") or {}:
            fut = self._summaries.get((node, self.record.recap_words(node)))
            if fut is not None:
                try:
                    text = fut.result(timeout=wait)
                except Exception:
                    text = ""
                if text:
                    out[node] = text
        return out

    def signoff(self) -> str:
        """The last spoken line once the rep has confirmed the note (a voice call must not end in silence). What the rep
        ADDED while confirming ('yes - and no training is needed') is said back first, so they hear it was captured."""
        last = getattr(self, "last_reading", None)
        noted = self._bridge("noted", reflection=last.reflection) if (last is not None and last.says_more) else ""
        return " ".join(x for x in (noted, self._bridge("signoff", rep=self._slots()["rep"])) if x)

    def turn(self, reply: str) -> Optional[str]:
        asked, question = self._last
        reading = fold(self.record, self.tree, self.comprehender, asked, question, reply)
        self.last_reading, self.turn_ms = reading, reading.ms
        self._prepare_recap()
        return self._next(reading, reply)


class ReplaySystem:
    """The gate's view of the core: the next node at every scripted turn."""

    def __init__(self, inventory: Inventory, tree: Optional[DebriefTree] = None, workers: int = 16,
                 richness: Optional[int] = None) -> None:
        from callbot.config import Settings
        from callbot.llm.factory import build_llm_from_settings
        self.inv, self.tree = inventory, tree or DebriefTree.load()
        self.comprehender = Comprehender(build_llm_from_settings(Settings(), "classifier"), self.tree)
        self.workers, self.richness = workers, richness
        self.preds: dict[str, list[str]] = {}
        self.told: dict[str, list[set[str]]] = {}      # per turn: the questions the rep had ALREADY answered unasked
        self.records: dict[str, VisitRecord] = {}

    def _run(self, script: Script, seq: list[str]) -> None:
        record = VisitRecord(rep_name=script.rep)
        env = Env(roster_match="id_spell_last" not in seq, others_matched="other_hcps_confirm" in seq)
        walkable = self.tree.branch_node_ids()
        preds, told = [], []
        for i, t in enumerate(script.turns):
            pred = next_node(record, self.tree, env, self.richness) or "<end>"
            preds.append(pred)
            told.append(set(record.volunteered))
            if pred != seq[i] and pred in walkable and pred not in seq[i:]:
                # The script never asks this. Live, it would have been asked and answered and the
                # call would go on; teacher forcing must not let it block every later turn.
                # (Bookkeeping for the gate only - the miss itself is still counted.)
                record.passed.append(pred)
            if pred != seq[i] and pred == record.reask:
                record.reask = ""                  # the script moved on; so does the replay
            fold(record, self.tree, self.comprehender, seq[i], t.ai, t.user)
            if seq[i] == "id_lookup":
                for o in record.others:
                    o["matched"] = env.others_matched if o.get("matched") is None else o["matched"]
        self.preds[script.id], self.records[script.id], self.told[script.id] = preds, record, told

    def prepare(self, scripts: list[Script], labels: dict[str, list[str]]) -> None:
        with ThreadPoolExecutor(self.workers) as ex:
            list(ex.map(lambda s: self._run(s, labels[s.id]), scripts))
        print(f"comprehension: {self.comprehender.calls} model calls, {self.comprehender.hits} cache hits")

    def next_intent(self, script: Script, upto: int, history) -> str:
        return self.preds[script.id][upto]
