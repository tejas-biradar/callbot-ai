"""CallSession lifecycle — start_call (fast) and end_call (slow writeback) (§10).

The per-rep in-memory graph is served by the GraphWarmer (§19.8): start_call gets
an already-hot store when the rep was pre-warmed, or transparently lazy-warms as
the resiliency floor. handle_turn/end_call resolve the same hot store by rep_id.
"""

from __future__ import annotations

import uuid

import uuid as _uuid
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Optional

from callbot.interfaces import (
    AESink,
    AgendaGenerator,
    ComplianceEngine,
    DownstreamSink,
    Extractor,
    InCallReasoner,
    Phraser,
    Resolver,
    TelemetrySink,
)
from callbot.models import (
    AEEvent,
    CallSession,
    Commitment,
    HCP,
    HCPContext,
    Interaction,
    Objection,
    Sentiment,
    SlotSchema,
    SlotState,
    Turn,
    fact_id,
)
from callbot.warming import GraphWarmer


import re as _re

# A turn is enriched as an account barrier only when it names a *specific* access /
# medication issue (not generic "coverage" chat) — keeps the graph signal clean.
_ISSUE_TRIGGER = _re.compile(
    r"\b(j-?codes?|j\d{4}|ndc|billing|reimburs\w*|claims?|denials?|units?|"
    r"acquisition cost|340b|prior[\s-]?auth\w*|step[\s-]?therapy|pre[\s-]?cert\w*|"
    r"formular\w+|p\s*&\s*t|co-?pay\w*|out-of-pocket|patient assistance)\b",
    _re.IGNORECASE,
)


# A forward COMMITMENT/next-step ("I'll send the dossier next week", "we'll follow up") — a
# thing the REP will do. It is NOT a barrier even when it mentions an access keyword
# (prior-auth/formulary); it belongs in the commitment store, not the barrier nodes.
_COMMIT_TRIGGER = _re.compile(
    r"\b(i'?ll|i will|we'?ll|we will|i'?m going to|we're going to|let me|i can)\s+\w*\s*"
    r"(send|share|follow[\s-]?up|bring|get|set up|arrange|schedule|email|deliver|drop|"
    r"prepare|pull together|loop in|connect|circle back)\b",
    _re.IGNORECASE,
)


def transcript_without_declined(session) -> list:
    """The transcript minus off-domain turns the bot DECLINED, and the decline replies.

    Anything built from the transcript — the rolling extraction, the end-of-call write-back,
    the recap — must not treat declined chatter as visit content (defect E: "parking at the
    office is a hassle" came back in the recap as logged)."""
    declined = set(getattr(session, "declined_utterances", []) or [])
    if not declined:
        return list(session.transcript)
    out, skip_reply = [], False
    for t in session.transcript:
        if t.speaker == "rep" and t.text in declined:
            skip_reply = True
            continue
        if skip_reply and t.speaker == "bot":
            skip_reply = False
            continue
        skip_reply = False
        out.append(t)
    return out


def transcript_text_for_extraction(session) -> str:
    return "\n".join(f"{t.speaker.upper()}: {t.text}" for t in transcript_without_declined(session))


def enrich_from_utterance(store, hcp_id: str, utterance: str, *,
                          turn: Optional[int] = None, session_id: str = "") -> Optional[str]:
    """Real-time enrichment FROM the rep's words (§E1). A forward COMMITMENT is opened as a
    commitment (a next-step), NOT a barrier — even if it names prior-auth/formulary. Otherwise,
    a specific access/medication issue becomes an in-call account barrier. Self-gating +
    idempotent. Returns the new BARRIER node id, or None (commitment / already known / not an issue)."""
    text = (utterance or "").strip().rstrip(".")
    if not text:
        return None
    if _COMMIT_TRIGGER.search(text):
        try:
            store.open_commitment(Commitment(id=f"c_{fact_id(text)}", hcp_id=hcp_id,
                                             text=text, created_call_id=session_id))
        except Exception:
            pass
        return None  # it's a next-step, not a barrier
    if not _ISSUE_TRIGGER.search(text):
        return None
    try:
        account_id = store.account_for_hcp(hcp_id)
        if not account_id:
            return None
        return store.add_barrier(account_id, text, source="in_call", turn=turn)
    except Exception:
        return None


def enrich_store_from_interaction(store, hcp_id: str, it: Interaction, *,
                                  turn: Optional[int] = None, session_id: str = "") -> list[str]:
    """Write freshly-extracted facts into the LIVE graph (real-time enrichment, §E1).

    - access/medication issues (the extractor's `objections`) become account **barrier**
      nodes, categorized (billing / prior_auth / formulary / copay / clinical / access);
    - commitments are opened (dedup by content id).

    Idempotent + monotonic: re-extraction every N turns never duplicates a node. Returns
    the node ids of barriers that were *newly* added this call — the agent's follow-up
    candidates (E2). Anything already in the graph is silently skipped (no-repeat).
    """
    new_barrier_ids: list[str] = []
    try:
        account_id = store.account_for_hcp(hcp_id)
    except Exception:
        account_id = None
    if account_id:
        for text in (getattr(it, "objections", None) or []):
            try:
                nid = store.add_barrier(account_id, text, source="in_call", turn=turn)
            except Exception:
                nid = None
            if nid:
                new_barrier_ids.append(nid)
    for text in (getattr(it, "commitments", None) or []):
        try:
            store.open_commitment(Commitment(id=f"c_{fact_id(text)}", hcp_id=hcp_id,
                                             text=text, created_call_id=session_id))
        except Exception:
            pass
    return new_barrier_ids


def apply_rolling_interaction(session: CallSession, it: Interaction) -> None:
    """Merge an authoritative (rolling) extraction into slot_state + covered agenda.

    Monotonic: only ever marks slots filled / items covered, never the reverse, so a
    slightly-stale background result can't undo newer fast-path state. Shared by the
    live session manager and the QA suite so both refresh the agenda thread identically.
    """
    marks: dict[str, object] = {}
    if it.products_discussed:
        marks["products_discussed"] = it.products_discussed
    if it.samples:
        marks["samples"] = it.samples
    if it.key_points:
        marks["key_points"] = it.key_points
    if it.objections:
        marks["objections"] = it.objections
    if it.commitments:
        marks["commitments_next_steps"] = it.commitments
    if it.adverse_event_flag:
        marks["adverse_event_flag"] = True
    if it.sentiment != Sentiment.unknown:
        marks["sentiment"] = it.sentiment
    for slot, value in marks.items():
        session.slot_state.mark(slot, value)
    for item in session.agenda:
        if session.slot_state.filled.get(item.target_slot, False):
            session.covered_agenda_ids.add(item.id)


class CallSessionManager:
    """Manages the full lifecycle of a call session (§10).

    start_call   — fast: get hot store from warmer, load/warm agenda, return session.
    handle_turn  — fast path: one rep utterance → one bot phrase.
    end_call     — slow writeback: extract, enrich, regenerate agenda, snapshot.
    """

    def __init__(
        self,
        warmer: GraphWarmer,
        dialogue_manager,  # DialogueManager (duck-typed)
        phraser: Phraser,
        agenda_generator: AgendaGenerator,
        extractor: Extractor,
        resolver: Resolver,
        compliance: ComplianceEngine,
        telemetry: TelemetrySink,
        settings,
        ae_sink: AESink | None = None,
        reasoner: Optional[InCallReasoner] = None,
        writeback_extractor: Optional[Extractor] = None,
        downstream_sink: Optional[DownstreamSink] = None,
    ) -> None:
        self._warmer = warmer
        self._dm = dialogue_manager
        self._phraser = phraser
        self._agenda_generator = agenda_generator
        self._extractor = extractor                       # fast; in-call rolling extraction
        # Final post-call write-back (not latency-constrained); defaults to the fast one.
        self._writeback_extractor = writeback_extractor or extractor
        self._resolver = resolver
        self._compliance = compliance
        self._telemetry = telemetry
        self._settings = settings
        self._ae_sink = ae_sink
        # Downstream system-of-record sink (CRM/warehouse/iPaaS). Best-effort.
        self._downstream = downstream_sink
        # §4a in-call background reasoning (optional). When absent, the fast path
        # is purely deterministic (zero overhead).
        self._reasoner = reasoner
        # Rolling background extraction (off the latency path) keeps the agenda/thread
        # authoritative during the call. Shares the background executor with §4a.
        self._rolling_on = bool(getattr(settings, "rolling_extraction_enabled", False))
        self._executor: Optional[ThreadPoolExecutor] = (
            ThreadPoolExecutor(max_workers=2)
            if (reasoner is not None or self._rolling_on) else None
        )
        self._futures: dict[str, Future] = {}          # §4a proposal futures
        self._extract_futures: dict[str, Future] = {}  # rolling extraction futures
        self._extract_at: dict[str, int] = {}          # rep-turn count last scheduled at

    # ------------------------------------------------------------------
    # start_call — fast path
    # ------------------------------------------------------------------

    def start_call(self, rep_id: str, hcp_id: str) -> CallSession:
        """Serve the rep's hot graph (lazy-warm if cold), warm agenda, return session."""
        store, retriever, _was_hot = self._warmer.get(rep_id)

        # Load cached agenda; cold-start if empty
        agenda = store.get_cached_agenda(hcp_id)
        if not agenda:
            retrieved = retriever.retrieve(hcp_id)
            agenda = self._agenda_generator.generate(retrieved.hcp_context)
            store.set_cached_agenda(hcp_id, agenda)

        session = CallSession(
            id=str(uuid.uuid4()),
            hcp_id=hcp_id,
            rep_id=rep_id,
            slot_state=SlotState.fresh(),
            agenda=agenda,
            covered_agenda_ids=set(),
            transcript=[],
            status="active",
        )
        # Bot initiates the call: greet first (GREETING -> IDENTIFY), so the opening line is
        # the bot's. Phrased instantly via the passthrough phraser (no LLM on this path).
        if hasattr(self._dm, "open_call"):
            try:
                action = self._dm.open_call(session)
                hcp_context = store.get_hcp_context(hcp_id)
                greeting = self._phraser.phrase(action, hcp_context)
                if greeting:
                    session.transcript.append(Turn(speaker="bot", text=greeting))
            except Exception:
                pass
        return session

    # ------------------------------------------------------------------
    # handle_turn — fast path
    # ------------------------------------------------------------------

    def handle_turn(self, session: CallSession, rep_utterance: str) -> str:
        """Process one rep utterance and return the next bot phrase."""
        store, _retriever, _ = self._warmer.get(session.rep_id)

        # §4a consume: attach the background proposal computed during the gap
        # since the last turn (anytime; if not ready, we proceed without it).
        self._consume_proposal(session)
        # Rolling-extraction consume: fold any completed background extraction into
        # slot_state + covered agenda BEFORE selecting this turn's action, so the
        # agenda thread reflects the authoritative log. Non-blocking.
        self._consume_rolling_extraction(session)

        session.transcript.append(Turn(speaker="rep", text=rep_utterance))

        action = self._dm.process_turn(session, rep_utterance)

        try:
            hcp_context: HCPContext = store.get_hcp_context(session.hcp_id)
        except Exception:
            hcp_context = HCPContext(hcp=HCP(id=session.hcp_id, name="Unknown"))

        text = self._phraser.phrase(action, hcp_context)
        session.transcript.append(Turn(speaker="bot", text=text))

        # Fail-open AE routing: route on the precise AE_ACK, OR if the regex backstop
        # detects an AE the classifier missed (recall for the safety record). Don't
        # double-route the same turn.
        if self._ae_sink is not None:
            if action.kind == "AE_ACK":
                self._route_ae(session, rep_utterance, source="fast_tripwire")
            elif self._compliance.detect_adverse_event(rep_utterance):
                self._route_ae(session, rep_utterance, source="regex_backstop")

        if action.kind == "WRAP_UP":
            session.status = "wrapped"

        # Real-time graph enrichment (§E1): if the rep named a specific access/medication
        # issue this turn, write it into the graph so the next turn can follow up on it.
        # Skip recall/recap turns (asking ABOUT prior facts, not raising a new one).
        try:
            if action.kind != "RECAP" and not action.recall:
                rep_turns = sum(1 for t in session.transcript if t.speaker == "rep")
                enrich_from_utterance(store, session.hcp_id, rep_utterance, turn=rep_turns,
                                      session_id=session.id)
        except Exception:
            pass

        # §4a propose: kick off background reasoning for the NEXT turn (hidden
        # behind the rep's next speech). Snapshot so it can't race main mutations.
        self._schedule_proposal(session, hcp_context)
        # Rolling-extraction schedule: every N rep-turns, re-extract the structured
        # log from the transcript-so-far in the background (off the latency path).
        self._schedule_rolling_extraction(session)
        return text

    # ---- §4a background reasoning helpers --------------------------------

    def _consume_proposal(self, session: CallSession) -> None:
        if self._reasoner is None:
            return
        fut = self._futures.pop(session.id, None)
        if fut is not None and fut.done():
            try:
                session.proposal = fut.result()
            except Exception:
                session.proposal = None

    def _schedule_proposal(self, session: CallSession, hcp_context: HCPContext) -> None:
        if self._reasoner is None or self._executor is None:
            return
        snapshot = session.model_copy(deep=True)
        self._futures[session.id] = self._executor.submit(
            self._safe_propose, snapshot, hcp_context
        )

    def _safe_propose(self, snapshot: CallSession, hcp_context: HCPContext):
        try:
            return self._reasoner.propose(snapshot, hcp_context)
        except Exception:
            return None

    # ---- rolling background extraction helpers (off the latency path) ----

    def _consume_rolling_extraction(self, session: CallSession) -> None:
        """Fold a completed background extraction into the session (non-blocking)."""
        fut = self._extract_futures.get(session.id)
        if fut is None or not fut.done():
            return
        self._extract_futures.pop(session.id, None)
        try:
            interaction = fut.result()
        except Exception:
            interaction = None
        if interaction is not None:
            session.rolling_interaction = interaction
            self._apply_rolling_interaction(session, interaction)
            # Live graph enrichment (§E1): write the freshly-extracted access/medication
            # issues + commitments into the rep's graph so the NEXT turn can act on them.
            try:
                store, _r, _ = self._warmer.get(session.rep_id)
                rep_turns = sum(1 for t in session.transcript if t.speaker == "rep")
                enrich_store_from_interaction(store, session.hcp_id, interaction,
                                              turn=rep_turns, session_id=session.id)
            except Exception:
                pass

    def _schedule_rolling_extraction(self, session: CallSession) -> None:
        """Every N rep-turns, kick off a background re-extraction of the transcript."""
        if self._executor is None or not self._rolling_on or self._extractor is None:
            return
        n = max(1, int(getattr(self._settings, "rolling_extraction_every_n", 3)))
        rep_turns = sum(1 for t in session.transcript if t.speaker == "rep")
        if rep_turns == 0 or rep_turns % n != 0:
            return
        if session.id in self._extract_futures:            # one already in flight
            return
        if self._extract_at.get(session.id) == rep_turns:  # already scheduled here
            return
        self._extract_at[session.id] = rep_turns
        transcript_text = transcript_text_for_extraction(session)
        self._extract_futures[session.id] = self._executor.submit(
            self._safe_extract, transcript_text, session.hcp_id, session.rep_id
        )

    def _safe_extract(self, transcript_text: str, hcp_id: str, rep_id: str):
        try:
            return self._extractor.extract(
                transcript_text, hcp_id, rep_id, SlotSchema.default()
            )
        except Exception:
            return None

    def _apply_rolling_interaction(self, session: CallSession, it: Interaction) -> None:
        """Refresh slot_state + covered agenda from a rolling extraction (shared impl)."""
        apply_rolling_interaction(session, it)

    def _route_ae(self, session: CallSession, text: str, source: str) -> None:
        try:
            self._ae_sink.route(AEEvent(
                id=str(_uuid.uuid4()),
                hcp_id=session.hcp_id,
                rep_id=session.rep_id,
                session_id=session.id,
                text=text,
                source=source,
            ))
        except Exception:
            # Never let routing failure break the call; a real sink uses a DLQ.
            pass

    # ------------------------------------------------------------------
    # end_call — slow path / writeback (§10)
    # ------------------------------------------------------------------

    def end_call(self, session: CallSession) -> Interaction:
        """Post-call writeback: extract → enrich store → regenerate agenda → snapshot."""
        store, _retriever, _ = self._warmer.get(session.rep_id)
        hcp_id = session.hcp_id
        rep_id = session.rep_id

        transcript_text = transcript_text_for_extraction(session)

        interaction: Interaction = self._writeback_extractor.extract(
            transcript_text, hcp_id, rep_id, SlotSchema.default()
        )

        # The fail-open detector reads what the REP said - every rep line, declined ones too
        # (safety never depends on a routing decision) - but not the bot. Scanning the bot's own
        # lines flagged calls with no side effect in them: a clarification had offered "(like
        # side effects, cost, or trouble getting meds)" (stress round 2, 2 false safety reports).
        rep_text = "\n".join(t.text for t in session.transcript if t.speaker == "rep")
        interaction.adverse_event_flag = (
            interaction.adverse_event_flag
            or self._compliance.detect_adverse_event(rep_text)
        )
        # Fail-open: the slow path independently routes any suspected AE, catching
        # subtle ones the fast keyword tripwire missed. Defense-in-depth (§14).
        if interaction.adverse_event_flag and self._ae_sink is not None:
            self._route_ae(session, transcript_text, source="writeback_llm")

        try:
            products_in_store = store.products()
            hcps_for_rep = store.hcps_for_rep(rep_id)
            if interaction.products_discussed:
                resolved = self._resolver.resolve_mentions(
                    interaction.products_discussed, products_in_store, hcps_for_rep
                )
                if resolved.product_ids:
                    interaction.products_discussed = resolved.product_ids
        except Exception:
            pass

        store.add_interaction(interaction)

        for commitment_text in interaction.commitments:
            try:
                store.open_commitment(
                    Commitment(
                        id=str(uuid.uuid4()),
                        hcp_id=hcp_id,
                        text=commitment_text,
                        created_call_id=session.id,
                    )
                )
            except Exception:
                pass

        for objection_text in interaction.objections:
            try:
                store.add_objection(
                    Objection(
                        id=str(uuid.uuid4()),
                        hcp_id=hcp_id,
                        text=objection_text,
                        created_call_id=session.id,
                    )
                )
            except Exception:
                pass

        try:
            new_agenda = self._agenda_generator.generate(store.get_hcp_context(hcp_id))
            store.set_cached_agenda(hcp_id, new_agenda)
        except Exception:
            pass

        try:
            snapshot_path = getattr(self._settings, "snapshot_path", "callbot_snapshot.json")
            if hasattr(store, "snapshot"):
                store.snapshot(snapshot_path)
        except Exception:
            pass

        # Emit the authoritative end-of-call record downstream (CRM/warehouse/iPaaS).
        # Best-effort + fail-open: a sink error must never fail the call.
        if self._downstream is not None:
            try:
                self._downstream.emit(interaction)
            except Exception:
                pass

        self._futures.pop(session.id, None)          # drop any pending §4a future
        self._extract_futures.pop(session.id, None)  # drop any pending rolling extract
        self._extract_at.pop(session.id, None)
        session.status = "finalized"
        return interaction
