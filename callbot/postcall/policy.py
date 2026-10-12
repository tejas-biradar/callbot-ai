"""The next best question = a walk of the debrief tree over what the record already knows.

Pure function, no model, nothing remembered between turns. Precedence: the ready-check; the rep
wants to stop; an event the rep JUST raised; a question that was asked but not answered (once
more, then the walk moves on); confirming who was visited; the broad opener; then the branches
whose `applies` holds, in the tree's own order - each node once, skipping what the rep already
volunteered, then the children its answer opens (depth), then its next sibling (breadth); then
the close. `richness` prunes by node level.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from callbot.core.conditions import all_hold
from callbot.core.record import VisitRecord
from callbot.core.tree import DebriefTree, Node
from callbot.core.tree import applies  # noqa: F401  (moved there: both flows use it)

# A reply to one of these is really a reply to the question that was pending before it.
RE_ASKS_PENDING = ("presence_repeat", "truncated_clarify", "no_identifiers")


@dataclass
class Env:
    """What the world says, as opposed to what the rep says: the roster lookup."""
    roster_match: Optional[bool] = None
    # live: callable(identity) -> {name, account, location, hcp_id} or None
    lookup: Optional[object] = None
    # live: callable(name) -> bool, for OTHER physicians the rep names; replay: what the script says happened
    lookup_name: Optional[object] = None
    others_matched: Optional[bool] = None


def pending_question(record: VisitRecord) -> str:
    """The last real question asked - what a presence check or a cut-off reply left hanging."""
    return next((i for i in reversed(record.asked) if i not in RE_ASKS_PENDING and i not in ("id_lookup", "pause")), "")




def _identity(record: VisitRecord, env: Env) -> Optional[str]:
    asked, ident = record.asked, record.identity
    if "id_who" not in asked and "id_who" not in record.taken:      # 'Yeah, ready - just saw Dr. Bishop at Metro Regional'
        return "id_who"
    if ident.confirmed:
        return None
    if not ident.has_first_and_last_name and "id_name" not in asked and "id_name" not in record.taken:
        return "id_name"
    if "id_lookup" not in asked:
        return "id_lookup"
    if ident.match_rejected:
        # THE REP'S WORD WINS: what they gave is captured 'as provided' - the domain's own path for a doctor the
        # roster does not have. Never the same confirmation twice, never the roster's account against their word.
        if not ident.gave_detail and "id_what_differs" not in asked:
            return "id_what_differs"
        return _as_provided(record, spell=ident.doctor_changed and not ident.has_first_and_last_name)
    if env.roster_match is False:
        return _as_provided(record, spell=True)
    # a confirmation that was not given is asked for once more - an unconfirmed identity is not waved through
    return "id_confirm_match" if asked.count("id_confirm_match") < 2 else None


def _as_provided(record: VisitRecord, spell: bool) -> Optional[str]:
    """The domain's 'as provided' path, decided by what is KNOWN - never by which step was asked last. The spelling is
    asked while the last name has not been spelled, the city and state while no location is known - each at most twice,
    because 'sure' agrees to spell and spells nothing - and then the identity is read back for confirmation, where a
    wrong reading is heard. Live (domain review, 2026-09-22): 'sure' to the spelling request moved the walk on with
    nothing spelled in three calls of three, and 'What city and state was the account in?' was asked of a rep who had
    just said 'Cleveland Clinic, Cleveland, Ohio'."""
    asked, said, ident = record.asked, record.said, record.identity
    # a step is asked once more only when the rep gave NOTHING to it: an answer that gives something else instead (the
    # account, to the city question - the domain's own review call) is their answer, and the confirmation says it back
    if spell and not ident.spelled and "id_spell_last" not in said and asked.count("id_spell_last") < 2:
        return "id_spell_last"
    if not ident.location and "id_city_state" not in said and asked.count("id_city_state") < 2:
        return "id_city_state"
    return "id_confirm_as_provided" if "id_confirm_as_provided" not in asked else None


def _account_barrier(record: VisitRecord, tree: DebriefTree, richness: int, early: bool = False) -> Optional[str]:
    """A barrier DOCUMENTED at the account and bound to this call (docs/ACCOUNT_BARRIERS.md): proposed after the whole
    walk, right before the close, so the rep has had the whole debrief - the sweep included - to raise it, and the domain's
    order is untouched. Only on an identity the rep CONFIRMED: a rejected match or another doctor raises nothing, because
    the barrier belongs to an account we are then not sure of."""
    ident = record.identity
    if not record.account_barriers or not ident.confirmed or ident.match_rejected or ident.doctor_changed:
        return None
    present = record.present()
    for b in record.account_barriers:
        nid = f"account_barrier_{b.get('slot')}"
        node = tree.node(nid)
        if node is None or node.level > richness or (early and b.get("slot") != 1):
            continue                                 # at most ONE up front (two read as an audit); a second one at the end
        if nid in record.taken or nid in record.not_applicable or nid in record.passed:
            continue
        if record.barrier_position == "end" and any(o != nid and o.startswith("account_barrier_") for o in record.asked + record.taken):
            # Barriers at the END: the bot RAISES one documented barrier per call; the others are bound only so that a rep
            # who brings one up is heard against the account's file ('that matches what the FRM logged'). Two raised in a row
            # before the close read as an audit. (Up front, the domain's own order stays: one there, a second at the end.)
            continue
        if nid in record.asked:
            # asked up front, no status given (the rep went into the visit): it comes back ONCE before the close
            if early or nid not in record.barrier_deferred or record.asked.count(nid) >= 2:
                continue
        if not tree.wordings(nid, present, record):
            continue
        return nid
    return None


def _barrier_followup(record: VisitRecord, tree: DebriefTree, richness: int) -> Optional[str]:
    """The follow-up a documented barrier opens once the rep has spoken to it (tree: the barrier node's `children`, by its
    outcome): 'still no buy-and-bill' -> which route instead. Asked RIGHT AFTER, while the rep is on it - the question flow
    changes with what the rep raised (client demo feedback, 2026-10-08). Taken from earlier words like any other question."""
    present = record.present()
    for b in record.account_barriers:
        nid = f"account_barrier_{b.get('slot')}"
        node = tree.node(nid)
        if node is None or not (nid in record.asked or nid in record.taken):
            continue
        outcome = record.outcomes.get(nid, "") or "unread"
        for child in node.children:
            if child.level > richness or (child.when and "*" not in child.when and outcome not in child.when):
                continue
            if child.needs and not all_hold(child.needs, record, present):
                continue
            if child.id in record.asked or child.id in record.taken or child.id in record.not_applicable:
                continue
            return child.id
    return None


def _exempt(tree: DebriefTree) -> set[str]:
    """Questions the follow-up budget never counts or cuts: identity and other-physician flows, the catch-all sweeps and
    everything under them (docs/postcall/DOMAIN_FLOW.md section 6, finding 8)."""
    got = getattr(tree, "_budget_exempt", None)
    if got is None:
        got = set(tree.identity_nodes())
        for n in tree.nodes():
            if n.ask_always or n.id.startswith("other_hcps_"):
                got |= {x.id for x in n.walk()}
        tree._budget_exempt = got
    return got


def _walk(nodes: list[Node], record: VisitRecord, present: set[str], richness: int,
          parent_outcome: Optional[str] = None, tree: Optional[DebriefTree] = None, full: bool = False,
          exempt: frozenset = frozenset()) -> Optional[str]:
    asked = record.asked
    for n in nodes:
        if n.level > richness:
            continue
        # `unread`: the parent was answered but none of its outcomes could be read from the reply
        if n.when and "*" not in n.when and (parent_outcome or "unread") not in n.when:
            continue
        if n.needs and not all_hold(n.needs, record, present):
            continue                                 # the question has no basis in what was said (yet)
        if n.when_flags and not all(f in present for f in n.when_flags):
            continue
        if n.unless_flags and any(f in present for f in n.unless_flags):
            continue
        alt = (n.besides or {}).get("id")
        # TWO authorities, because both are measured. `volunteered` is routing's filing plus its own second look, sized on
        # its real input (`postcall/tools/filing_eval`: 1.1% wrong skips on dev, 4.5% held-out) - it was the proven path before the
        # memory existed, and replacing it with the memory alone cost re-asks it used to catch. `taken` /
        # `not_applicable` come from the MEMORY of the conversation (`decide`), which sees the whole call rather than one
        # reply. A question is passed over when EITHER says so; each carries its own second look against a wrong skip.
        told = n.id in record.taken or n.id in record.volunteered
        done = (((asked.count(n.id) >= 2) if n.again else (n.id in asked)) or n.id in record.passed
                or alt in asked or (told and not n.ask_always) or n.id in record.not_applicable)
        if not done:
            if (alt and all(a in asked for a in n.besides.get("after", []))
                    and all_hold(n.besides.get("needs"), record, present)
                    and (tree is None or tree.wordings(alt, present, record))):
                if full and n.id not in exempt:
                    record.cut.append(n.id) if n.id not in record.cut else None
                    continue
                return alt                           # same question, naming what the rep REALLY covered
            if tree is not None and not tree.wordings(n.id, present, record):
                continue                             # no wording of it can be said honestly right now
            if full and n.id not in exempt:          # the follow-up budget is spent: logged as left out, not asked
                if n.id not in record.cut:
                    record.cut.append(n.id)
                continue
            return n.id
        if n.children:                               # DEPTH: what this node's answer opens
            nxt = _walk(n.children, record, present, richness, record.outcomes.get(n.id, ""), tree, full, exempt)
            if nxt:
                return nxt
    return None


def _as_sentences(words: str) -> str:
    """Quoted passages joined with ' ... ' (or an ellipsis), as plain sentences. A single passage is the rep's own words and
    is left exactly as they are."""
    import re
    if not re.search(r"\.\.\.|…", words or ""):
        return words
    parts = [p.strip().rstrip(".") for p in re.split(r"\s*(?:\.\.\.|…)\s*", words or "") if p.strip()]
    return ". ".join(parts) + ("." if parts else "")


def decide(record: VisitRecord, tree: DebriefTree, env: Optional[Env] = None, richness: Optional[int] = None,
           hear=None) -> Optional[str]:
    """The next question, decided WITH the conversation. The tree CONFINES: it proposes its open questions in the domain's
    order (`next_node`). What the rep has already said DECIDES: `hear(question id) -> {words, gives, restated, ruled_out}`
    is asked about each proposal against the conversation as it stands, and the proposal is
      - dropped as NOT APPLICABLE when the rep ruled out what it presumes (kept on record with the rep's words),
      - TAKEN as answered when the rep already gave all it asks for (the words are filed under it),
      - otherwise ASKED - and what was heard about it so far stays in `record.heard` for the line to build on.
    Whatever is dropped or taken is queued in `record.say_back`: the next line says it, so a wrong reading is HEARD by the
    rep and can be corrected - nothing is ever skipped silently. Without `hear` this is `next_node`."""
    for _ in range(12):
        node_id = next_node(record, tree, env, richness)
        if node_id is None or hear is None or not tree.asks_for(node_id):
            return node_id
        now = len(record.convo)
        if (record.heard.get(node_id) or {}).get("at") == now:
            return node_id                                   # heard against the conversation as it stands: ask it
        h = hear(node_id) or {}
        record.heard[node_id] = {"words": h.get("words", ""), "gives": h.get("gives", "NOTHING"),
                                 "restated": h.get("restated", ""), "missing": list(h.get("missing") or []), "at": now}
        # An item left OPEN last time, not yet fully covered in this call: say it back, so the rep confirms or updates it.
        # Only open items - a settled answer is never read back, and the file never answers a question.
        on_file = getattr(record, "on_file", None)
        if on_file is not None and h.get("gives") != "ALL" and node_id not in record.file_voiced:
            item = next((i for i in on_file.open_items if i.node == node_id and i.restated), None)
            if item is not None:
                record.heard[node_id]["from_file"] = item.restated
        node = tree.node(node_id)
        already_asked = node_id in record.asked
        # a final 'anything else?' is never answered by EARLIER words - once it has been asked, the rep's reply can answer it
        catch_all = bool(node and node.ask_always) and not already_asked
        if catch_all and node_id == tree.opening_question() and h.get("words") and h.get("gives") in ("PART", "ALL"):
            # The open question is still ASKED, but what the rep already told about the visit is the visit: it goes in the
            # note. 'yes that is the same - he's very interested, his concern is cost, buy-and-bill ...' said with the
            # roster confirmation shaped the next line and was then lost from the log (demo run, 2026-10-06).
            words = _as_sentences(h["words"])
            if words not in record.said.get(node_id, []):
                record.said.setdefault(node_id, []).append(words)
        identity = node_id.startswith("id_")                # the roster confirmation says the identity back; no say-back here
        if h.get("ruled_out") and not catch_all:
            record.not_applicable[node_id] = dict(h["ruled_out"])
            if not identity:
                record.say_back.append({"restated": h["ruled_out"].get("restated", ""), "words": h["ruled_out"].get("words", ""),
                                        "topic": node.topic if node else ""})
            if node_id in record.unanswered:
                record.unanswered.remove(node_id)
            if node_id == record.reask:
                record.reask, record.reask_free = "", False
            continue
        # A question is TAKEN only when the rep gave ALL of it (a reading confirmed by a second look). 'Partly' never closes a
        # question: on the small model 'partly' is often words that merely sit NEAR the question, and treating that as an
        # answer on a re-ask let a rep who dodged with a tangent walk past the question with no gap on record (hand suite).
        said_enough = h.get("gives") == "ALL"
        if said_enough and not catch_all:
            record.taken.append(node_id)
            # the reading joins passages from different replies with ' ... ' - a marker for proof, never for speech: the
            # recap read it aloud ('... until that step is clearer. ... They were not ready ...')
            record.said.setdefault(node_id, []).append(_as_sentences(h["words"]))
            if node_id in record.unanswered:
                record.unanswered.remove(node_id)
            if node_id == record.reask:
                record.reask, record.reask_free = "", False
            if not identity and not already_asked:           # a reply just given to the question needs no 'you mentioned'
                record.say_back.append({"restated": h.get("restated", ""), "words": h.get("words", ""),
                                        "topic": node.topic if node else "", "node": node_id})
            continue
    return next_node(record, tree, env, richness)


def next_node(record: VisitRecord, tree: DebriefTree, env: Optional[Env] = None,
              richness: Optional[int] = None) -> Optional[str]:
    env = env or Env()
    richness = tree.richness if richness is None else richness
    asked = record.asked
    if not asked:
        return "greet_ready"
    if record.closed or (record.ready is False and "pause" in asked):
        return None                                  # not ready: the pause line ends the call, as in the scripts

    for ev in tree.events.values():                  # file order is the priority
        if ev.id in record.events_open and (ev.repeatable or ev.node not in asked):
            return ev.node
    if record.ready is False:
        return "pause"
    if record.wants_to_stop:
        return "close" if "close" not in asked else None
    if record.reask:
        return record.reask                          # asked, not answered: once more

    step = _identity(record, env)
    if step:
        return step
    if not record.past_opener():
        if record.barrier_position == "start":
            # the domain's request (2026-09-29): what is on file comes up as soon as the rep confirms the account
            up = _account_barrier(record, tree, richness, early=True)
            if up:
                return up
        return "opener_broad"

    present = record.present()
    # After the domain's open question ('Anything else from the discussion?', barrier-first flow) the patient picture may
    # be empty: 'No, that's it' says nothing about patients, and every branch and the Flow NBQ stage depend on it. It is
    # asked ONCE, explicitly, never assumed (live, 'No, that's it' was taken as 'no candidate' and the bot built on it).
    before = asked[: asked.index("opener_broad")] if "opener_broad" in asked else asked   # the open question may be taken
    raised = any(n.startswith("account_barrier_") for n in before)
    # An opener the rep answered with something else entirely ('it was about educating the nurse care coordinators') also
    # leaves the patient picture empty: with nothing placed and no flag set, no branch applies and the walk would close
    # the note having asked about neither patients nor barriers. The patients question is asked once, explicitly.
    opened = "opener_broad" in asked or "opener_broad" in record.taken
    if (raised or opened) and not present and "patients_check" not in asked and tree.node("patients_check") is not None:
        return "patients_check"
    follow = _barrier_followup(record, tree, richness)
    if follow:
        return follow
    # The follow-up budget (domain request: the next 3-5 questions): within it the domain's level-1 questions come
    # first, then level 2 in tree order; once it is spent only exempt questions are asked (`_exempt`).
    budget = int(getattr(record, "max_followups", 0) or 0)
    exempt = frozenset(_exempt(tree)) if budget > 0 else frozenset()
    branch_ids = tree.branch_node_ids() if budget > 0 else set()
    full = budget > 0 and len({a for a in asked if a in branch_ids and a not in exempt}) >= budget
    for level in ([min(richness, 1), richness] if budget > 0 else [richness]):
        for branch in tree.branches:
            if applies(branch.applies, present):
                nxt = _walk(branch.nodes, record, present, level, None, tree, full, exempt)
                if nxt:
                    return nxt
    barrier = _account_barrier(record, tree, richness)
    if barrier:
        return barrier
    if "close" not in asked or (record.reopen and asked.count("close") < 3):
        return "close"                               # offered again after the rep corrected the recap
    return None
