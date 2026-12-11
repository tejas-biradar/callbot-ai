"""Dialogue manager — fast-path turn processing and slot-selection policy (§8.4).

No LLM calls.  All decisions are keyword/regex matching + priority lookups.
"""

from __future__ import annotations

import re
import time
from typing import Optional

from callbot.interfaces import (
    ComplianceEngine,
    Matcher,
    SelectionPolicy,
    TelemetrySink,
)
from callbot.models import (
    AgendaItem,
    BotAction,
    CallSession,
    MatchResult,
    Phase,
    Sentiment,
    SlotSchema,
    TurnAnalysis,
    TurnTelemetry,
    fact_id,
)
from callbot.legacy.query_graph import QueryGraph
from callbot.registry import register

def _is_correction(analysis) -> bool:
    """Is the rep revising an EARLIER answer (rather than answering the pending question)?

    `intent=correction` is trusted; `revises_earlier` alone counts only when the reply does not
    also answer the pending question. Measured with `legacy/tools/correction_eval` (19 cases x 5, scored
    on what ends up in the record): this rule 0/95 wrong. Also refusing `intent=correction`
    whenever the reply carries a pending answer left 6/95 wrong - real corrections ("sorry,
    scratch that, he's still holding off") often carry a stray answer too, and were IGNORED,
    leaving the answer the rep took back in the record. An applied revision is said back
    (`_h_capture`), so a rare false one is heard and can be corrected."""
    if analysis is None:
        return False
    if (getattr(analysis, "intent", "") or "") == "correction":
        return True
    return bool(getattr(analysis, "revises_earlier", False)) and not (
        getattr(analysis, "gate_answer", "") or "")


def _drop_no_op_revision(session, analysis) -> None:
    """A "revision" to the answer already recorded changes nothing - it is a normal turn.

    Live (stress round 2): asked why treatment stopped, "he moved to a different centre, so they
    stopped here" came back as revising "stopped" to "stopped"; the manager undid the answer,
    re-applied the identical one and asked for the reason again. And pushing back on the BOT's
    guess ("was it the prior auth?" - "it's the 340B pricing") came back as intent=correction
    revising access "no" to "no". Both are answers to the question on the table."""
    if analysis is None or not getattr(analysis, "revises_earlier", False):
        return
    history = getattr(session, "qg_history", None) or []
    revised = (getattr(analysis, "revised_answer", "") or "").strip().lower()
    if history and revised and revised == str(history[-1].get("answer", "")).lower():
        analysis.revises_earlier = False
        analysis.revised_answer = ""
        if analysis.intent == "correction":
            analysis.intent = "provide_info"


def _mentions_person(name: str, utterance: str) -> bool:
    """Does the reply name this person? Surname or first name, fuzzy enough for "Dr. Matthew"
    or "Fulton's" (rapidfuzz partial ratio)."""
    from rapidfuzz import fuzz
    low = (utterance or "").lower()
    parts = [p.strip(".,'") for p in (name or "").replace("Dr.", " ").split()]
    parts = [p for p in parts if len(p) >= 3 and p.lower() not in ("dr", "doctor", "prof")]
    return any(fuzz.partial_ratio(p.lower(), low) >= 85 for p in parts)


def _answers_open_question(analysis) -> bool:
    """Does this turn ANSWER a pending open (capture/topic) question? Visit content does; so
    does an affirmation with content - "yes, he is aware of it" answered "INLEXZO awareness"
    and was re-asked as `affirm` (domain team feedback, 2026-09-17)."""
    if analysis is None:
        return False
    intent = getattr(analysis, "intent", "") or "provide_info"
    return bool(getattr(analysis, "in_domain", True)) and intent in ("provide_info", "affirm")


def revision_hint(qg, previous: dict | None, pending: str = "") -> str:
    """Name the most recently ANSWERED gate and its answer set, so that when the rep corrects it
    the classifier can return the new answer (`revised_answer`) on the same call.

    Also names the CURRENT question's subject: a reply about that subject answers it and is not
    a revision of the earlier one. Measured (`legacy/tools/correction_eval`): "no, still waiting" to
    "has the insertion happened?" was read as revising "it's booked" - both are true at once."""
    if qg is None or not previous or not qg.is_gate(previous.get("node", "")):
        return ""
    node = previous["node"]
    answers = [a for a, _to, _st in qg.outcomes(node)]
    meanings = qg.answer_meanings(node)
    opts = " | ".join(f"{a} ({meanings[a]})" if a in meanings else a for a in answers)
    current = (f" The reply is an ANSWER to the current question (about {qg.topic(pending)}) "
               f"unless it is plainly about {qg.topic(node)} and takes that earlier answer "
               "back; a reply about the current question's subject never revises the earlier "
               "one, even if it starts with 'no' or 'actually'."
               if pending and qg.topic(pending) else "")
    return ("\n\n[The rep's most recent recorded answer was to the question about "
            f"{qg.topic(node)}: \"{previous.get('answer')}\". If this reply REVISES that "
            f"answer, set revises_earlier=true and revised_answer to one of: {opts}.{current}]")


def gate_hint(qg, node: str) -> str:
    """The comprehension aid appended to the classifier context when the bot's last line was a
    GATE: the closed answer set, each labelled with what it MEANS.

    The meanings matter. On a barrier gate the labels are inverted relative to natural
    affirmation - "squared away" answers "any barriers?" with NO - and the bare labels alone
    produced exactly that misread. Factored out so `legacy/tools/gate_eval` measures the real
    production string rather than an approximation of it."""
    if qg is None or not node or not qg.is_gate(node):
        return ""
    answers = [a for a, _to, _st in qg.outcomes(node)]
    if not answers:
        return ""
    meanings = qg.answer_meanings(node)
    opts = " | ".join(f"{a} ({meanings[a]})" if a in meanings else a for a in answers)
    return ("\n\n[The assistant's last line was a CLOSED question about "
            f"{qg.topic(node)}. Set gate_answer to exactly one of: {opts} - judge by MEANING, "
            "not by whether the reply sounds positive. Use \"\" when the reply does not "
            "answer it - in particular a CLOSING line (\"that's the lot\", \"nothing else "
            "from me\", \"we're done\") is intent=decline_more with gate_answer=\"\", NOT "
            "an answer to the question. Likewise, if the rep is REVISING something they said "
            "EARLIER (\"wait no, he hasn't decided yet\", \"scratch that\"), that is "
            "intent=correction with gate_answer=\"\" - it is about their earlier answer, not "
            "this question.]")


def ahead_hint(qg, offered: list[str], known: dict | None = None) -> str:
    """List the questions coming up LATER, so the classifier can record answers the rep gives
    before being asked (`ahead_answers`) - on the call already on the path, no extra latency.
    Answers the rep already gave ahead are shown, so a later contradiction reads as one."""
    if qg is None or not offered:
        return ""
    known = known or {}
    lines = []
    for nid in offered:
        if qg.is_gate(nid):
            meanings = qg.answer_meanings(nid)
            opts = " | ".join(f"{a} ({meanings[a]})" if a in meanings else a
                              for a, _to, _st in qg.outcomes(nid) if qg.volunteerable(nid, a))
            if not opts:
                continue
            ans = f"answers: {opts}"
        else:
            ans = ('open question - "answered" only when the reply says WHAT it is (the '
                   'barrier, the reason, the action); a yes/no in other words is not it')
            if qg.answered_gloss(nid):
                # the tree names what ALSO counts, in its own words - an addition, never a
                # replacement: a softer gloss on one line made the model mark the
                # neighbouring questions answered too (A/B: h2_one_guy 5/5 -> 0/5 exact)
                ans += f" (for this one question only: {qg.answered_gloss(nid)})"
        said = f" [rep already said: {known[nid]}]" if nid in known else ""
        lines.append(f"  - {nid}: {qg.topic(nid)} - {ans}{said}")
    if not lines:
        return ""
    return ("\n\n[Questions coming up LATER in this debrief - the rep may already be answering "
            "some of them:\n" + "\n".join(lines) + "\nFor each one this reply ALREADY "
            "answers, add \"id=answer | quote\" to ahead_answers - the answer is REQUIRED "
            "(\"g_x=yes | he's going ahead\", \"c_y=answered | the room was double-booked\"), "
            "and the quote is ONLY the words that answer that one question. The test: if the "
            "assistant asked that "
            "question next, would the rep say \"I just told you\"? Only then. A natural "
            "follow-up is NOT answered: a barrier being named does not say whether it is "
            "resolved or what happens next; having a patient in mind does not say he has "
            "decided. Each thing the rep says answers ONE question: words that answer the "
            "question just asked are not also the answer to a later one. Never deduce one "
            "answer from another. [] if none.]")


_SAYBACK_OPENERS = ("Got it —", "Okay —", "Noted —", "Right —")


def sayback_line(qg, volunteered: list[dict], turn_index: int) -> str:
    """One ready spoken line for the answers recorded without asking - only when the tree
    gives spoken words for EVERY one of them (else "" and the model words it)."""
    parts = [qg.say(v["node"], v["answer"]) for v in volunteered] if qg is not None else []
    if not parts or not all(parts):
        return ""
    body = parts[0] if len(parts) == 1 else (", and ".join(parts) if len(parts) == 2
                                              else "; ".join(parts))
    return f"{_SAYBACK_OPENERS[turn_index % len(_SAYBACK_OPENERS)]} {body}."


def said_back(qg, node: str, answer: str) -> str:
    """An answer recorded without asking, in words the phraser can say back."""
    if qg is None:
        return ""
    if qg.is_gate(node):
        meaning = qg.answer_meanings(node).get(answer, "")
        return meaning or f"{qg.topic(node)}: {answer}"
    return f"what they said about {qg.topic(node)}"


# Word tokens for checking the model's quoted evidence against the reply. Not routing: the model
# already decided; this only verifies its evidence is real and not counted twice.
_EVIDENCE_WORD = re.compile(r"[a-z0-9]{2,}")


def _words(text: str) -> set[str]:
    return set(_EVIDENCE_WORD.findall((text or "").lower()))


def _in_reply(quote: str, utterance: str) -> bool:
    q = _words(quote)
    return bool(q) and len(q & _words(utterance)) >= 0.8 * len(q)


def _same_evidence(a: str, b: str) -> bool:
    wa, wb = _words(a), _words(b)
    return bool(wa and wb) and len(wa & wb) >= 0.5 * min(len(wa), len(wb))


# Words that carry no answer of their own, for `_own_words`: connectives, bare polarity,
# pronouns and auxiliaries. "Yes, he's got someone in mind" minus "someone in mind" must leave
# nothing - "he" and "got" are not evidence of a second answer.
_FILLER = {"and", "but", "so", "also", "then", "the", "an", "it", "its", "is", "was", "to",
           "of", "on", "in", "for", "with", "too", "plus", "um", "uh", "oh", "well", "just",
           "yes", "yeah", "yep", "yup", "no", "nope", "nah", "not", "ok", "okay", "sure",
           "he", "she", "they", "we", "you", "his", "her", "their", "him", "them", "that",
           "this", "there", "here", "got", "get", "has", "have", "had", "are", "were", "be",
           "been", "do", "does", "did", "really", "actually", "now", "still", "already"}


_CONJUNCTION_WORDS = {"and", "but", "plus", "also", "then", "though", "although", "while"}
_CONJUNCTION = re.compile(r"\b(and|but|plus|also|then|though|although|while)[\s,]*$")


def _new_clause(utterance: str, quote: str) -> bool:
    """Does `quote` start a statement of its own in `utterance`?

    "There's a patient, AND he's going ahead" states two things; "a patient he's thinking
    about" states one, and its second half is not a second answer (live, round 10: recorded
    as "holding off on prescribing"). Only an explicit conjunction ("and", "but", "though",
    ...) or the start of the reply counts. A quote that cannot be located is treated as not
    starting one."""
    qwords = _EVIDENCE_WORD.findall((quote or "").lower())
    words = qwords[:4]
    if not words:
        return False
    low = (utterance or "").lower()
    toks = list(_EVIDENCE_WORD.finditer(low))       # same tokens as the quote ("he's" -> he, s)
    for i, t in enumerate(toks):
        if t.group() != words[0]:
            continue
        # the whole lead of the quote, in order, with at most one token skipped between
        # words - two words matched "the patient HAS RESUMED" for a quote that began "the
        # patient WAS PUT on hold", and the conjunction before the wrong spot let an
        # invented answer through (domain team feedback, 2026-09-17)
        j, ok = i, True
        for w in words[1:]:
            nxt = next((k for k in range(j + 1, min(j + 3, len(toks))) if toks[k].group() == w), None)
            if nxt is None:
                ok = False
                break
            j = nxt
        if not ok:
            continue
        before = low[:t.start()]
        if words[0] in _CONJUNCTION_WORDS and before.strip():
            # the model quoted the conjunction WITH the clause: "... Plus no, that side's
            # clear" (stress on 3384df2, the sim's reps'-language joiners)
            return True
        if not before.strip():
            # The quoted words come FIRST, so the rest of the reply must be the second
            # statement - and start with the conjunction: "Access is sorted, AND there's a
            # patient" yes; "He's got one patient he wants to start on it" no (live, round 13:
            # "he's got one patient" was banked as "no patient barrier").
            end = t.end()
            j = i
            for w in qwords[1:]:
                nxt = next((k for k in range(j + 1, min(j + 4, len(toks))) if toks[k].group() == w), None)
                if nxt is None:
                    break
                j = nxt
                end = toks[j].end()
            return bool(re.match(r"\W*(and|but|plus|also|then|though|although|while)(?![a-z])",
                                 low[end:]))
        # Only an explicit conjunction counts. A comma alone was tried and reverted: "He's
        # decided, he's going ahead" restates ONE answer in two clauses, and the second was
        # recorded as "the script's in" / "no patient barrier" (live, round 11, 2/2 runs). The
        # price is a reply like "Still on it, nothing to flag", where the second fact is now
        # asked for. Filler between the conjunction and the quoted words does not hide it:
        # "... And yeah he wants to move forward" (post-merge stress: take rate 78% -> 49%),
        # nor does a comma after it (". Also, patient side is fine").
        while True:
            m2 = re.search(r"([a-z0-9]+)\W*$", before)
            if m2 and m2.group(1) in _FILLER and m2.group(1) not in _CONJUNCTION_WORDS:
                before = before[:m2.start(1)]
                continue
            break
        return bool(_CONJUNCTION.search(before))
    return False


def _own_words(evidence: str, quote: str) -> bool:
    """Does `evidence` (a claim's quoted words) say something BEYOND `quote`? The model often
    quotes the WHOLE reply for the pending gate - "There's a patient, and he's going ahead" -
    and then the ahead answer "he's going ahead" looked like the same evidence and was
    dropped (the bot asked "has he decided?" again; live, round 8). "There's a patient" is the
    gate's own evidence, so both stand. "Yes, it's in" against "it's in" leaves only "yes":
    nothing of its own, so the ahead answer is still refused."""
    return bool(_words(evidence) - _words(quote) - _FILLER)


def _elaborates(qg, gate: str, answer: str, node: str) -> bool:
    """May the same words answer this gate AND the open question its answer leads to?

    Only after a YES. Naming a thing both affirms it and describes it: "their procedure room
    was double-booked" says there IS a workflow barrier and what it is. After a NO the open
    question asks why not - and saying it hasn't happened is not why. Live, "he hasn't actually
    written the script yet" was recorded as answering "what's holding up the prescription?"
    (3/3 runs; prompt wording did not move it). The reason needs words of its own: "No - the
    payer wants the pathology report"."""
    if not qg.is_gate(gate) or qg.is_gate(node) or (answer or "").lower() != "yes":
        return False
    step = qg.advance(gate, answer)
    return bool(step) and step[0] == node


def signal_hint(qg, node: str) -> str:
    """The state changes the rep may volunteer at this point, from the tree's `transitions`
    on the pending node - so the classifier can return `signal` and the walk can JUMP."""
    if qg is None or not node:
        return ""
    trans = qg.transitions(node)
    if not trans:
        return ""
    meanings = qg.signals()
    opts = " | ".join(
        f"{sig} ({meanings.get(sig, '')}" + (f"; {qg.signal_gloss(sig)}" if qg.signal_gloss(sig) else "") + ")"
        for sig, _to in trans)
    return ("\n\n[FIRST, before anything else: does the rep say the situation is one of these? "
            + opts + ". If so set signal to it and leave ahead_answers EMPTY - the rest of the "
            "questions no longer apply. Only what the rep actually says; \"\" otherwise.]")


def usable_ahead(qg, offered: list[str], pending: str, analysis,
                 utterance: str = "") -> dict[str, str]:
    """The ahead answers worth keeping. Each must be:
      - to an OFFERED question, with a legal answer;
      - backed by words actually in the reply ("id=answer | quote");
      - not resting on words that already answer another question - "Yes, it's in" answers
        "is the script in?" and nothing else (the one exception: a YES to a gate and the open
        question it leads straight to - see `_elaborates`);
      - on a branch no accepted answer has ruled out - including this reply's own answer to the
        pending question ("No, she's keen" cannot also say a patient barrier was resolved).

    Measured before this check (held-out cases): 12/36 runs invented an answer, nearly all by
    reusing one phrase for two questions. A skipped question is recoverable; an invented answer
    in a call record is not - so missing evidence means no answer."""
    items = getattr(analysis, "ahead_answers", None) or []
    if qg is None or not offered or not items:
        return {}
    allowed = set(offered)
    claims: list[tuple[str, str, str]] = []      # accepted (node, answer, evidence)
    excluded: set[str] = set()
    if pending:
        start = pending
        intent = getattr(analysis, "intent", "") or "provide_info"
        if qg.is_gate(pending):
            gate = getattr(analysis, "gate_answer", "") or ""
            step = qg.advance(pending, gate)
            if step and intent in ("provide_info", "affirm") and not _is_correction(analysis):
                start = step[0]
                # no quote given -> treat the whole reply as the gate's evidence (precision)
                claims.append((pending, gate.strip().lower(),
                               getattr(analysis, "gate_quote", "") or utterance))
                excluded |= qg.excluded_by(pending, gate.strip().lower())
            else:
                # The PENDING question got no answer, yet the model answered something that
                # exists only behind one of ITS answers: "he mentioned one patient who'd fit"
                # banked "has he decided = no" and the bot asked what's stopping him (stress
                # round 3). Deeper unanswered gates are not held against an answer - "access is
                # sorted" while patient barriers are pending is only applied if the walk gets
                # there.
                excluded |= qg.depends_on(pending)
        elif _answers_open_question(analysis):
            start = qg.step(pending) or pending
            # An open question's answer is evidence too, and it claims the WHOLE reply. Without
            # a claim, "mostly scared it'll be uncomfortable" answered "how is it being
            # addressed?" AND was reused as "barrier resolved: no", ending the branch unasked
            # (live, patient_anxious). Asked to quote the words answering an OPEN question, the
            # model quoted the wrong part on 6/6 runs - so nothing else is taken from this reply:
            # a later answer in it costs one extra question, never an invented answer.
            claims.append((pending, "answered", utterance))
        if start != pending:
            allowed &= {start} | set(qg.ahead_with_topics(start, _AHEAD_DEPTH))
    stated: dict[str, tuple[str, str]] = {}
    for item in items:
        head, _, quote = str(item).partition("|")
        nid, _, ans = head.partition("=")
        nid, ans, quote = nid.strip(), ans.strip().lower(), quote.strip()
        if nid not in allowed or not _in_reply(quote, utterance):
            continue
        if not pending and len(_words(quote)) >= 0.8 * len(_words(utterance)):
            # The opener says who the rep saw. A "quote" that is the whole opener is that, not
            # an answer: "Done with Dr. Fulton." came back as "patient identified: yes" and, at
            # a monitoring stage, "treatment ongoing" - skipping the question (live, round 3).
            continue
        if qg.is_gate(nid):
            if qg.advance(nid, ans) is None:
                continue
        else:
            ans = "answered"
        if not qg.volunteerable(nid, ans):        # this answer must be ASKED (tree config)
            continue
        stated[nid] = (ans, quote)
    out: dict[str, str] = {}
    for nid in offered:                           # nearest first: an answer's branch rules
        if nid not in stated or nid in excluded:  # out what lies behind its other outcomes
            continue
        ans, quote = stated[nid]
        # Sharing evidence with an answer already given:
        #   - a discovery TOPIC may ("no new patient opportunities" also answers "any upcoming
        #     patients?"; a topic has no branch to corrupt) - feedback 6;
        #   - the NEXT open question may take part of an open question's reply when the reply
        #     says more than one thing ("the practice manager is handling it ... waiting on the
        #     payer" also answers "next action?") - feedback 8;
        #   - two GATES only across an explicit conjunction, with the gate's own evidence words;
        #   - never a gate from an open question's reply (round 3: "mostly scared it'll be
        #     uncomfortable" was reused as "barrier resolved: no").
        def shareable(cn, ca, ev):
            if qg.kind(nid) == "topic":
                return True
            if (cn == pending and not qg.is_gate(pending) and not qg.is_gate(nid)
                    and qg.step(pending) == nid):     # the immediate next open question only
                return _own_words(utterance, quote)
            return (cn == pending and qg.is_gate(pending) and qg.is_gate(nid)
                    and _own_words(ev, quote) and _new_clause(utterance, quote))
        if any(_same_evidence(quote, ev) and not _elaborates(qg, cn, ca, nid)
               and not shareable(cn, ca, ev)
               for cn, ca, ev in claims):
            continue
        # A second GATE answer in the reply that answered the pending gate must be a statement
        # of its own, however the model split its quotes: "Yes, he's got someone in mind" is
        # one answer, and "someone in mind" is not evidence that he has decided.
        if (qg.is_gate(nid) and pending and qg.is_gate(pending)
                and any(cn == pending for cn, _ca, _ev in claims)
                and not _new_clause(utterance, quote)):
            continue
        out[nid] = ans
        claims.append((nid, ans, quote))
        if qg.is_gate(nid):
            excluded |= qg.excluded_by(nid, ans)
    return out


# How many answers ahead the classifier is shown (every branch). Depth 3 lists at most 9
# questions on the INLEXZO tree (mean 3), which covers "access is sorted" said while the bot is
# still on patient barriers.
_AHEAD_DEPTH = 3

# How many times one query-graph node may be asked before we move past it unanswered.
_MAX_NODE_ASKS = 2
# How far we may skip forward in a single turn looking for a node we have not exhausted.
_MAX_WALK_FORWARD = 6

# ---------------------------------------------------------------------------
# Lightweight slot taggers — keyword/regex heuristics, no LLM
# ---------------------------------------------------------------------------

# products_discussed: mentioning "product", "drug", "medication" or named items
_PRODUCTS_RE = re.compile(
    r"\b(product|drug|medication|medicine|rx|prescri\w+|discuss(ed|ing)|talked about|spoke about)\b",
    re.IGNORECASE,
)

# samples: mentions of samples / left / gave / dropped
_SAMPLES_RE = re.compile(
    r"\bsample[s]?\b", re.IGNORECASE
)

# key_points: any substantive utterance of ≥ 10 chars is a key-point candidate
_KEY_POINTS_MIN_LEN = 10

# objections: concern, worried, objection, pushback, hesitant, not sure
_OBJECTIONS_RE = re.compile(
    r"\b(concern|worried|objection|pushback|hesitant|not (sure|convinced)|doubt|skepti[ck])\b",
    re.IGNORECASE,
)

# access/formulary barriers — substantive content to capture (treated as objections)
_ACCESS_RE = re.compile(
    r"\b(formular(y|ies)|p\s*&\s*t|p\.?t\.? (review|committee)|prior[\s\-]?auth\w*|"
    r"340b|coverage|reimburs\w*|committee|step[\s\-]?(therapy|edit)|payer|"
    r"access barrier|pathway)\b",
    re.IGNORECASE,
)

# Off-domain chit-chat — high-precision fail-safe backstop to the LLM classifier
# (mirrors the AE backstop). Only forces a DECLINE when the turn clearly references
# non-pharma logistics AND carries no logging signal, so it never declines real content.
_OFFDOMAIN_RE = re.compile(
    r"\b(traffic|gridlock|commute|highway|freeway|parking (lot|garage|spot)|"
    r"weather|rain(ing|ed)?|snow(ing|ed)?|sunny|"
    r"lunch|dinner|breakfast|reservation|restaurant|"
    r"flat tire|gas station)\b|\bcar (nearly |almost )?(broke|wouldn'?t|won'?t)\b",
    re.IGNORECASE,
)

# commitments_next_steps: follow-up, send, share, next time, will
_COMMITMENTS_RE = re.compile(
    r"\b(follow[\s\-]?up|send|share|next (time|visit|call)|next step|will (bring|send|share|follow)|I'?ll|we'?ll)\b",
    re.IGNORECASE,
)

# sentiment keywords
_POSITIVE_WORDS = re.compile(
    r"\b(great|good|happy|pleased|interested|enthusiastic|positive|excellent|love|like)\b",
    re.IGNORECASE,
)
_NEGATIVE_WORDS = re.compile(
    r"\b(bad|unhappy|frustrated|negative|disinterested|concern|worried|not interested|reject)\b",
    re.IGNORECASE,
)


def _infer_sentiment(text: str) -> Optional[Sentiment]:
    pos = bool(_POSITIVE_WORDS.search(text))
    neg = bool(_NEGATIVE_WORDS.search(text))
    if pos and neg:
        return Sentiment.mixed
    if pos:
        return Sentiment.positive
    if neg:
        return Sentiment.negative
    return None


def _tag_slots(
    utterance: str,
    session: CallSession,
    compliance: ComplianceEngine,
) -> dict[str, object]:
    """Return a dict of slot -> value for slots detectable from the utterance."""
    tags: dict[str, object] = {}

    # products_discussed
    if _PRODUCTS_RE.search(utterance):
        tags["products_discussed"] = True

    # samples
    if _SAMPLES_RE.search(utterance):
        tags["samples"] = True

    # key_points — any substantive utterance
    if len(utterance.strip()) >= _KEY_POINTS_MIN_LEN:
        tags["key_points"] = utterance.strip()

    # objections (incl. access/formulary barriers — substantive content to capture)
    if _OBJECTIONS_RE.search(utterance) or _ACCESS_RE.search(utterance):
        tags["objections"] = True

    # commitments_next_steps
    if _COMMITMENTS_RE.search(utterance):
        tags["commitments_next_steps"] = True

    # adverse_event_flag
    if compliance.detect_adverse_event(utterance):
        tags["adverse_event_flag"] = True

    # sentiment
    sentiment = _infer_sentiment(utterance)
    if sentiment is not None:
        tags["sentiment"] = sentiment

    return tags


# ---------------------------------------------------------------------------
# Selection policy
# ---------------------------------------------------------------------------


@register("priority_uncovered", SelectionPolicy)
class PriorityUncoveredSlotPolicy(SelectionPolicy):
    """Pick the highest-priority AgendaItem whose slot is open and not yet covered.

    Decision table (evaluated top-down, first match wins):
    1. If all required slots are filled → WRAP_UP.
    2. Pick the highest-priority item that is:
       - NOT in session.covered_agenda_ids, AND
       - whose target_slot is still open in session.slot_state.
       → BotAction(kind="ASK", agenda_item=item)
    3. If no such item exists but open slots remain → pick highest-priority
       uncovered item regardless of slot status (to avoid silently stalling).
    4. If no uncovered items at all → WRAP_UP.
    """

    def select(self, session: CallSession) -> BotAction:
        if session.slot_state.all_required_filled():
            return BotAction(kind="WRAP_UP")

        agenda_sorted = sorted(session.agenda, key=lambda a: -a.priority)

        # Pass 1: uncovered AND slot open
        for item in agenda_sorted:
            if item.id in session.covered_agenda_ids:
                continue
            if item.target_slot not in session.slot_state.open_slots():
                continue
            return BotAction(kind="ASK", agenda_item=item)

        # Pass 2: uncovered (slot may already be filled — still ask if nothing better)
        for item in agenda_sorted:
            if item.id in session.covered_agenda_ids:
                continue
            return BotAction(kind="ASK", agenda_item=item)

        # All items covered
        return BotAction(kind="WRAP_UP")


# ---------------------------------------------------------------------------
# Dialogue manager
# ---------------------------------------------------------------------------


# NOTE: turn ROUTING is driven by the LLM comprehension layer's `intent` (see
# `turn_classifier.py` / `TurnAnalysis.intent`) + the explicit conversation `phase`, NOT by
# regex. The capture-side slot regexes above (`_tag_slots`) still feed the agenda/extraction,
# and `_OFFDOMAIN_RE` / the compliance AE detector remain as fail-open SAFETY backstops — but
# there are deliberately no per-utterance regexes deciding the next action.


class DialogueManager:
    """Coordinates matching → slot tagging → policy selection → telemetry.

    Keeps the fast path free of any LLM calls.
    """

    def __init__(
        self,
        matcher: Matcher,
        policy: SelectionPolicy,
        compliance: ComplianceEngine,
        telemetry: TelemetrySink,
        settings,
        surfacer=None,  # ContextSurfacer | None (entity-triggered barriers/insights)
        classifier=None,  # TurnClassifier | None (LLM comprehension; regex is backstop)
    ) -> None:
        self._matcher = matcher
        self._policy = policy
        self._compliance = compliance
        self._telemetry = telemetry
        self._settings = settings
        self._surfacer = surfacer
        self._classifier = classifier
        # product name -> QueryGraph. Populated once at IDENTIFY from the store; read on the
        # SPECULATIVE path too (which may not touch the store), so it must outlive the turn.
        self._qg_cache: dict[str, QueryGraph] = {}

    def _mark_item_facts_raised(self, session: CallSession, item: AgendaItem) -> None:
        """When we ask an agenda item, mark its grounding facts raised so the
        surfacer/§4a won't re-raise the same barrier/insight (cross-path dedup)."""
        for f in item.source_facts:
            session.raised_context_ids.add(fact_id(f))

    def _related_uncovered(
        self, session: CallSession, utterance: str
    ) -> Optional[AgendaItem]:
        """Highest-priority uncovered agenda item related to the rep's utterance.

        "Related" = the matcher maps the utterance to that item (score >= threshold).
        Returns None if nothing uncovered is on-topic. Cheap: lexical match only.
        """
        schema = SlotSchema.default()
        related: list[AgendaItem] = []
        for item in session.agenda:
            if item.id in session.covered_agenda_ids:
                continue
            result = self._matcher.match(utterance, schema, [item])
            if result.matched_agenda_id == item.id:
                related.append(item)
        if not related:
            return None
        return max(related, key=lambda a: a.priority)

    def _relevant_to_utterance(self, utterance: str, fact_text: str) -> bool:
        """Cheap relevance gate: is `fact_text` related to what the rep just said?

        Used to reject §4a surface proposals that are stale/irrelevant (the
        proposal is computed from the PRIOR turn, so it can suggest a barrier
        unrelated to the current utterance).
        """
        probe = AgendaItem(id="_probe", hcp_id="", target_slot="", phrased_question=fact_text)
        result = self._matcher.match(utterance, SlotSchema.default(), [probe])
        return result.matched_agenda_id == "_probe"

    def _apply_proposal(self, session: CallSession, utterance: str) -> Optional[BotAction]:
        """Dispose of the §4a background proposal — validated against current state.

        Honors only SURFACE (relevance-gated, not-yet-raised) and WRAP. It does
        NOT re-order the agenda (next_item_id is ignored) — letting the reasoner
        pick the next question makes it wander to a high-value barrier regardless
        of what the rep just said. Deterministic on-topic logic owns ordering.
        """
        prop = session.proposal
        if prop is None:
            return None
        if prop.surface and prop.surface_fact:
            fid = fact_id(prop.surface_fact)
            if (
                fid not in session.raised_context_ids
                and self._relevant_to_utterance(utterance, prop.surface_fact)
            ):
                session.raised_context_ids.add(fid)
                for item in session.agenda:
                    if prop.surface_fact in item.source_facts:
                        session.covered_agenda_ids.add(item.id)
                return BotAction(kind="SURFACE", text=prop.surface_fact)
        if prop.wrap and session.slot_state.all_required_filled() and not session.wrap_offered:
            session.wrap_offered = True
            return BotAction(kind="WRAP_UP")
        return None

    def _build_recap(self, session: CallSession) -> str:
        """Assemble the captured facts for an on-demand recall (what was discussed)."""
        parts: list[str] = []
        ri = getattr(session, "rolling_interaction", None)
        if ri is not None:
            if ri.products_discussed:
                parts.append("products discussed: " + ", ".join(ri.products_discussed))
            if ri.samples:
                parts.append("samples left: " + ", ".join(
                    f"{getattr(s, 'qty', '?')}x {getattr(s, 'product_id', '')}" for s in ri.samples))
            if ri.commitments:
                parts.append("next steps: " + "; ".join(ri.commitments))
        facts: dict = {}
        if self._surfacer is not None and hasattr(self._surfacer, "recap_facts"):
            facts = self._surfacer.recap_facts(session)
        if facts.get("in_call_barriers"):
            parts.append("issues you raised: " + "; ".join(facts["in_call_barriers"]))
        if not any(p.startswith("next steps") for p in parts) and facts.get("open_commitments"):
            parts.append("next steps: " + "; ".join(facts["open_commitments"]))
        # First-class volunteered facts (patient/demo/procedure) — so the summary is complete.
        if getattr(session, "captured_notes", None):
            parts.append("also noted: " + "; ".join(session.captured_notes))
        # ALWAYS include the recent conversation (not just as a fallback) so a SPECIFIC
        # question — "when is the procedure planned?" — can be answered from what the rep
        # actually said, even when structured facts also exist. Drop the current question.
        from callbot.legacy.session import transcript_without_declined
        convo = [f"{'rep' if t.speaker == 'rep' else 'bot'}: {t.text}"
                 for t in transcript_without_declined(session)[-12:] if t.text]
        if convo and convo[-1].startswith("rep:"):
            convo = convo[:-1]
        if convo:
            parts.append("conversation so far -> " + " | ".join(convo))
        return " || ".join(parts) if parts else "(nothing captured yet)"

    def process_turn(self, session: CallSession, rep_utterance: str,
                     speculative: bool = False, assume_intent: str = "") -> BotAction:
        """Process one rep utterance, update session state, return the next BotAction.

        `speculative=True` runs the LLM-FREE fast path (no classifier call): it assumes the
        rep is providing info (the common case) and uses only the synchronous AE/off-domain
        regex backstops. Used to phrase a default reply IN PARALLEL with the real classifier
        (taking the classifier off the blocking path); the caller reconciles against the real
        action and only keeps the speculative phrasing when they match.

        Steps (§8.4):
        1. Time the whole method.
        2. matcher.match → MatchResult.
        3. Lightweight slot tagging from utterance keywords/regex.
        4. Mark covered agenda items.
        5. "Capture before asking" — if a candidate item's slot is already
           filled, don't re-ask it.
        6. policy.select → BotAction.
        7. Handle divergence per settings.divergence_handling.
        8. Emit TurnTelemetry.
        9. Return BotAction.
        """
        t0 = time.perf_counter()
        session.speculative = speculative  # transient: gate side-effecting surfacing below
        session.qg_volunteered_now = []     # transient: answers recorded unasked THIS turn
        if not speculative:
            session.last_read = {}

        # ---- 2. Match -------------------------------------------------------
        match_result: MatchResult = self._matcher.match(
            rep_utterance,
            SlotSchema.default(),
            session.agenda,
        )

        # ---- 3. Slot tagging ------------------------------------------------
        slot_tags = _tag_slots(rep_utterance, session, self._compliance)

        for slot, value in slot_tags.items():
            session.slot_state.mark(slot, value)

        # If the matcher also identified a slot, mark it filled
        if match_result.matched_slot and not session.slot_state.filled.get(
            match_result.matched_slot, False
        ):
            session.slot_state.mark(match_result.matched_slot, True)

        # ---- 4. Mark covered agenda items -----------------------------------
        if match_result.matched_agenda_id:
            session.covered_agenda_ids.add(match_result.matched_agenda_id)

        # Also mark covered any agenda item whose target_slot just got filled
        for item in session.agenda:
            if item.target_slot in slot_tags:
                session.covered_agenda_ids.add(item.id)

        # ---- 5b. Comprehension: the LLM read of THIS turn (intent + AE + in_domain). One
        #          classifier call — the ONE already on the path; it yields the routing intent.
        analysis = self._classify(session, rep_utterance, slot_tags, speculative=speculative,
                                  assume_intent=assume_intent)
        intent = analysis.intent or "provide_info"
        ae = analysis.adverse_event

        # First-class capture: discrete free-form facts the rep volunteered (eligible
        # patient, demo request, scheduled procedure) are banked on the session so recall
        # and the end-of-call summary are COMPLETE — independent of the slot machinery.
        # ...but never from an off-domain turn: that content is DECLINED, and banking it put
        # "parking at the office is a hassle" into the recap as if it had been logged.
        if analysis.in_domain and intent != "off_domain":
            for note in (analysis.notes or []):
                if note and note not in session.captured_notes:
                    session.captured_notes.append(note)

        # Off-path coverage (§4a, hidden between turns): prune checklist topics the reasoner
        # judged genuinely covered (common sense, per-patient aware) — so the on-path pool
        # stays clean and the debrief converges. No hard-coded "covered" rules here.
        prop = session.proposal
        if prop is not None and getattr(prop, "covered_topics", None) and session.followup_queue:
            self._prune_covered(session, prop.covered_topics)

        diverge = (
            match_result.top_score < getattr(self._settings, "match_threshold", 0.35)
            and match_result.matched_agenda_id is None
        )

        # ---- 6/7. Route by (phase, intent). AE + off-domain are phase-independent. --------
        if ae:
            # Compliance-critical (§14): acknowledge ahead of anything else, in any phase.
            # F: the side-effect report is often the ANSWER to the pending tree question
            # ("anything notable?"). Record it first — the safety route never skipped the
            # tree before, so the answer was lost and the same question was asked again.
            self._advance_graph(session, analysis)
            action: BotAction = BotAction(kind="AE_ACK", text=rep_utterance)
            self._attach_tree_question(session, action)
        elif not analysis.in_domain or intent == "off_domain":
            action = BotAction(kind="DECLINE", text=rep_utterance)
            self._attach_tree_question(session, action)         # A + D: return to it
        else:
            action = self._route(session, intent, rep_utterance, slot_tags, match_result,
                                 analysis)

        if action.kind == "DECLINE" and rep_utterance not in session.declined_utterances:
            session.declined_utterances.append(rep_utterance)

        # The pending tree question stays pending ONLY while the bot's reply still carries it.
        # A detour that asks something else (a surfaced barrier, a concern, a wrap offer)
        # clears it — otherwise a later, unrelated line would be scored against a question
        # asked turns earlier. An interruption (a decline, a recap, a clarification, an
        # adverse-event acknowledgement) does NOT: `_attach_tree_question` puts the same
        # question back in that reply, so the rep's answer when they return still counts.
        # (Clearing it on interruptions lost the answer — defect A.)
        if not (action.node_id and action.node_id == session.qg_asked):
            session.qg_asked = ""

        session.proposal = None  # one-shot: a §4a hint is consumed (in CAPTURE) or dropped
        # status is DERIVED from phase (the API/writeback contract is unchanged).
        session.status = "wrapped" if session.phase in (Phase.WRAP, Phase.CLOSED) else "active"

        # ---- 8. Telemetry ---------------------------------------------------
        latency_ms = (time.perf_counter() - t0) * 1000.0
        turn_index = sum(1 for t in session.transcript if t.speaker == "rep")
        self._telemetry.record_turn(
            TurnTelemetry(
                session_id=session.id,
                turn_index=turn_index,
                top_match_score=match_result.top_score,
                matched_slot=match_result.matched_slot,
                matched_agenda_id=match_result.matched_agenda_id,
                novel_entities=[],
                question_unanswered=diverge,
                latency_ms=latency_ms,
            )
        )

        return action

    # ------------------------------------------------------------------
    # Bot-initiated open + comprehension + phase routing
    # ------------------------------------------------------------------

    def open_call(self, session: CallSession) -> BotAction:
        """The BOT speaks first: greet + ready-check, then await the rep. Called by the
        session/API start_call so a new session opens with the bot's line (GREETING ->
        IDENTIFY). The phraser's `opening` branch renders the greeting."""
        self._reserve_grounded(session)
        session.phase = Phase.IDENTIFY
        session.status = "active"
        return BotAction(kind="ASK")

    def _classify(self, session: CallSession, utt: str, slot_tags: dict,
                  speculative: bool = False, assume_intent: str = "") -> TurnAnalysis:
        """The comprehension call (or a safe default when no classifier is wired / speculative).
        Folds fills/objection into the capture slot-tags; applies the fail-open AE + off-domain
        SAFETY backstops (the only regex left in the loop, and only as a safety net)."""
        sym = getattr(self._compliance, "has_adverse_symptom", None)
        if speculative or self._classifier is None:
            # LLM-FREE fast path: assume provide_info; AE via the broad regex (fail-safe), and
            # the off-domain regex backstop. This is the speculative default phrased in parallel
            # with the real classifier (or the offline path when no classifier is wired).
            ae = ("adverse_event_flag" in slot_tags) or (bool(sym(utt)) if sym else False)
            if ae:
                session.slot_state.mark("adverse_event_flag", True)
            # Phase-aware speculation (Layer 3): guess the phase's MOST-LIKELY intent so
            # control turns (a closing "yes/no", a go-ahead) match the real route and reuse the
            # fast speculative phrasing. Offline (no classifier) keeps the historical default.
            intent = self._speculative_intent(session) if speculative else "provide_info"
            if speculative and assume_intent:
                # A second speculative guess ("the rep is closing", "the rep is lost"), phrased
                # in parallel so a control turn can reuse a ready reply too. Same routing code
                # as the real turn - it only decides WHICH reply to pre-phrase.
                intent = assume_intent
            in_domain = True
            # Off-domain backstop only on a SPECULATIVE pass (to mirror the real route's
            # DECLINE so they match). With NO classifier wired (offline DM unit tests) we keep
            # the historical "capture neutrally, never hard-classify off-topic" behavior.
            if speculative and not ae and _OFFDOMAIN_RE.search(utt):
                domain_signal = any(s in slot_tags for s in (
                    "products_discussed", "samples", "objections", "commitments_next_steps"))
                if not domain_signal:
                    in_domain, intent = False, "off_domain"
            return TurnAnalysis(intent=intent, adverse_event=ae, in_domain=in_domain)
        recent = "\n".join(f"{t.speaker}: {t.text}" for t in session.transcript[-5:])
        # If the bot's last line was a query-graph GATE, tell the classifier the CLOSED set of
        # legal answers. Inferring yes/no from prose is where it slipped ("he's committed,
        # wants to start him on it" read as "no"); choosing from an enumerated set is the kind
        # of judgement a small fast model is reliable at. Costs no extra call.
        qg = self._graph(session)
        if qg is not None and session.qg_asked and qg.is_gate(session.qg_asked):
            recent += gate_hint(qg, session.qg_asked)
        if qg is not None and session.qg_history:
            recent += revision_hint(qg, session.qg_history[-1], session.qg_asked)
        ahead_qg, offered = self._ahead_offer(session, qg)
        signal_node = (session.qg_asked or session.qg_node) if qg is not None else (
            offered[0] if offered else "")
        # the signal FIRST: a state change decides where the walk is, and read after a list
        # of later questions the model answered those instead (round 15: "she started
        # someone on INLEXZO last month" came back as "not decided", no signal)
        recent += signal_hint(ahead_qg, signal_node)
        recent += ahead_hint(ahead_qg, offered, session.qg_known)
        analysis = self._classifier.classify(utt, recent)
        self._take_signal(session, ahead_qg, signal_node, analysis)
        if not (qg is not None and session.qg_asked and qg.is_gate(session.qg_asked)):
            # No yes/no question is pending, so a gate answer answers nothing - and left in, it
            # blocked a real correction: after the branch had ended, "yeah he's comfortable now,
            # ready to go" revised "ready? no" to yes, but also carried gate_answer=yes and so
            # was not treated as a correction (live, round 6 patient_anxious).
            analysis.gate_answer = ""
            analysis.gate_quote = ""
        _drop_no_op_revision(session, analysis)
        session.last_read = {k: getattr(analysis, k, None) for k in (
            "intent", "in_domain", "gate_answer", "gate_quote", "revises_earlier",
            "revised_answer", "ahead_answers", "adverse_event", "signal")}
        self._bank_ahead(session, ahead_qg, offered, analysis, utt)
        for f in analysis.fills:
            if f not in slot_tags:
                slot_tags[f] = True
                session.slot_state.mark(f, True)
        if analysis.objection and "objections" not in slot_tags:
            slot_tags["objections"] = True
            session.slot_state.mark("objections", True)
        # ACTION ae: the classifier's precise read OR a NARROW specific-symptom hit it
        # missed — NOT the broad detector, so an HCP "side-effect profile" concern stays a
        # conversational ACK_CONCERN. The broad regex still sets the slot for fail-open
        # SAFETY routing (a human triages), keeping action and routing decoupled.
        ae = analysis.adverse_event or (bool(sym(utt)) if sym else False)
        if ae or "adverse_event_flag" in slot_tags:
            session.slot_state.mark("adverse_event_flag", True)
        analysis.adverse_event = ae
        # Off-domain SAFETY backstop: the SLM occasionally marks commute/weather/meal
        # chit-chat as in_domain. If it clearly matches non-pharma logistics and carries no
        # logging signal, force a decline.
        if analysis.in_domain and not ae and _OFFDOMAIN_RE.search(utt):
            domain_signal = any(s in slot_tags for s in (
                "products_discussed", "samples", "objections", "commitments_next_steps"))
            if not domain_signal:
                analysis.in_domain = False
                analysis.intent = "off_domain"
        return analysis

    @staticmethod
    def _offerable(qg, nodes: list[str]) -> list[str]:
        """Drop questions the tree marks `ask_always`: the domain team wants those ASKED,
        never taken from a hint (the prescribing decision - "interested but..." kept being
        recorded as "not decided")."""
        return [n for n in nodes if not qg.ask_always(n)]

    def _ahead_offer(self, session, qg) -> tuple:
        """(graph, node ids) the rep may answer before being asked: everything within
        `_AHEAD_DEPTH` answers of the pending question. At IDENTIFY the tree is not loaded
        yet, but the opener can already carry answers ("saw Fulton - he's got a patient he's
        starting") - so offer the HCP's entry question and what follows it."""
        if qg is not None:
            pending = session.qg_asked or session.qg_node
            return ((qg, self._offerable(qg, qg.ahead_with_topics(pending, _AHEAD_DEPTH)))
                    if pending else (qg, []))
        if session.phase != Phase.IDENTIFY or session.followups_loaded:
            return None, []
        prods = self._products_for_hcp(session)
        if not prods:
            return None, []
        g = QueryGraph(prods[0].get("query_graph") or {})
        entry = g.entry(prods[0].get("stage") or "unknown") if g else None
        if not entry:
            return None, []
        return g, [entry] + self._offerable(g, g.ahead_with_topics(entry, _AHEAD_DEPTH))

    def _take_signal(self, session, qg, node: str, analysis) -> None:
        """A state change the rep stated ("he's already got patients on it"), if the tree has
        a transition for it from the pending node: remembered as the pending jump, applied at
        the next ask (`_ask_tree_node`). Answers banked for the old branch are dropped."""
        sig = (getattr(analysis, "signal", "") or "").strip()
        if not sig or qg is None or not node:
            return
        if not analysis.in_domain or (analysis.intent or "provide_info") not in (
                "provide_info", "affirm"):
            return
        target = qg.signal_target(node, sig)
        if not target:
            return
        session.qg_signal = {"signal": sig, "from": node, "to": target}
        session.qg_known = {}
        analysis.ahead_answers = []

    def _bank_ahead(self, session, qg, offered: list[str], analysis, utt: str = "") -> None:
        """Keep valid ahead answers on the session; they are applied when the walk gets there.

        Only answers to OFFERED questions with a legal answer are kept - the model cannot
        invent a node or an outcome. The latest statement wins."""
        if session.qg_signal:
            return                              # the walk is jumping; those answers are moot
        intent = getattr(analysis, "intent", "") or "provide_info"
        if not analysis.in_domain or intent not in ("provide_info", "affirm", "correction"):
            return
        pending = (session.qg_asked or session.qg_node) if session.qg_id else ""
        changed = False
        for nid, ans in usable_ahead(qg, offered, pending, analysis, utt).items():
            old = session.qg_known.get(nid)
            changed = changed or (old is not None and old != ans)
            session.qg_known[nid] = ans
        # Correcting something said AHEAD ("access is sorted", then "hang on, the PA is still
        # pending") is fully handled by the update above. Nothing was recorded for it, so
        # there is nothing to undo - and undoing would take back an unrelated correct answer.
        if changed and _is_correction(analysis):
            analysis.intent = "provide_info"
            analysis.revises_earlier = False
            analysis.revised_answer = ""

    def _speculative_intent(self, session) -> str:
        """The most-likely intent for the current phase — used to speculate control turns so
        they MATCH the real route (and reuse the fast speculative phrasing). Each guess routes
        to a store-free action: WRAP/CLOSED a confirming "yes/no" -> terminal sign-off; the
        first IDENTIFY turn -> the go-ahead; otherwise the rep is providing visit content."""
        if session.phase in (Phase.WRAP, Phase.CLOSED):
            return "decline_more"   # the rep is confirming/closing
        if session.phase == Phase.IDENTIFY and not session.hcp_confirmed \
                and not session.pending_product:
            return "affirm"          # the go-ahead before they name the HCP
        return "provide_info"

    def _route(self, session: CallSession, intent: str, utt: str,
               slot_tags: dict, match_result: MatchResult, analysis=None) -> BotAction:
        """Dispatch by conversation phase. Each phase defines its legal actions, so the
        "anything else?" loop and post-wrap agenda bleed are impossible by construction."""
        phase = session.phase
        if phase == Phase.GREETING:
            # Bot hadn't opened yet (rep spoke first / a non-bot-initiated path). Greet,
            # then move to IDENTIFY — the phraser's `opening` branch renders the greeting.
            self._reserve_grounded(session)
            session.phase = Phase.IDENTIFY
            return BotAction(kind="ASK")
        if phase == Phase.IDENTIFY:
            return self._h_identify(session, intent, utt, slot_tags)
        if phase == Phase.WRAP:
            return self._h_wrap(session, intent, utt, slot_tags, match_result, analysis)
        if phase == Phase.CLOSED:
            return self._h_closed(session, intent, utt, slot_tags, match_result, analysis)
        return self._h_capture(session, intent, utt, slot_tags, match_result,
                               analysis)  # CAPTURE

    # ---- per-phase handlers ----

    def _h_identify(self, session, intent, utt, slot_tags) -> BotAction:
        """FIRST confirm WHO (HCP + account). The PRODUCT we DON'T ask — the graph already maps
        the HCP to it (by disease_group), so derive it SILENTLY, load the debrief queue
        (cross-visit continuity + the product's topics) and lead straight into the debrief."""
        if intent == "question":
            return BotAction(kind="RECAP", text=self._build_recap(session))
        if intent == "confusion":
            return BotAction(kind="ASK", clarify=True)
        if intent in ("decline_more", "end_call"):
            if not session.hcp_confirmed:
                # "Not at the moment" to the ready-check: nothing is logged yet, so there is
                # nothing to wrap - postpone and close (domain team feedback, 2026-09-17).
                session.phase = Phase.CLOSED
                session.wrap_offered = True
                return BotAction(kind="WRAP_UP", final=True, category="postpone")
            return self._offer_wrap(session)
        if intent == "affirm" and not session.hcp_confirmed and not session.hcp_confirm_asked:
            return BotAction(kind="ASK", intro=True)  # go-ahead -> ask who + account FIRST
        if (not session.hcp_confirmed and not session.hcp_confirm_asked
                and intent != "affirm"):
            # The reply should name the HCP this call is for. "I met at Boston Medical Center"
            # named an account only, and the debrief went on without ever checking who - so
            # ask once ("was that Dr. Fulton?"); an affirmation, or naming them, confirms.
            name = self._hcp_name(session)
            if name and not _mentions_person(name, utt):
                session.hcp_confirm_asked = True
                return BotAction(kind="ASK", intro=True, category="confirm_hcp", text=name)

        # The rep named the HCP/account -> confirm them; derive the product SILENTLY from the
        # graph (no "is this INLEXZO?" — we already know it) and load the debrief.
        first = not session.hcp_confirmed
        session.hcp_confirmed = True
        if not session.identified_products:
            prods = self._products_for_hcp(session)  # graph HCP -> product mapping
            if prods:
                name = prods[0]["name"]
                session.identified_products.append(name)
                self._load_followups(session, name)  # continuity + product topics
            elif first:
                # graph has no product for this HCP -> the only time we ask which product.
                return BotAction(kind="ASK", intro=True, category="product")
        session.phase = Phase.CAPTURE
        # lead the first debrief topic (the product is known; the phraser acknowledges the HCP).
        nxt = self._next_followup(session)
        if nxt is not None:
            return nxt
        snippet = utt.strip().rstrip(".")
        return BotAction(kind="ACKNOWLEDGE", text=f"Got it — noted: {snippet}.")

    # ---- product-driven debrief queue (continuity + predefined product topics) ----

    def _hcp_name(self, session) -> str:
        if self._surfacer is not None and hasattr(self._surfacer, "hcp_name"):
            try:
                return self._surfacer.hcp_name(session) or ""
            except Exception:
                return ""
        return ""

    def _products_for_hcp(self, session) -> list:
        # A pure in-memory READ, so it is allowed on a speculative pass too. Skipping it meant
        # the opener's pre-phrased reply could never be the first tree question - every call's
        # first turn paid classifier + a second phrasing (36/36 calls, p50 1.9 s). Writes (the
        # persisted stage) stay guarded by `speculative` where they happen.
        if self._surfacer is not None and hasattr(self._surfacer, "products_for_hcp"):
            try:
                return self._surfacer.products_for_hcp(session)
            except Exception:
                return []
        return []

    def _load_followups(self, session, product_name: str) -> None:
        """Populate the debrief checklist ONCE: cross-visit CONTINUITY first (last time's
        commitments/objections), then this product's topics.

        The product's topics come from its QUERY GRAPH when it has one: the HCP's persisted
        STAGE selects the entry node and we load only that BRANCH (a few open topics), not
        the whole product list. Brands without a graph keep the flat `followups`."""
        if session.followups_loaded:
            return
        queue: list[str] = []
        tree_driven = False
        for p in self._products_for_hcp(session):
            if p.get("name") != product_name:
                continue
            qg = QueryGraph(p.get("query_graph") or {})
            if qg:
                self._qg_cache[product_name] = qg
                session.qg_id = qg.id or product_name
                session.qg_stage = p.get("stage") or "unknown"
                entry = qg.entry(session.qg_stage)
                if entry:
                    # The tree is NOT queued - `qg_node` is the position, advanced only by a
                    # real answer.
                    session.qg_node = entry
                    tree_driven = True
                    break
            queue += list(p.get("followups", []) or [])  # flat fallback
            break
        if self._surfacer is not None:
            try:
                if tree_driven and hasattr(self._surfacer, "continuity_facts"):
                    # Woven into tree questions as context. Asked as separate turns ahead of
                    # the tree they shifted every later answer onto the wrong gate (31/32 live
                    # calls; 1/1 passed without them vs 6/31 with).
                    session.continuity_context = self._surfacer.continuity_facts(session)
                elif hasattr(self._surfacer, "continuity_followups"):
                    queue = self._surfacer.continuity_followups(session) + queue
            except Exception:
                pass
        session.followup_queue = queue
        session.followups_loaded = True

    # ---- query-graph traversal (deterministic; never an LLM decision) ----

    def _graph(self, session) -> Optional[QueryGraph]:
        """The active product's graph, from the process-level cache (store-free, so the
        SPECULATIVE pass can use it too)."""
        if not session.qg_id or not session.identified_products:
            return None
        return self._qg_cache.get(session.identified_products[0])

    def _reload_branch(self, session, qg: QueryGraph, node: str) -> None:
        """Move the tree position. The queue holds continuity promises only, so there is
        nothing to rebuild - the position alone decides the next question."""
        session.qg_node = node

    def _tree_open(self, session) -> bool:
        """Is a tree question still outstanding? (Used to keep the generic SURFACE/concern
        detours from displacing it.)"""
        qg = self._graph(session)
        node = session.qg_node
        return qg is not None and bool(node) and not qg.is_terminal(node)

    def _advance_graph(self, session, analysis) -> bool:
        """Apply the rep's answer to the tree: advance the node, persist the new stage, reload
        the branch. A missing/unmatched answer is a no-op - the node stays pending and is
        re-asked (bounded), so a classifier miss can never strand the call.

        GATES advance on their closed `gate_answer`. OPEN questions (capture/topic) advance on
        any substantive reply — the rep giving visit content in answer to them. Before this
        they never advanced: an answered capture was re-asked, then logged as SKIPPED."""
        qg = self._graph(session)
        asked = session.qg_asked
        if qg is None or not asked:
            return False
        if not qg.is_gate(asked):
            if not _answers_open_question(analysis):
                return False
            answer = "answered"
        else:
            # Only an ANSWER answers a gate. A question to the bot, confusion, a correction or
            # a wrap-up can still carry a stray yes/no reading ("wait NO, he hasn't decided").
            if (getattr(analysis, "intent", "") or "provide_info") not in ("provide_info",
                                                                           "affirm"):
                return False
            if _is_correction(analysis):
                return False
            answer = getattr(analysis, "gate_answer", "") or ""
            if qg.advance(asked, answer) is None:
                return False
        self._record_answer(session, qg, asked, answer)
        self._drain_known(session, qg)
        return True

    def _drain_known(self, session, qg: QueryGraph) -> None:
        """Record answers the rep already gave, as the walk reaches their questions."""
        for _ in range(_MAX_WALK_FORWARD * 2):
            node = session.qg_node
            answer = session.qg_known.get(node) if node else None
            if answer is None:
                return
            if qg.is_gate(node) and qg.advance(node, answer) is None:
                session.qg_known.pop(node, None)
                return
            self._record_answer(session, qg, node, answer, volunteered=True)

    def _record_answer(self, session, qg: QueryGraph, node: str, answer: str,
                       volunteered: bool = False) -> None:
        """Record one answer (already validated) and move the tree on. The single path for an
        asked answer and a volunteered one, so history, undo and stage persistence agree."""
        if qg.is_gate(node):
            nxt, set_stage = qg.advance(node, answer)
        else:
            nxt, set_stage = qg.step(node), ""
        entry = {"node": node, "answer": answer, "stage_before": session.qg_stage}
        if volunteered:
            entry["volunteered"] = True
            session.qg_volunteered_now.append({"node": node, "answer": answer})
        session.qg_history.append(entry)
        session.qg_known.pop(node, None)
        session.qg_asked = ""
        session.qg_path.append(node + ":" + answer)
        if set_stage:
            session.qg_stage = set_stage
            if (not getattr(session, "speculative", False) and session.identified_products
                    and self._surfacer is not None
                    and hasattr(self._surfacer, "set_product_stage")):
                self._surfacer.set_product_stage(
                    session, session.identified_products[0], set_stage)
        if not nxt or qg.is_terminal(nxt):
            session.qg_node = ""     # branch complete for this visit
            return
        self._reload_branch(session, qg, nxt)

    def _ask_tree_node(self, session, qg: QueryGraph, context_fact: str = ""):
        """Ask the CURRENT tree node. The node is NOT consumed: it stays current until the
        rep's answer advances it, so an unread answer RE-ASKS the same question instead of
        silently skipping it. After _MAX_NODE_ASKS attempts we move on along the likely path
        WITHOUT recording an answer — a skipped question is recoverable, a fabricated answer
        in a clinical record is not."""
        jump_line = self._apply_jump(session, qg)
        self._drain_known(session, qg)              # never ask what the rep already said
        node = session.qg_node
        for _ in range(_MAX_WALK_FORWARD):
            if not node or qg.is_terminal(node):
                session.qg_node = ""
                return None
            if session.qg_asks.get(node, 0) < _MAX_NODE_ASKS:
                break
            session.qg_skipped.append(node)          # asked our limit, still no answer
            if qg.is_gate(node):
                # B: never guess which branch the rep is on. Following the LIKELY answer asked
                # "what's stopping him from prescribing?" right after "he wants to go ahead".
                session.qg_node = ""
                return None
            node = qg.step(node)                      # open question: only one way forward
            session.qg_node = node or ""
        else:
            session.qg_node = ""
            return None
        session.qg_node = node
        session.qg_asked = node
        session.qg_asks[node] = session.qg_asks.get(node, 0) + 1
        # One piece of context per question: a §4a fact when there is one this turn, otherwise
        # the next cross-visit continuity item. Continuity is consumed only when actually used.
        if not context_fact and session.continuity_context:
            context_fact = session.continuity_context.pop(0)
        line = jump_line or sayback_line(qg, session.qg_volunteered_now, len(session.transcript))
        confirmed = "" if line else "; ".join(said_back(qg, v["node"], v["answer"])
                                              for v in session.qg_volunteered_now)
        return BotAction(kind="ASK", topic=qg.topic(node), node_id=node,
                         context_fact=context_fact, confirmed=confirmed, confirmed_line=line,
                         # upcoming questions: context for the phraser (don't stack/pre-empt),
                         # never a menu to choose from — see `fixed_topic` in legacy/tools/qa_cli.
                         topics_open=qg.branch_topics(node),
                         discussed=self._discussed_so_far(session))

    def _apply_jump(self, session, qg: QueryGraph) -> str:
        """Take the pending signal-driven jump, if any: the rep stated a state change the tree
        has a transition for ("he's already got patients on it"), so the walk moves to the
        transition's target and the stage follows. Returns the say-back line ("Got it - the HCP
        already has patients on INLEXZO treatment.") so a misread jump is audible."""
        jump = session.qg_signal
        if not jump:
            return ""
        session.qg_signal = {}
        target = jump.get("to", "")
        if not target or qg.node(target) is None or qg.is_terminal(target):
            return ""
        session.qg_jumps.append(dict(jump))
        session.qg_node = target
        session.qg_asked = ""
        stage = qg.stage_of(target)
        if stage and stage != session.qg_stage:
            session.qg_stage = stage
            if (not getattr(session, "speculative", False) and session.identified_products
                    and self._surfacer is not None
                    and hasattr(self._surfacer, "set_product_stage")):
                self._surfacer.set_product_stage(session, session.identified_products[0], stage)
        meaning = qg.signals().get(jump.get("signal", ""), "")
        if not meaning:
            return ""
        return (f"{_SAYBACK_OPENERS[len(session.transcript) % len(_SAYBACK_OPENERS)]} "
                f"{meaning.rstrip('.')}.")

    def _attach_tree_question(self, session, action: BotAction) -> bool:
        """Carry the tree question in a reply that is not itself a tree question — a decline,
        a recap, a clarification, an adverse-event acknowledgement — so the bot returns to
        where the debrief was and the rep's answer when they come back is still scored.

        Re-carrying the SAME pending question does not count against its ask limit: the rep
        interrupted, they did not fail to answer."""
        qg = self._graph(session)
        if qg is None:
            return False
        line = self._apply_jump(session, qg)        # an AE turn may carry the jump too
        if line:
            action.confirmed_line = line
        node = session.qg_asked or session.qg_node
        if not node or qg.is_terminal(node):
            return False
        if session.qg_asked != node:                 # a fresh ask of the next question
            session.qg_asks[node] = session.qg_asks.get(node, 0) + 1
        session.qg_asked = node
        session.qg_node = node
        action.topic = qg.topic(node)
        action.node_id = node
        return True

    def _undo_last_answer(self, session) -> Optional[str]:
        """Undo the most recently recorded tree answer (a correction almost always refers to
        the last thing said) and make that question current again. Returns the node, or None
        when there is nothing to undo."""
        qg = self._graph(session)
        if qg is None or not session.qg_history:
            return None
        last = session.qg_history.pop()
        node = last["node"]
        for i in range(len(session.qg_path) - 1, -1, -1):
            if session.qg_path[i].partition(":")[0] == node:
                session.qg_path.pop(i)
                break
        before = last.get("stage_before") or session.qg_stage
        if before != session.qg_stage:
            session.qg_stage = before
            if (not getattr(session, "speculative", False) and session.identified_products
                    and self._surfacer is not None
                    and hasattr(self._surfacer, "set_product_stage")):
                self._surfacer.set_product_stage(session, session.identified_products[0], before)
        session.qg_node = node
        session.qg_asked = ""                         # _attach_tree_question re-asks it
        session.qg_asks[node] = 0                     # a fresh chance at the corrected answer
        return node

    def _next_followup(self, session, context_fact: str = ""):
        """The next debrief question.

        With a QUERY GRAPH: cross-visit CONTINUITY promises first (they are commitments from
        the last visit, not tree nodes), then the tree's current node — which is asked, not
        popped (see `_ask_tree_node`).

        Without one: the original flat checklist behaviour — pop ONE topic (so the list always
        drains) and hand the phraser the whole open pool so it picks the next genuinely-open
        one with common sense. There the core never decides coverage; with a tree it does."""
        qg = self._graph(session)
        if qg is not None:
            if session.followup_queue:
                lead = session.followup_queue.pop(0)
                return BotAction(kind="ASK", topic=lead,
                                 topics_open=list(session.followup_queue),
                                 discussed=self._discussed_so_far(session))
            return self._ask_tree_node(session, qg, context_fact)
        if not session.followup_queue:
            return None
        pool = list(session.followup_queue)         # full open checklist for the on-path judge
        lead = session.followup_queue.pop(0)
        return BotAction(kind="ASK", topic=lead, topics_open=pool,
                         discussed=self._discussed_so_far(session))

    # ---- speculation support (latency) ----

    def gate_candidates(self, session: CallSession) -> list[BotAction]:
        """Every question the tree could ask NEXT, given the gate the bot just asked.

        A gate has 2-3 answers, each leading to a different next question - all knowable
        BEFORE the rep replies. The API phrases these in parallel with the classifier, so a
        gate turn reuses a pre-phrased reply whichever way the rep answers instead of paying
        classifier + phrasing serially. Pure and side-effect-free: it works on a copy and
        never touches the store."""
        qg = self._graph(session)
        asked = session.qg_asked
        if qg is None or not asked or not qg.is_gate(asked):
            return []
        out: list[BotAction] = []
        for _answer, nxt, _set_stage in qg.outcomes(asked):
            if qg.is_terminal(nxt):
                continue
            probe = session.model_copy(deep=True)
            probe.speculative = True             # a drained known answer must not hit the store
            probe.qg_volunteered_now = []        # last turn's say-back is not this turn's
            probe.followup_queue = []            # continuity is answered before the tree
            self._reload_branch(probe, qg, nxt)
            act = self._ask_tree_node(probe, qg)
            if act is not None:
                out.append(act)
        return out

    def _prune_covered(self, session, covered) -> None:
        """Remove checklist topics the §4a reasoner echoed as covered (verbatim substring
        match against the checklist). The judgment is the model's; this just applies it.

        EXCEPT query-graph nodes. A gate is 'covered' when the rep ANSWERS it - that is read
        deterministically by `_advance_graph`. Letting a background model delete the pending
        gate empties a 1-3 node branch, and the tree then stops advancing for the rest of the
        call (observed in the stress run once the store had accumulated barriers). §4a keeps
        its say over continuity and flat-checklist topics, where its common sense helps."""
        cov = [c.strip().lower() for c in covered if c and c.strip()]
        if not cov:
            return
        qg = self._graph(session)

        def is_covered(topic: str) -> bool:
            if qg is not None and qg.node_for_topic(topic) is not None:
                return False  # tree node: only the rep's answer closes it
            tl = topic.strip().lower()
            return any(c == tl or c in tl or tl in c for c in cov)
        session.followup_queue = [t for t in session.followup_queue if not is_covered(t)]

    def _discussed_so_far(self, session) -> str:
        """Compact 'what's been captured this call' — the context the on-path phraser uses to
        judge topic coverage (incl. per-patient recurrence). Kept short for latency."""
        parts: list[str] = []
        notes = getattr(session, "captured_notes", None)
        if notes:
            parts.append("noted: " + "; ".join(notes[-6:]))
        # Off-domain turns we DECLINED are not visit content. Feeding them back here made the
        # next turn acknowledge them as logged ("Got it — lunch tomorrow is on the calendar")
        # one turn after correctly refusing to do it.
        declined = set(getattr(session, "declined_utterances", []) or [])
        reps = [t.text for t in session.transcript
                if t.speaker == "rep" and t.text not in declined][-6:]
        if reps:
            parts.append("rep said: " + " | ".join(reps))
        return " || ".join(parts)

    def _h_capture(self, session, intent, utt, slot_tags, match_result,
                   analysis=None) -> BotAction:
        # The rep just answered the tree's last question: a GATE answer advances the HCP's
        # stage and re-loads the branch, so the next question is the domain-correct one.
        # C: a correction revises the answer it corrects — it is not an answer to whatever
        # question happens to be pending ("wait no, he hasn't decided" was recorded as "no
        # patient barrier" while "decided to prescribe: yes" stood).
        if _is_correction(analysis):
            undone = self._undo_last_answer(session)
            if undone:
                # The correction usually carries the new answer ("hasn't decided" = no). Apply
                # it and move on, as a colleague would; re-ask only when it doesn't say.
                qg = self._graph(session)
                revised = (getattr(analysis, "revised_answer", "") or "").strip().lower()
                if qg is not None and revised and qg.advance(undone, revised) is not None:
                    session.qg_asked = undone
                    self._advance_graph(session, TurnAnalysis(intent="provide_info",
                                                              gate_answer=revised))
                    # Recorded without the rep answering the question just asked - so say it
                    # back like a volunteered answer: a misread correction is heard at once.
                    session.qg_volunteered_now.insert(0, {"node": undone, "answer": revised})
                    nxt = self._next_followup(session)
                    if nxt is not None:
                        return nxt
                    snippet = utt.strip().rstrip(".")
                    return BotAction(kind="ACKNOWLEDGE", text=f"Got it — {snippet}.")
                action = BotAction(kind="ASK")
                self._attach_tree_question(session, action)
                return action
            # Nothing recorded to correct. Keep the question on the table: returning a bare
            # acknowledgement dropped it ("did I mention the prior auth?" read as a correction).
            action = BotAction(kind="ASK")
            if self._attach_tree_question(session, action):
                return action
            snippet = utt.strip().rstrip(".")
            return BotAction(kind="ACKNOWLEDGE", text=f"Got it — {snippet}.")
        consumed = self._advance_graph(session, analysis)
        if intent == "question":
            action = BotAction(kind="RECAP", text=self._build_recap(session))
            self._attach_tree_question(session, action)         # A + D
            return action
        if intent in ("decline_more", "end_call"):
            return self._offer_wrap(session)
        if intent == "confusion":
            action = BotAction(kind="ASK", clarify=True)
            self._attach_tree_question(session, action)         # A + D
            return action
        if intent == "affirm":
            # keep the debrief moving — ask the next topic if any, else acknowledge.
            return self._next_followup(session) or BotAction(kind="ACKNOWLEDGE", text="Got it.")
        return self._capture_action(session, utt, slot_tags, match_result,
                                    consumed=consumed)  # provide_info

    def _h_wrap(self, session, intent, utt, slot_tags, match_result,
                analysis=None) -> BotAction:
        if intent == "question":
            return BotAction(kind="RECAP", text=self._build_recap(session))
        if intent in ("provide_info", "correction"):
            session.phase = Phase.CAPTURE  # rep added more after we offered to wrap
            consumed = self._advance_graph(session, analysis)
            return self._capture_action(session, utt, slot_tags, match_result,
                                        consumed=consumed)
        if intent == "confusion":
            return BotAction(kind="ASK", clarify=True)
        return self._offer_wrap(session)  # affirm / decline_more / end_call -> terminal close

    def _h_closed(self, session, intent, utt, slot_tags, match_result,
                  analysis=None) -> BotAction:
        if intent == "question":
            return BotAction(kind="RECAP", text=self._build_recap(session))
        if intent in ("provide_info", "correction"):
            session.phase = Phase.CAPTURE  # genuinely new content -> re-open capture
            return self._capture_action(session, utt, slot_tags, match_result)
        session.wrap_offered = True  # affirm / decline_more / end_call / confusion -> sign-off
        return BotAction(kind="WRAP_UP", final=True)

    # ---- shared capture + wrap helpers ----

    def _capture_action(self, session, utt, slot_tags, match_result,
                        consumed: bool = False) -> BotAction:
        """The CAPTURE provide_info move. Order (mirrors the prior policy's precedence):
        memory re-raise > concrete sample fact > fresh grounded surface (off concern) >
        §4a proposal (relevance-gated, even on concern) > engage concern > on-topic ask >
        neutral acknowledge."""
        if (self._surfacer is not None and hasattr(self._surfacer, "already_known")
                and not getattr(session, "speculative", False)):  # store read -> skip in spec
            recalled = self._surfacer.already_known(session, utt)
            if recalled is not None:
                return BotAction(kind="ACK_CONCERN", text=utt, recall=True, recall_text=recalled)
        snippet = utt.strip().rstrip(".")
        if "samples" in slot_tags:
            # concrete loggable fact — acknowledge/log it; never pivot or surface over it.
            return BotAction(kind="ACKNOWLEDGE", text=f"Got it — noted: {snippet}.")
        concern = "objections" in slot_tags and "commitments_next_steps" not in slot_tags
        # A product QUERY GRAPH is the agenda while it has open nodes: a detour (grounded
        # surface, generic concern ack) that consumes the turn pushes the pending gate a turn
        # late, and the rep's next line then lands on the WRONG node - the tree desyncs from
        # the conversation. So while the tree is open the tree question wins; the account
        # barrier is still surfaced once the branch drains (and §4a can still propose it).
        tree_open = self._tree_open(session)
        # This utterance was the ANSWER to a tree question and that answer closed the branch:
        # it is already logged. Don't surface over it, treat it as a fresh concern, or ask an
        # on-topic follow-up about it (traced: "they want prior therapy documentation" was
        # recorded by the tree and then interrogated again as a new concern).
        closed_by_answer = consumed and not tree_open
        if closed_by_answer:
            concern = False
        # Fresh entity-triggered surface — suppressed on a concern turn (engaging THAT
        # concern beats pivoting to an unrelated account note). Skipped on a SPECULATIVE pass
        # because surface() mutates the shared store (mark_followups_done) — a speculative
        # pass must be side-effect-free; if the real route surfaces, they simply won't match
        # and we re-phrase.
        if (not concern and not tree_open and not closed_by_answer and self._surfacer is not None
                and not getattr(session, "speculative", False)):
            surfaced = self._surfacer.surface(session, utt)
            if surfaced is not None:
                session.raised_context_ids.add(surfaced.id)
                for item in session.agenda:
                    if surfaced.text in item.source_facts:
                        session.covered_agenda_ids.add(item.id)
                return BotAction(
                    kind="SURFACE", text=surfaced.text,
                    followup=(getattr(surfaced, "kind", "") == "followup"),
                    category=getattr(surfaced, "category", "") or "",
                )
        # §4a proposal — relevance-gated already, so it may fire even on a concern turn
        # (only when the fact genuinely matches what the rep raised).
        prop = self._apply_proposal(session, utt)
        context_fact = ""
        if prop is not None:
            if tree_open and prop.kind == "SURFACE" and prop.text:
                # A tree question is pending: don't spend the turn on the barrier — carry it
                # into that question so one turn does both. Already marked raised by
                # _apply_proposal, so it will not be surfaced again later.
                context_fact = prop.text
            else:
                return prop
        # With a product QUERY GRAPH, the tree outranks a generic concern detour: its
        # barrier-capture nodes ARE the concern engagement, and a detour here would push the
        # next gate a turn late and desync the stage from the conversation. Without a graph
        # the original precedence (engage the concern first) is unchanged.
        if concern and not tree_open:
            return BotAction(kind="ACK_CONCERN", text=utt)
        nxt = self._next_followup(session, context_fact)  # continuity + product debrief
        if nxt is not None:
            if context_fact and not nxt.context_fact:
                nxt.context_fact = context_fact   # flat-checklist ASK: attach after the fact
            return nxt
        if context_fact:
            # the tree closed between the proposal and here — raise it on its own after all
            return BotAction(kind="SURFACE", text=context_fact)
        if closed_by_answer:
            return BotAction(kind="ACKNOWLEDGE", text=f"Got it — noted: {snippet}.")
        if concern:
            return BotAction(kind="ACK_CONCERN", text=utt)
        on_topic = self._related_uncovered(session, utt)
        if on_topic is not None:
            session.covered_agenda_ids.add(on_topic.id)
            return BotAction(kind="ASK", agenda_item=on_topic)
        return BotAction(kind="ACKNOWLEDGE", text=f"Got it — noted: {snippet}.")

    def _offer_wrap(self, session) -> BotAction:
        """First time the rep is done -> offer the wrap ("does that cover it?"); once already
        in WRAP/CLOSED -> a brief terminal sign-off that asks nothing further. No loop."""
        session.wrap_offered = True
        if session.phase in (Phase.WRAP, Phase.CLOSED):
            session.phase = Phase.CLOSED
            return BotAction(kind="WRAP_UP", final=True)
        session.phase = Phase.WRAP
        return BotAction(kind="WRAP_UP", final=False)

    def _reserve_grounded(self, session: CallSession) -> None:
        """Reserve barrier/insight-grounded agenda items so they're SURFACED contextually,
        not asked cold. Guarded so we never reserve away every question."""
        if self._surfacer is None or not hasattr(self._surfacer, "facts") \
                or getattr(session, "speculative", False):  # store read -> skip in spec
            return
        facts = self._surfacer.facts(session)
        if not facts:
            return
        grounded = {it.id for it in session.agenda
                    if any(f in facts for f in it.source_facts)}
        if grounded and any(it.id not in grounded for it in session.agenda):
            session.covered_agenda_ids |= grounded

    def _identify_products(self, session, utt: str) -> list[str]:
        """Graph-resolved product names the rep just mentioned (drives agenda selection)."""
        if self._surfacer is not None and hasattr(self._surfacer, "mentioned_products"):
            try:
                return self._surfacer.mentioned_products(session, utt)
            except Exception:
                return []
        return []
