"""The debrief engine: fold a reply into the record, walk the tree, say it in approved words.

Discipline and intelligence are kept apart on purpose. WHAT is asked comes only from the tree
(policy.next_node) and every question is a domain wording. What makes the bot sensible when the
rep leaves the script lives in `fold`: it works out what the reply DID - answered, said more,
corrected, asked back, drifted, wants to stop - files the content where it belongs on the tree
(or under `unscripted`), and leaves an unanswered question open to be asked once more. The only
generated speech is a short restatement of what the rep said, in front of a tree question.

`DebriefEngine` runs a live call. `ReplaySystem` drives the same record + walk over the domain
team's scripted calls for the gate (postcall/tools/replay_eval): teacher-forced, roster result taken from
the script because it is a fact about the world.
"""

from __future__ import annotations

import random
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from callbot.core.comprehend import Comprehender
from callbot.postcall.corpus import Script
from callbot.postcall.inventory import Inventory, strip_ack
from callbot.postcall.policy import RE_ASKS_PENDING, Env, decide, next_node, pending_question
from callbot.core.record import TurnReading, VisitRecord
from callbot.core.tree import DebriefTree

# Replies to these carry nothing to read ("Okay." while the roster is checked).
_NO_CONTENT = ("id_lookup", "pause")
_READY_FLOW = ("greet_ready", "pause")   # where the rep's first words may already be the debrief
# a documented barrier's outcome as it is SAID when stating what will be written to the account's file
_BARRIER_STATUS = {"resolved": "resolved", "partly_resolved": "partly resolved", "still_open": "still open",
                   "disputed": "disputed, for review", "no_update": "no update this visit"}


def fold(record: VisitRecord, tree: DebriefTree, comprehender: Comprehender,
         asked: str, question: str, reply: str, on_wave1=None, spoken: Optional[str] = None) -> TurnReading:
    """One exchange into the record: the node that was asked, then what the rep said. `spoken`: the line actually said
    when it was not the question ('Go ahead.' after the rep agreed to spell) - the memory keeps what was said, the
    readings get the question the reply answers.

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
    if (spoken or question or "").strip():
        record.convo.append(f"AI : {(spoken or question).strip()}")
    if not (reply or "").strip():
        return TurnReading()
    node_id, unasked = _read_against(record, tree, asked)
    reading = (comprehender.read(node_id, question, reply, record, on_wave1=on_wave1) if on_wave1 is not None
               else comprehender.read(node_id, question, reply, record))
    at_opener = node_id in tree.placement_at
    has_content = bool(reading.outcome
                       or (at_opener and reading.placement and (reading.placement.cases or reading.placement.flags))
                       or _identity_content(reading, node_id)
                       or (reading.match is not None and reading.match.verdict != "UNCLEAR"))
    events = _raise_events(record, tree, reading, asked, node_id, has_content, reply)
    record.convo.append("REP: " + _memorable(reply, reading, events, has_content))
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


def barrier_slots(record: VisitRecord) -> dict:
    """The documented account barriers bound to this call, as wording slots: barrier_1 = its spoken form, barrier_1_when."""
    out = {}
    for b in record.account_barriers:
        out[f"barrier_{b.get('slot')}"] = b.get("say", "")
        out[f"barrier_{b.get('slot')}_when"] = b.get("when", "")
        out[f"barrier_{b.get('slot')}_label"] = b.get("label", "")
    return out


def question_for(record: VisitRecord, tree: DebriefTree, node_id: str) -> str:
    """The question as a READING is shown it. A documented-barrier question is shown with ITS barrier, in the wording the
    record licenses: without it, every barrier would be read as the same generic question - and share one cached reading."""
    if node_id.startswith("account_barrier_"):
        slots = {**{k: v for k, v in barrier_slots(record).items() if v}, "dr": "the doctor"}
        for wording in tree.wordings(node_id, record.present(), record):
            try:
                return wording.format(**slots)
            except (KeyError, IndexError):
                continue
    return tree.canonical(node_id)


def _identity_content(reading: TurnReading, node_id: str) -> bool:
    """Did the reply give what THIS identity question asked for? The spelling question is answered by a last name, the
    city question by a location - the doctor's or account's name given elsewhere is not an answer to them."""
    got = reading.identity
    if got is None:
        return False
    if node_id == "id_spell_last":
        return bool(got.last_name)
    if node_id == "id_city_state":
        return bool(got.location or got.account)     # an account named instead of the city is still their answer
    return bool(got.hcp_name or got.account)


def _placed(reading: TurnReading) -> bool:
    return reading.placement is not None and bool(reading.placement.cases or reading.placement.flags)


def _tells_the_visit(record: VisitRecord, tree: DebriefTree, reading: TurnReading) -> bool:
    """Did the reply tell something about the VISIT beyond the question it answered: a patient not mentioned before (and
    placed on the record), an event to follow up (an adverse event ...), or an answer to a later question? Read from what
    the readings found - never from the barrier's own words, which would otherwise always 'tell' the visit."""
    placed = reading.placement is not None and bool(reading.placement.cases or reading.placement.flags)
    events = any(e in tree.events and not tree.events[e].control for e in reading.acted)
    return bool((reading.about_patients and placed) or reading.filed or events)


def _memorable(reply: str, reading: TurnReading, events: list[str], has_content: bool) -> str:
    """What the MEMORY of the conversation keeps of a reply. A patient identifier is stored NOWHERE - not in the log, not
    in the memory the next readings are shown - and chatter that is not about the visit is not kept either."""
    if "patient_identifier" in events:
        return "[the rep named a patient - those words are not kept]"
    if reading.move == "off_topic" and not has_content:
        return "[small talk, not about the visit]"
    return reply.strip()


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
    # 'sure' / 'okay, one second' to a request for information: the rep AGREES to give it and has not yet. Nothing to
    # record; the question stays open and the next line waits for it ('Go ahead.'). Live (domain review, 2026-09-22),
    # 'sure' to 'can you spell the last name?' was taken as the spelling and the walk moved on - in three calls of three.
    agrees = reading.move == "will_do" and not has_content and not reading.filed
    if not (waits or agrees or (silent and not has_content and not reading.filed and reading.move != "correction")):
        return False
    barrier_nodes = tuple(n for n in tree.frame if n.startswith("account_barrier_"))
    if ((waits or agrees) and not silent and not record.said.get(node_id)
            and node_id in tree.identity_nodes() + tuple(tree.branch_node_ids()) + ("opener_broad",) + barrier_nodes):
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
    if move == "correction" and node_id != "close" and not (record.cases or record.identified is not None
                                                            or any(tree.asks_for(n) and not n.startswith("id_") for n in record.said)):
        # A correction corrects something ON RECORD. '3 patients - actually 4 identified now' in the opening narrative
        # changes nothing we hold yet: it is the answer. Live it was met with 'Thanks - I've corrected that.'
        move = reading.move = "answers"
        answered = True
    if move == "correction" or (node_id == "close" and reading.outcome != "yes" and reading.filed):
        move = reading.move = "correction"                     # a change to the note at the close IS a correction
        record.corrections.append(reply)
    if reading.placement is not None:                          # patients can change at ANY point in the call
        before = (record.identified, record.started, [c.phase for c in record.cases], list(record.flags))
        # at the opener, MERGE with patients already placed (a reply before the opener may have placed them)
        record.place(reading.placement, tree.flags, merge=not at_opener or bool(record.cases))
        reading.changed_record = before != (record.identified, record.started, [c.phase for c in record.cases], list(record.flags))
    if reading.about_patients:
        record.patients_said = True
    if (node_id == "id_confirm_match" and reading.outcome == "yes" and not record.past_opener()
            and _placed(reading)):
        # 'yes that's him - he has a patient on INLEXZO ...': the visit was told with the confirmation (comprehend.read
        # reads it as the open question would). The open question would ask for what was just said: it is taken with these
        # words, and the walk goes on from what they placed - as for a documented barrier answered up front.
        record.taken.append("opener_broad")
        record.said.setdefault("opener_broad", []).append(reply)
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
    upfront = (node_id.startswith("account_barrier_") and record.barrier_position == "start"
               and record.asked.count(node_id) == 1 and not record.past_opener())
    if upfront and move in ("answers", "more_info") and _tells_the_visit(record, tree, reading):
        # The answer to 'Any update?' ALSO told the visit ('still pending for one patient - and she's identified a new
        # eligible patient'): the open question that follows would ask for what was just said. It is taken with these
        # words, and the walk goes on from what they placed ('Is Doctor Marsh proceeding ... for that case?'). A reply
        # that only gives the barrier's status tells nothing about the visit: the open question is asked (reviewer note
        # on the domain flow, 2026-09-30; docs/postcall/DOMAIN_FLOW.md section 8).
        record.taken.append("opener_broad")
        record.said.setdefault("opener_broad", []).append(reply)
    if (move == "more_info" and not at_opener and not reading.filed and reading.placement is None
            and reply not in record.said.get("opener_broad", [])):
        record.unscripted.append(reply)
        if reading.reflection:
            record.unscripted_said[reply] = reading.reflection
    if upfront and not reading.outcome and move not in ("question", "off_topic", "stop", "correction"):
        # "Any update?" answered with the visit ('yeah so we covered a lot, she's got two ...'), or with nothing that
        # states a status: the content was read above (placement, routing, unscripted); the barrier is not re-asked now
        # and not written as 'no update' - it comes back ONCE before the close (domain flow review, finding 2)
        if node_id not in record.barrier_deferred:
            record.barrier_deferred.append(node_id)
        return False
    if not answered:
        if not unasked:
            _leave_open(record, tree, node_id, free=move == "correction")
        return False
    if unasked:
        record.asked.append(node_id)                           # answered before it was asked: it will not be asked
    record.said.setdefault(node_id, []).append(reply)
    if reading.outcome or reading.tells:
        record.outcomes[node_id] = reading.outcome or reading.tells
        if node_id.startswith("account_barrier_"):
            record.barrier_answer_at[node_id] = len(record.convo)     # what the rep says AFTER this may revise it
    elif (tree.questions.get(node_id) or {}).get("unread_means") and move == "answers":
        # An ANSWER that states none of the outcomes means what the tree says it means (`questions[*].unread_means`).
        # Domain review 7: 'oh I missed on that' to the barrier question was logged 'unread' and the bot moved on in
        # silence - nothing reached the next visit. It is no update: the barrier stays open, becomes a next-visit topic,
        # and the rep HEARS that on the next line, so a wrong reading can still be corrected. Marked as a default.
        record.outcomes[node_id] = reading.outcome = tree.questions[node_id]["unread_means"]
        if node_id not in record.defaulted:
            record.defaulted.append(node_id)
    return True


def _take_identity(record: VisitRecord, reading: TurnReading, node_id: str) -> None:
    """Who was visited. The roster match is applied by MEANING (`_rep_wins`); other physicians are never merged into who
    was visited; nothing here touches the visit's content."""
    if node_id in ("id_confirm_match", "id_what_differs") and reading.match is not None:
        _rep_wins(record, reading.match)
    elif node_id == "id_spell_last" and reading.identity is not None and reading.identity.last_name:
        record.identity.last_name = reading.identity.last_name      # the spelling settles the last name
        record.identity.spelled = True
    if reading.identity is None or node_id in ("id_confirm_match", "id_what_differs", "id_spell_last"):
        return
    got = reading.identity
    if node_id == "id_city_state":
        # The reply to 'what city and state?' gives the location. An ACCOUNT named instead is taken only when none is
        # known yet (the domain's review call: 'boston medical center'), and the same words are never both: live,
        # 'cleveland Ohio' was read into both fields and the rep heard 'Dr. Chao at cleveland Ohio in cleveland Ohio'.
        ident = record.identity
        account = got.account if got.account and got.account.strip().lower() != (got.location or "").strip().lower() else ""
        ident.location = got.location or (account if ident.account and not got.location else "") or ident.location
        if account and not ident.account:
            ident.account = account
        return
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
    if node_id == "greet_ready":
        # Ending the call is the one thing here that cannot be taken back, so 'not ready' needs the rep to SAY it: an answer
        # to the ready question that declines ('not at the moment'). 'yes - give me a second to park' is a wait, not a no.
        # And a rep who starts giving the debrief IS ready - live, 'yes just a moment' ... 'I have met with dr shah' was read
        # as a 'no' to the ready question, and the bot closed the call on a rep who had just begun. What they said is then
        # heard by the memory against the questions that come next ('who did you meet?').
        if reading.outcome == "yes":
            record.ready = True
        elif reading.waits:
            record.ready = None
        elif reading.outcome == "no" and reading.move in ("answers", "stop"):
            record.ready = False
        elif reading.move in ("more_info", "answers") or reading.says_more or reading.filed:
            record.ready = True                                # they are telling us about the visit: that is ready
    if (node_id in ("id_confirm_match", "id_confirm_as_provided") and reading.outcome == "yes"
            and not (node_id == "id_confirm_match" and record.identity.match_rejected)):
        record.identity.confirmed = True
    if (reading.says_more and not reading.filed and node_id in tree.frame and reply not in record.unscripted
            and reply not in record.said.get("opener_broad", [])):
        record.unscripted.append(reply)                        # 'yes, and also ...': the 'also' is kept word for word
        if reading.reflection:
            record.unscripted_said[reply] = reading.reflection
    if node_id == "close" and reading.outcome == "yes":
        # 'yes, close it - and no training is needed': the rep SAID yes. What they added is kept and said back, and the
        # note is closed; reading the whole recap out again (live gate) was the robot, not the listener.
        record.closed = True


def hear_for(record: VisitRecord, tree: DebriefTree, comprehender, node_id: str) -> dict:
    """The memory reading for ONE proposed question (`policy.decide`), on the conversation as it stands. When the rep's
    earlier words answer a question that has outcomes, the outcome is read from those words too - the questions it
    opens depend on it."""
    question = question_for(record, tree, node_id)
    h = comprehender.hear(record.convo, node_id, question)
    node = tree.node(node_id)
    # A SHORT reply belongs to the question it answered. 'not at the moment' was given to the support question and then
    # closed the barriers question too - a wrong skip, which is the costly mistake. The record already knows which
    # question those words were recorded under, so this needs no reading and cannot be argued with.
    words = (h.get("words") or "").strip()
    if words and len(words.split()) <= 8:
        # A reply belongs to the question it answered - 'Yes.' to the roster confirmation included. The one exception is the
        # ready-to-log flow (the ready question, the pause): what a rep says THERE may be the first words of the debrief
        # ('yes just a moment' ... 'I have met with dr shah' is the answer to 'who did you meet?'). Excluding every
        # question without an `asks_for` instead freed 'Yes.' to answer later questions, and the hand suite fell 147 -> 132.
        owner = next((n for n, said in record.said.items() if n != node_id and n not in _READY_FLOW
                      and any(_sentences(words) == _sentences(w) for w in said)), "")
        if owner:
            h = {**h, "words": "", "gives": "NOTHING", "restated": "", "ruled_out": None}
    if node_id in ("id_who", "id_name") and h.get("words"):
        got = comprehender.identity(question, h["words"])       # the SAME reading the identity questions use, on the heard words
        ident = record.identity
        ident.last_name = ident.last_name or got.last_name
        ident.hcp_name = got.hcp_name or ident.hcp_name
        ident.has_first_and_last_name = ident.has_first_and_last_name or got.has_first_and_last_name
        ident.account = got.account or ident.account
        ident.location = got.location or ident.location
        named = bool(ident.hcp_name) if node_id == "id_who" else ident.has_first_and_last_name
        h = {**h, "gives": "ALL" if named else "NOTHING", "ruled_out": None}     # decided by what the identity reading FOUND
    options = (node.outcomes or node.tells) if node is not None else None
    if options and h.get("gives") in ("PART", "ALL") and not h.get("ruled_out"):
        # A question with a closed set of outcomes is ANSWERED when the rep's words STATE one of them - the outcome reading
        # decides that, with the rep's words as proof ("wasn't ready to put anything on the calendar" = not scheduled). The
        # memory reading's own PART/ALL flipped between runs on exactly those words.
        got = comprehender.outcome(node, question, h["words"].replace(" ... ", ". "), options)
        bound = next((b for b in record.account_barriers if f"account_barrier_{b.get('slot')}" == node_id), {})
        item = bound.get("say", "")

        def same_item(words: str) -> bool:
            # the stricter reading (the item's TOPIC, a quote as proof) when there is one: 'about_item' took 'planned for
            # next month at the surgery center' as an update on 'no buy-and-bill process at the surgery center' (demo run)
            if callable(getattr(comprehender, "raises_item", None)):
                return comprehender.raises_item(item, words, bound.get("label", ""))
            return comprehender.about_item(item, words)
        if got and item and (tree.questions.get(node_id) or {}).get("taken_needs_same_item") \
                and (callable(getattr(comprehender, "raises_item", None)) or callable(getattr(comprehender, "about_item", None))) \
                and not same_item(h["words"]):
            # words about something ELSE are not an answer to this item: it is asked (a wrong 'resolved' on the account's
            # file and a question the rep never heard is the costliest mistake this question can make)
            got, h = "", {**h, "words": "", "gives": "NOTHING", "restated": ""}
        # Some outcomes are only ever an answer to the question ITSELF (tree `questions[*].outcomes_only_when_asked`):
        # 'no update' said earlier in the call does not exist - 'the Blue Cross PA thing came up again' was read as no
        # update and the question was never asked. The words then build the question instead ('Where does that stand now?').
        if got and got in ((tree.questions.get(node_id) or {}).get("outcomes_only_when_asked") or []):
            got = ""
            h = {**h, "gives": "PART"}
        if got:
            record.outcomes[node_id] = got
            if (tree.questions.get(node_id) or {}).get("answered_by_outcome"):
                h = {**h, "gives": "ALL"}              # a 'whether' question: a stated outcome IS its answer
        elif h.get("gives") == "ALL" and (tree.questions.get(node_id) or {}).get("taken_only_with_outcome"):
            h = {**h, "gives": "PART"}                 # passed over only when a stated outcome can be written for it
    return h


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


def _sentences(words: str) -> list[str]:
    """The rep's sentences inside a quote, normalised - to compare what the bot has already said back (its own speech)."""
    return [" ".join(re.findall(r"[a-z0-9']+", p.lower())) for p in re.split(r"\.\.\.|…|(?<=[.!?;])\s+", words or "") if p.strip()]


# who logged a documented barrier, as said aloud when the rep raises the same item (`_barrier_matched_line`)
_COUNTERPART = {"field reimbursement manager": "the field reimbursement manager", "account manager": "the account manager",
                "another rep": "another rep", "rep call note": "another rep", "msl": "the MSL"}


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
        # a memory of the conversation DECIDES the next line whenever the comprehender can hear it (a test double may not)
        self.record.memory = callable(getattr(comprehender, "hear", None))
        self.hear_ahead = 0                            # how many upcoming questions are heard WHILE the reply is read (latency)
        self.file_days = 0                             # how old a fact from an earlier call may be and still be SAID (0 = any)
        self._rng = random.Random(seed)
        self._last: tuple[str, str] = ("", "")
        self._pending_line = ""
        self._asked_as: dict[str, str] = {}             # node -> the exact wording it was asked in
        self._read_as = ""                              # set by _say when the line said is not the question ('Go ahead.')
        self._spoken: Optional[str] = None              # ...that line, kept for the memory; the readings get the question
        self.pronouns: tuple[str, str] = ("", "")      # ("she", "her") from the roster, when it has them
        self.recap_on_close = True                     # read the note back before the close question
        self.roster_hit: Optional[dict] = None
        self.barrier_matches: list[str] = []           # account-barrier nodes the rep raised unasked (matched to the file)
        self.gate = None                               # node id -> may it be asked? (the compliance check; None = always)
        self._summaries: dict[tuple[str, str], object] = {}   # (node, words) -> the restatement being prepared
        self.turn_ms = 0

    def _hear(self, node_id: str) -> dict:
        return hear_for(self.record, self.tree, self.comprehender, node_id)

    def _file_prefix(self, node_id: str) -> str:
        """What the LAST call left, said before the question it bears on - so the rep confirms or corrects it instead of
        repeating it. Said once each, and never as something the rep said in THIS call."""
        f = self.record.on_file
        if f is None:
            return ""
        rep_id = self.record.rep_id_key
        raised_up_front = any(n.startswith("account_barrier_") for n in self.record.asked)
        if node_id == self.tree.opening_question() and raised_up_front and "counts" not in self.record.file_voiced:
            self.record.file_voiced.append("counts")   # two 'Last time you logged ...' lines in a row, and 'Anything else'
            return ""                                  # after a read-back of counts, did not parse (review finding 4)
        if node_id == self.tree.opening_question() and f.counts() and "counts" not in self.record.file_voiced:
            if not f.counts_fresh(self.file_days):
                return ""                              # still on file, but too old to read back as 'last time'
            self.record.file_voiced.append("counts")
            mine = f.mine(rep_id, f.counts_rep or f.rep_id)
            return self._bridge("file_counts" if mine else "file_counts_other", counts=f.counts())
        words = (self.record.heard.get(node_id) or {}).get("from_file") or ""
        if words and node_id not in self.record.file_voiced:
            item = next((i for i in f.open_items if i.node == node_id and i.restated == words), None)
            if item is not None and not item.fresh(self.file_days):
                return ""
            self.record.file_voiced.append(node_id)
            mine = f.mine(rep_id, (item.rep_id if item is not None else f.rep_id))
            return self._bridge("from_file" if mine else "from_file_other", heard=words.rstrip("."))
        return ""

    def _heard_prefix(self, node_id: str, about_this_question: bool) -> str:
        """What the line says BEFORE its question because of what the rep already said.

        Always: whatever was taken as answered, or found not applicable, on the way here - that is about OTHER questions,
        and it must never pass in silence. About THIS question only when `about_this_question`: the caller knows whether
        the wording it is going to use asks for something those words do not give."""
        taken = list(self.record.say_back[:2])
        parts = [self._barrier_taken_line(x) or self._heard_line("heard_taken", x, always=True) for x in taken]
        self.record.say_back.clear()
        h = self.record.heard.get(node_id) or {}
        if not parts and about_this_question and self._worth_saying(node_id, h):
            parts.append(self._heard_line("heard_part", h))
        for x in taken + ([h] if parts and not taken else []):
            self.record.said_back += [s for s in _sentences(x.get("words") or "") if s not in self.record.said_back]
        return " ".join(p for p in parts if p)

    def _worth_saying(self, node_id: str, h: dict) -> bool:
        return bool(h.get("words")) and h.get("at") == len(self.record.convo) and node_id != self.record.reask \
            and not node_id.startswith("id_") and self._new_to_say(h["words"]) and not self._just_said(h["words"])

    def _just_said(self, words: str) -> bool:
        """Do these words cover the WHOLE of the reply just heard? Then saying them back tells the rep nothing they do not
        know: 'You said: "Nothing more on that". What did the doctor say about ...?'
        Saying back PART of a long reply is the opposite - it shows which part was heard, and which question it answers
        ('You mentioned the remaining 3 are not scheduled yet. Do you know where the insertion will take place?')."""
        last = next((line[4:] for line in reversed(self.record.convo) if line.startswith("REP:")), "")
        quoted = set(_sentences(words))
        last_sentences = _sentences(last)
        return bool(last_sentences) and all(s in quoted for s in last_sentences)

    def _new_to_say(self, words: str) -> bool:
        """The bot says a thing back ONCE. Live, 'the office isn't ready to put anything on the calendar' was said back before
        three questions in a row - a person acknowledges it once and moves on."""
        return any(s not in self.record.said_back for s in _sentences(words))

    def _heard_line(self, bridge: str, heard: dict, always: bool = False) -> str:
        """What was heard, said aloud: the checked restatement; else the rep's OWN words when they are short; else - only for
        something taken or dropped, which must never pass in silence - a plain line that claims nothing."""
        if heard.get("restated"):
            return self._bridge(bridge, heard=heard["restated"])
        words = (heard.get("words") or "").split(" ... ")[-1].strip().rstrip(".")       # joined passages: the latest one
        if words and len(words.split()) <= 16:
            return self._bridge("heard_quote", heard=words)
        if not always:
            return ""
        # the question's plain line from the tree ('whether the doctor is going ahead with INLEXZO'), not its topic
        # description: 'On whether the HCP is proceeding, delaying, not starting or undecided, I have what you said earlier.'
        # was said to a rep (client demo run, 2026-11-03)
        sentence = (self.tree.flow_labels.get(heard.get("node") or "") or {}).get("sentence") or ""
        topic = sentence[:1].lower() + sentence[1:] if sentence and "{" not in sentence else heard.get("topic") or ""
        return self._bridge("heard_taken_plain", topic=topic)

    def _missing_part(self, node_id: str, slots: dict) -> Optional[str]:
        """A question that asks for TWO things, one of which the rep already gave: only the other is asked."""
        h, parts = self.record.heard.get(node_id) or {}, self.tree.parts(node_id)
        missing = [m for m in (h.get("missing") or []) if m in parts]
        if not parts or h.get("at") != len(self.record.convo) or h.get("gives") != "PART" or not (0 < len(missing) < len(parts)):
            return None
        for wording in parts[missing[0]].get("ask") or []:
            try:
                return wording.format(**{k: v for k, v in slots.items() if v})
            except (KeyError, IndexError):
                continue
        return None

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
                "dr_full": full, "account": account, "he": self.pronouns[0], "his": self.pronouns[1], **barrier_slots(r)}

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

    def _short(self, node_id: str) -> str:
        """The question's SHORT form (tree `questions[*].short`), said when the bot COMES BACK to it - after 'which one?',
        after a pause - instead of the whole long line again (live: the barrier said twice in one breath)."""
        slots = {k: v for k, v in self._slots().items() if v}
        for wording in (self.tree.questions.get(node_id) or {}).get("short") or []:
            try:
                return wording.format(**slots)
            except (KeyError, IndexError):
                continue
        return ""

    def _clarify_line(self, node_id: str) -> str:
        """What THIS question means or refers to, when the rep asks ('the new patient or the old one?'): the domain's own
        clarification from the tree, else a plain 'I mean <topic>.' - never the recap of what is recorded, which answers
        a different question. Live (domain review, 2026-09-22): 'Here is what I have on that: 2 identified.'"""
        slots = self._slots()
        for wording in self.tree.clarify(node_id):
            try:
                return wording.format(**{k: v for k, v in slots.items() if v})
            except (KeyError, IndexError):
                continue
        node = self.tree.node(node_id)
        return self._bridge("clarify_plain", topic=node.topic if node is not None else "")

    def _start_barrier_match(self, asked: str, reply: str) -> dict:
        """A documented barrier the bot has not raised yet, brought up by the REP: read in PARALLEL with the reply (off the
        turn's critical path) whether the words are about that same item, and where it stands. The bot then says it was
        already on the account's file, and who logged it ('that matches what the field reimbursement manager logged in
        August') - the account's intelligence, not only this call's (client demo feedback, 2026-10-08)."""
        rec, comp = self.record, self.comprehender
        pool = getattr(comp, "_pool", None)
        if (pool is None or not rec.account_barriers or not (reply or "").strip()
                or not callable(getattr(comp, "raises_item", None)) or not callable(getattr(comp, "outcome", None))):
            return {}
        if not (rec.identity.confirmed or asked in ("id_confirm_match", "id_confirm_as_provided")):
            return {}
        out = {}
        for b in rec.account_barriers:
            nid = f"account_barrier_{b.get('slot')}"
            node = self.tree.node(nid)
            if node is None or nid == asked or nid in rec.asked or nid in rec.taken or nid in rec.not_applicable:
                continue
            out[nid] = (pool.submit(comp.raises_item, b.get("say", ""), reply, b.get("label", "")),
                        pool.submit(comp.outcome, node, question_for(rec, self.tree, nid), reply))
        return out

    def _take_barrier_match(self, matching: dict, reply: str) -> None:
        rec = self.record
        if not matching or not rec.identity.confirmed or rec.identity.match_rejected or rec.identity.doctor_changed:
            return
        for nid, (f_about, f_outcome) in matching.items():
            try:
                if not f_about.result():
                    continue
                outcome = f_outcome.result() or ""
            except Exception:
                continue
            rec.taken.append(nid)
            rec.said.setdefault(nid, []).append(reply)
            if outcome:
                rec.outcomes[nid] = outcome
            rec.say_back.append({"node": nid, "matched": True, "restated": "", "words": reply, "topic": ""})
            self.barrier_matches.append(nid)
            return                                       # one barrier per reply: the line names one record

    def _barrier_matched_line(self, b: dict, nid: str) -> str:
        """'That matches what the field reimbursement manager logged in August: <the record>.' + the status to be written."""
        say, when = (b.get("say") or "").strip().rstrip("."), b.get("when") or ""
        if b.get("mine"):
            line = self._bridge("barrier_matched_mine", when=when, say=say)
        elif b.get("source") in _COUNTERPART:
            line = self._bridge("barrier_matched_other", who=_COUNTERPART[b["source"]], when=when, say=say)
        else:
            line = self._bridge("barrier_matched_file", say=say)
        name = {"resolved": "barrier_resolved" if b.get("mine") else "barrier_reported_resolved",
                "partly_resolved": "barrier_partly", "still_open": "barrier_matched_still_open"}.get(self.record.outcomes.get(nid, ""), "")
        return " ".join(x for x in (line, self._bridge(name) if name else "") if x)

    def _barrier_taken_line(self, taken: dict) -> str:
        """A documented barrier NOT asked because the rep had already said where it stands: what is said is the STATUS that
        will be written to the account (a quote of the rep's words would not tell them what we understood)."""
        node = taken.get("node", "")
        if not node.startswith("account_barrier_"):
            return ""
        b = next((x for x in self.record.account_barriers if f"account_barrier_{x.get('slot')}" == node), {})
        if taken.get("matched"):
            return self._barrier_matched_line(b, node)
        status = _BARRIER_STATUS.get(self.record.outcomes.get(node, ""), "")
        if not status:
            return ""
        return self._bridge("barrier_taken", label=b.get("label") or "that item", status=status)

    def _barrier_said_back(self, reading: TurnReading, reply: str) -> str:
        """The answer to a documented-barrier question, said back as the STATUS that will be written to the account, so a
        wrong reading is heard before the note closes. The rep's words are then counted as said back: the recap and the
        sweep do not repeat them."""
        asked = getattr(self, "_asked_now", "")
        if not asked.startswith("account_barrier_") or not reading.outcome:
            return ""
        b = next((x for x in self.record.account_barriers if f"account_barrier_{x.get('slot')}" == asked), {})
        status = _BARRIER_STATUS.get(reading.outcome, "")
        if reading.says_more and reading.reflection and status:
            # the answer ALSO told the visit ('still pending for one patient - and she has a new eligible patient'): both
            # are said back - the checked restatement of the reply, then the status that will be written - so the rep
            # hears the news was heard before the next question builds on it
            line = " ".join(x for x in (reading.reflection, self._bridge(
                "barrier_status_after_news", label=b.get("label") or "that item", status=status)) if x)
            self.record.said_back += [s for s in _sentences(reply) if s not in self.record.said_back]
            return line
        name = {"resolved": "barrier_resolved" if b.get("mine") else "barrier_reported_resolved",
                "partly_resolved": "barrier_partly", "still_open": "barrier_still_open",
                "no_update": "barrier_no_update", "disputed": "barrier_disputed"}.get(reading.outcome, "")
        line = self._bridge(name) if name else ""
        if line:
            self.record.said_back += [s for s in _sentences(reply) if s not in self.record.said_back]
        return line

    def _prefix(self, reading: Optional[TurnReading], reply: str) -> str:
        """What the bot says about the reply it just heard, before its next question."""
        if reading is None:
            return ""
        if reading.move == "question":
            if (reading.asks_about or "").upper() in ("ABOUT_THE_QUESTION", "REPEAT"):
                return ""                            # the line itself answers it: the question made clear, or said again
            recap = self.record.summary()            # the patients as recorded, in the rep's own words
            return self._bridge("recap", recap=recap + ".") if recap else self._bridge("recap_nothing")
        if reading.move == "off_topic":
            return self._bridge("steer_back")
        if reading.move == "correction":                      # never claim a correction that changed nothing
            return self._bridge("corrected") if reading.changed_record else self._bridge("noted", reflection=reading.reflection)
        if reading.move == "resume":
            return ""                                          # 'okay, go ahead': nothing to acknowledge, just carry on
        barrier = self._barrier_said_back(reading, reply)
        if barrier:
            return barrier
        if reading.filed or reading.move == "more_info" or reading.says_more:
            # say back WHAT WAS VOLUNTEERED - the part that skips a question (restated in wave 2)
            return self._bridge("noted", reflection=reading.reflection)
        return ""

    def _say(self, node_id: str, reading: Optional[TurnReading] = None, reply: str = "") -> tuple[str, str]:
        """(the spoken line, the bare tree question inside it - "" when none was freshly asked)."""
        slots = self._slots()
        prefix = self._prefix(reading, reply)
        if node_id.startswith("id_") and reading is not None and reading.move not in ("question", "off_topic", "correction"):
            # who was visited is said back by the confirmation line itself; a generated 'Noted - ...' here once turned
            # 'no account is boston medical center' into 'there is no account for that medical center'
            prefix = ""
        if node_id == "presence_repeat":
            return self.inv.render(node_id, {**slots, "pending_question": self._pending_line}, rng=self._rng), ""
        self._read_as = ""
        pending = self._asked_as.get(node_id) or self._pending_line
        again = node_id == self.record.reask or (reading is not None and node_id == self._last[0])
        if again and pending and reading is not None and reading.move == "will_do":
            # the rep agreed to give it ('sure'): the bot WAITS for it - never the question over again, never a
            # 'coming back to my question' after a rep who said they would answer
            self._read_as = pending
            return self._bridge("go_ahead"), ""
        if again and pending and reading is not None and reading.move == "question":
            kind = (reading.asks_about or "").upper()
            if kind == "REPEAT":
                return pending, ""
            if kind == "ABOUT_THE_QUESTION":                       # what the question MEANS, then the question
                # a question may have its own line after a clarification (tree `questions[*].after_clarify`): the
                # clarification already names the item, so the short form naming it again asked the same thing twice
                after = next(iter((self.tree.questions.get(node_id) or {}).get("after_clarify") or []), "")
                return " ".join(x for x in (self._clarify_line(node_id), after or self._short(node_id) or pending) if x), ""
        if node_id.startswith("account_barrier_"):
            b = next((x for x in self.record.account_barriers if f"account_barrier_{x.get('slot')}" == node_id), {})
            if b.get("file_node") and b["file_node"] not in self.record.file_voiced:
                self.record.file_voiced.append(b["file_node"])      # raised here: not said again before its question
            if node_id in self.record.barrier_deferred and node_id in self.record.asked:
                back = (self._bridge("barrier_return", label=b.get("label") or "")
                        or self._bridge("barrier_return", say=b.get("say") or ""))
                return " ".join(x for x in (prefix, back) if x).strip(), back
        if node_id == self.record.reask:                       # the SAME wording, flagged as a return to it
            again = self._bridge("reask", pending_question=self._short(node_id) or self._asked_as.get(node_id) or self._pending_line)
            heard = self._heard_prefix(node_id, about_this_question=False)
            return " ".join(x for x in (prefix, heard, again) if x).strip(), ""
        # WHICH wording, before deciding whether to say anything back: a say-back earns its place only when the wording
        # that follows asks for something the heard words do not give (the missing half; a catch-all with OTHER).
        bare = self._missing_part(node_id, slots)
        # A documented account barrier never builds on a PARTIAL hearing: live, 'partly heard' turned into 'You mentioned
        # the formulary review earlier' to a rep who never had. It is asked in full, or passed over only when the rep
        # stated where it stands (taken, with the status said back).
        heard_here = (self._worth_saying(node_id, self.record.heard.get(node_id) or {})
                      and not node_id.startswith("account_barrier_"))
        if bare is None and heard_here and self.tree.after_heard(node_id, self.record):
            bare = next((w for w in self.tree.after_heard(node_id, self.record) if "{" not in w), None)
        heard = " ".join(x for x in (self._file_prefix(node_id),
                                     self._heard_prefix(node_id, about_this_question=bare is not None)) if x)
        # What the rep VOLUNTEERED this turn is news and is said back first; the heard say-back only replaces a prefix that
        # says nothing of its own ('Noted - I've captured that.'), and otherwise follows it.
        says_nothing = not prefix or prefix == self._bridge("noted", reflection="")
        if heard and says_nothing:
            prefix = heard
        elif heard:
            prefix = f"{prefix} {heard}"
        for tier in ([] if bare else self.tree.tiers(node_id, self.record.present(), self.record)):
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

    def _recheck_barriers(self) -> None:
        """Before the close: a status given UP FRONT is heard again against what the rep said after it. A later stated
        status that is about the SAME item replaces the early one and is said back (review finding 3)."""
        rec, comp = self.record, self.comprehender
        if not (callable(getattr(comp, "outcome", None)) and callable(getattr(comp, "about_item", None))):
            return
        for b in rec.account_barriers:
            nid = f"account_barrier_{b.get('slot')}"
            at = rec.barrier_answer_at.get(nid)
            if at is None or nid in rec.barrier_rechecked:
                continue
            rec.barrier_rechecked.append(nid)
            later = " ".join(line[5:] for line in rec.convo[at:] if line.startswith("REP: "))
            node = self.tree.node(nid)
            if not later.strip() or node is None:
                continue
            got = comp.outcome(node, question_for(rec, self.tree, nid), later)
            # only a CHANGE OF STATE revises it: live, a later bare mention ('the Blue Cross PA thing came up again') was
            # read as partly_resolved and overwrote the rep's own 'still pending'
            if got in ("resolved", "disputed") and got != rec.outcomes.get(nid) and comp.about_item(b.get("say", ""), later):
                rec.outcomes[nid] = got
                rec.said.setdefault(nid, []).append(later)
                rec.corrected.append(nid) if nid not in rec.corrected else None
                rec.say_back.append({"node": nid, "restated": "", "words": "", "topic": node.topic})

    def _next(self, reading: Optional[TurnReading] = None, reply: str = "") -> Optional[str]:
        for _ in range(8):
            node_id = decide(self.record, self.tree, self.env, self.richness, self._hear if self.record.memory else None)
            if node_id == "close" and "close" not in self.record.asked and self.record.barrier_answer_at:
                self._recheck_barriers()
            if node_id is None:
                return None
            if self.gate is not None and not self.gate(node_id):
                # a question added during the call that the compliance check did not clear (or not in time): passed over,
                # on record as never asked, and the walk goes on
                self.record.asked.append(node_id)
                self.record.not_asked.append(node_id)
                self.record.blocked.append(node_id)
                continue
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
        self._last, self._spoken = (node_id, line), None
        if self._read_as:                                 # 'Go ahead.' was said: the reply is read against the question it waits for
            self._last, self._spoken = (node_id, self._read_as), line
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
        # the last recap was NOT confirmed (the close ran out of asks while the rep was still correcting it): the note is
        # kept with their correction, and they are told so - 'The note is closed' after 'No, that is still wrong' was false
        unconfirmed = self.record.reopen and not self.record.closed and not self.record.wants_to_stop
        line = (self._bridge("signoff_unconfirmed", rep=self._slots()["rep"]) if unconfirmed else "")             or self._bridge("signoff", rep=self._slots()["rep"])
        return line if unconfirmed else " ".join(x for x in (noted, line) if x)

    def _start_hearing_ahead(self, asked: str, question: str, reply: str, spoken: Optional[str] = None) -> None:
        """Guess the next questions on a COPY of the record (the one just asked taken as answered) and start their memory
        readings now. A wrong guess is only tokens; a right one takes the reading off the turn's critical path."""
        if not (self.hear_ahead and self.record.memory and (reply or "").strip()
                and callable(getattr(self.comprehender, "hear_ahead", None))):
            return
        sim = self.record.model_copy(deep=True)
        sim.asked.append(asked)
        sim.reask = ""
        line = (spoken or question or "").strip()
        convo = sim.convo + ([f"AI : {line}"] if line else []) + [f"REP: {reply.strip()}"]
        ahead: list[tuple[str, str]] = []
        for _ in range(self.hear_ahead + 2):
            nxt = next_node(sim, self.tree, self.env, self.richness)
            if nxt is None or nxt == "close" or len(ahead) >= self.hear_ahead:
                break
            if self.tree.asks_for(nxt):
                ahead.append((nxt, question_for(sim, self.tree, nxt)))
            sim.asked.append(nxt)
        if ahead:
            self.comprehender.hear_ahead(convo, ahead)

    def _aim_after_wave1(self, asked: str, question: str, reply: str, spoken: Optional[str] = None):
        """The hook `read` calls when its first wave is in: apply that partial reading to a COPY of the record, walk to
        the real next questions, and start their memory readings while the second wave runs. The guess made at the
        start of the turn could not know the reply; this one does - the opening narrative and the reply after a pause
        change the branch, and that is where `decide` used to wait 2-4 s."""
        if not (self.hear_ahead and self.record.memory and callable(getattr(self.comprehender, "hear_ahead", None))):
            return None
        # the record as it stands BEFORE this turn is folded: the hook fires in the middle of `fold` (the question line is
        # already in the conversation), and re-folding THAT added it twice - a conversation one line longer than the one
        # `decide` reads, so no re-aimed reading was ever joined (measured: every opener still heard for itself)
        before = self.record.model_copy(deep=True)

        class _Fixed:                                  # hands `fold` the first-wave reading instead of reading again
            def __init__(self, reading):
                self.reading = reading

            def read(self, *a, **k):
                return self.reading

        def aim(partial) -> None:
            sim = before
            fold(sim, self.tree, _Fixed(partial), asked, question, reply, spoken=spoken)
            ahead: list[tuple[str, str]] = []
            for _ in range(self.hear_ahead + 2):
                nxt = next_node(sim, self.tree, self.env, self.richness)
                if nxt is None or nxt == "close" or len(ahead) >= self.hear_ahead:
                    break
                if self.tree.asks_for(nxt):
                    ahead.append((nxt, question_for(sim, self.tree, nxt)))
                sim.asked.append(nxt)
            if ahead:
                self.comprehender.hear_ahead(list(sim.convo), ahead)
        return aim

    def turn(self, reply: str) -> Optional[str]:
        asked, question = self._last
        spoken = self._spoken
        self._asked_now = asked
        self._start_hearing_ahead(asked, question, reply, spoken)
        matching = self._start_barrier_match(asked, reply)
        reading = fold(self.record, self.tree, self.comprehender, asked, question, reply,
                       on_wave1=self._aim_after_wave1(asked, question, reply, spoken), spoken=spoken)
        self._take_barrier_match(matching, reply)
        self.last_reading, self.turn_ms = reading, reading.ms
        self._prepare_recap()
        return self._next(reading, reply)


class ReplaySystem:
    """The gate's view of the core: the next node at every scripted turn."""

    def __init__(self, inventory: Inventory, tree: Optional[DebriefTree] = None, workers: int = 16,
                 richness: Optional[int] = None, memory: bool = True) -> None:
        from callbot.config import Settings
        from callbot.llm.factory import build_llm_from_settings
        self.inv, self.tree = inventory, tree or DebriefTree.load()
        st = Settings()
        self.comprehender = Comprehender(build_llm_from_settings(st, "classifier"), self.tree,
                                         memory=build_llm_from_settings(st, "memory"))
        self.workers, self.richness = workers, richness
        self.memory = memory        # decide WITH the conversation, exactly as the live engine does (policy.decide)
        self.preds: dict[str, list[str]] = {}
        self.told: dict[str, list[set[str]]] = {}      # per turn: the questions the rep had ALREADY answered unasked
        self.records: dict[str, VisitRecord] = {}

    def _run(self, script: Script, seq: list[str]) -> None:
        record = VisitRecord(rep_name=script.rep)
        record.memory = self.memory
        env = Env(roster_match="id_spell_last" not in seq, others_matched="other_hcps_confirm" in seq)
        walkable = self.tree.branch_node_ids()
        preds, told = [], []
        hear = (lambda node_id: hear_for(record, self.tree, self.comprehender, node_id)) if self.memory else None
        for i, t in enumerate(script.turns):
            pred = decide(record, self.tree, env, self.richness, hear) or "<end>"
            preds.append(pred)
            # not asked because of what the rep had ALREADY said: the scripts always ask, the domain team allows the skip
            told.append(set(record.volunteered) | set(record.taken) | set(record.not_applicable))
            record.say_back.clear()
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