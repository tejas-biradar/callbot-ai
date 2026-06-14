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
from callbot.registry import register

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
        convo = [f"{'rep' if t.speaker == 'rep' else 'bot'}: {t.text}"
                 for t in session.transcript[-12:] if t.text]
        if convo and convo[-1].startswith("rep:"):
            convo = convo[:-1]
        if convo:
            parts.append("conversation so far -> " + " | ".join(convo))
        return " || ".join(parts) if parts else "(nothing captured yet)"

    def process_turn(self, session: CallSession, rep_utterance: str,
                     speculative: bool = False) -> BotAction:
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
        analysis = self._classify(session, rep_utterance, slot_tags, speculative=speculative)
        intent = analysis.intent or "provide_info"
        ae = analysis.adverse_event

        # First-class capture: discrete free-form facts the rep volunteered (eligible
        # patient, demo request, scheduled procedure) are banked on the session so recall
        # and the end-of-call summary are COMPLETE — independent of the slot machinery.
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
            action: BotAction = BotAction(kind="AE_ACK", text=rep_utterance)
        elif not analysis.in_domain or intent == "off_domain":
            action = BotAction(kind="DECLINE", text=rep_utterance)
        else:
            action = self._route(session, intent, rep_utterance, slot_tags, match_result)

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
                  speculative: bool = False) -> TurnAnalysis:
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
        analysis = self._classifier.classify(utt, recent)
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
               slot_tags: dict, match_result: MatchResult) -> BotAction:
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
            return self._h_wrap(session, intent, utt, slot_tags, match_result)
        if phase == Phase.CLOSED:
            return self._h_closed(session, intent, utt, slot_tags, match_result)
        return self._h_capture(session, intent, utt, slot_tags, match_result)  # CAPTURE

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
            return self._offer_wrap(session)
        if intent == "affirm" and not session.hcp_confirmed:
            return BotAction(kind="ASK", intro=True)  # go-ahead -> ask who + account FIRST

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

    def _products_for_hcp(self, session) -> list:
        if getattr(session, "speculative", False):  # store read -> skip on a speculative pass
            return []
        if self._surfacer is not None and hasattr(self._surfacer, "products_for_hcp"):
            try:
                return self._surfacer.products_for_hcp(session)
            except Exception:
                return []
        return []

    def _load_followups(self, session, product_name: str) -> None:
        """Populate the debrief checklist ONCE: cross-visit continuity first (last time's
        commitments/objections), then this product's predefined topics."""
        if session.followups_loaded:
            return
        queue: list[str] = []
        if self._surfacer is not None and hasattr(self._surfacer, "continuity_followups"):
            try:
                queue += self._surfacer.continuity_followups(session)
            except Exception:
                pass
        for p in self._products_for_hcp(session):
            if p.get("name") == product_name:
                queue += list(p.get("followups", []) or [])
                break
        session.followup_queue = queue
        session.followups_loaded = True

    def _next_followup(self, session):
        """Lead with the next debrief topic. HYBRID coverage: we pop ONE topic (guarantees
        the checklist drains — progress, no loop), but hand the phraser the WHOLE open pool +
        what's been discussed so it picks the next genuinely-open topic with common sense
        (skip covered, re-ask per-patient). The deterministic core never decides coverage."""
        if not session.followup_queue:
            return None
        pool = list(session.followup_queue)         # full open checklist for the on-path judge
        lead = session.followup_queue.pop(0)
        return BotAction(kind="ASK", topic=lead, topics_open=pool,
                         discussed=self._discussed_so_far(session))

    def _prune_covered(self, session, covered) -> None:
        """Remove checklist topics the §4a reasoner echoed as covered (verbatim substring
        match against the checklist). The judgment is the model's; this just applies it."""
        cov = [c.strip().lower() for c in covered if c and c.strip()]
        if not cov:
            return
        def is_covered(topic: str) -> bool:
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
        reps = [t.text for t in session.transcript if t.speaker == "rep"][-6:]
        if reps:
            parts.append("rep said: " + " | ".join(reps))
        return " || ".join(parts)

    def _h_capture(self, session, intent, utt, slot_tags, match_result) -> BotAction:
        if intent == "question":
            return BotAction(kind="RECAP", text=self._build_recap(session))
        if intent in ("decline_more", "end_call"):
            return self._offer_wrap(session)
        if intent == "confusion":
            return BotAction(kind="ASK", clarify=True)
        if intent == "correction":
            snippet = utt.strip().rstrip(".")
            return BotAction(kind="ACKNOWLEDGE", text=f"Got it — {snippet}.")
        if intent == "affirm":
            # keep the debrief moving — ask the next topic if any, else acknowledge.
            return self._next_followup(session) or BotAction(kind="ACKNOWLEDGE", text="Got it.")
        return self._capture_action(session, utt, slot_tags, match_result)  # provide_info

    def _h_wrap(self, session, intent, utt, slot_tags, match_result) -> BotAction:
        if intent == "question":
            return BotAction(kind="RECAP", text=self._build_recap(session))
        if intent in ("provide_info", "correction"):
            session.phase = Phase.CAPTURE  # rep added more after we offered to wrap
            return self._capture_action(session, utt, slot_tags, match_result)
        if intent == "confusion":
            return BotAction(kind="ASK", clarify=True)
        return self._offer_wrap(session)  # affirm / decline_more / end_call -> terminal close

    def _h_closed(self, session, intent, utt, slot_tags, match_result) -> BotAction:
        if intent == "question":
            return BotAction(kind="RECAP", text=self._build_recap(session))
        if intent in ("provide_info", "correction"):
            session.phase = Phase.CAPTURE  # genuinely new content -> re-open capture
            return self._capture_action(session, utt, slot_tags, match_result)
        session.wrap_offered = True  # affirm / decline_more / end_call / confusion -> sign-off
        return BotAction(kind="WRAP_UP", final=True)

    # ---- shared capture + wrap helpers ----

    def _capture_action(self, session, utt, slot_tags, match_result) -> BotAction:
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
        # Fresh entity-triggered surface — suppressed on a concern turn (engaging THAT
        # concern beats pivoting to an unrelated account note). Skipped on a SPECULATIVE pass
        # because surface() mutates the shared store (mark_followups_done) — a speculative
        # pass must be side-effect-free; if the real route surfaces, they simply won't match
        # and we re-phrase.
        if not concern and self._surfacer is not None and not getattr(session, "speculative", False):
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
        if prop is not None:
            return prop
        if concern:
            return BotAction(kind="ACK_CONCERN", text=utt)
        nxt = self._next_followup(session)  # walk the continuity + product debrief checklist
        if nxt is not None:
            return nxt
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
