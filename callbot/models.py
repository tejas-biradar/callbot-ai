"""Pydantic v2 data models — the contract every component shares (§7)."""

from __future__ import annotations

import hashlib
import time
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field


def fact_id(text: str) -> str:
    """Stable, normalized id for a barrier/insight fact (shared raised-once key)."""
    return hashlib.blake2b(text.strip().lower().encode("utf-8"), digest_size=8).hexdigest()


class Sentiment(str, Enum):
    positive = "positive"
    neutral = "neutral"
    negative = "negative"
    mixed = "mixed"
    unknown = "unknown"


# ---- domain entities ----------------------------------------------------------


class Product(BaseModel):
    """A brand/product. Org metadata (division/disease_group) is optional."""

    id: str
    name: str
    aliases: list[str] = Field(default_factory=list)
    generic_name: str = ""
    division: str = ""  # Oncology | Immunology
    disease_group: str = ""  # Heme | Dermatology | Gastroenterology | ...
    # Predefined, product-specific follow-up questions the bot walks once this product is
    # confirmed for the visit (e.g. INLEXZO -> eligibility, barriers, insertion procedures).
    # FLAT fallback: used when the product has no query graph (below).
    followups: list[str] = Field(default_factory=list)
    # The domain team's stage-gated conversation TREES for this product, keyed by REP ROLE
    # (fixtures/jnj/query_graphs/*.json; each file declares its own product_id + roles). When
    # one matches the calling rep's role it REPLACES the flat list: the HCP's stage selects the
    # branch and the branch supplies this visit's open topics. See callbot/legacy/query_graph.py.
    # Different roles legitimately walk different trees for the SAME brand — an OS works the
    # promotional funnel, an OCE the procedure/workflow subtree.
    query_graphs: dict[str, dict] = Field(default_factory=dict)

    def graph_for_role(self, role: str) -> dict:
        """This product's tree for `role`; a "*" entry serves any role. {} when the brand has
        no tree for that role — the caller then walks the flat `followups`."""
        return self.query_graphs.get(role or "") or self.query_graphs.get("*") or {}


class Account(BaseModel):
    """An HCO / customer account (hospital, cancer center, clinic, IDN)."""

    id: str
    name: str
    account_type: str = ""  # Academic Medical Center | Community Oncology | ...
    division_focus: list[str] = Field(default_factory=list)  # Oncology / Immunology
    region_id: str = ""
    territory_id: str = ""
    city: str = ""
    state: str = ""
    # pharma-commercial account intelligence
    barriers: list[str] = Field(default_factory=list)  # access/formulary/payer barriers
    insights: list[str] = Field(default_factory=list)  # account-level insights/opportunities


class HCP(BaseModel):
    id: str
    name: str
    aliases: list[str] = Field(default_factory=list)
    specialty: str = ""
    tier: str = ""
    segment: str = ""
    territory_id: str = ""
    account_ids: list[str] = Field(default_factory=list)  # affiliations
    division: str = ""
    disease_groups: list[str] = Field(default_factory=list)


class Rep(BaseModel):
    id: str
    name: str
    territory_id: str = ""
    hcp_ids: list[str] = Field(default_factory=list)
    product_ids: list[str] = Field(default_factory=list)
    # ---- org / alignment (optional; for J&J-style field-force modelling) ----
    role: str = ""  # OS | IS | DM | RBD | NSD | MSL | FRM | OCE | KAM | ABS
    division: str = ""  # Oncology | Immunology
    disease_group: str = ""  # Heme | Dermatology | Gastroenterology
    sleeve: str = ""  # e.g. 250-OH
    therapeutic_area: str = ""
    manager_id: str = ""  # reports_to (hierarchy)
    region_id: str = ""
    district_id: str = ""
    account_ids: list[str] = Field(default_factory=list)  # aligned accounts
    can_promote: bool = True


class Commitment(BaseModel):
    id: str
    hcp_id: str
    text: str
    created_call_id: str = ""
    status: str = "open"  # open | closed
    due: Optional[str] = None


class Objection(BaseModel):
    id: str
    hcp_id: str
    text: str
    created_call_id: str = ""
    status: str = "open"  # open | addressed


class Sample(BaseModel):
    product_id: str
    qty: int = 0


class Interaction(BaseModel):
    """A logged call."""

    id: str
    hcp_id: str
    rep_id: str
    date: str = ""
    products_discussed: list[str] = Field(default_factory=list)
    samples: list[Sample] = Field(default_factory=list)
    key_points: str = ""
    objections: list[str] = Field(default_factory=list)
    commitments: list[str] = Field(default_factory=list)
    # Discrete free-form facts the rep volunteered that don't fit a slot — e.g. "one
    # eligible post-BCG patient", "requested an OCE anatomical-model demo", "insertion
    # scheduled next week". First-class so recall/summaries are complete.
    notes: list[str] = Field(default_factory=list)
    sentiment: Sentiment = Sentiment.unknown
    adverse_event_flag: bool = False
    raw_transcript: str = ""


class AgendaItem(BaseModel):
    id: str
    hcp_id: str
    target_slot: str
    phrased_question: str
    rationale: str = ""
    priority: float = 0.0
    source_facts: list[str] = Field(default_factory=list)
    cold_start: bool = False  # True if from a template (thin/no history)


# ---- slots --------------------------------------------------------------------

REQUIRED_SLOTS: list[str] = [
    "products_discussed",
    "samples",
    "key_points",
    "objections",
    "commitments_next_steps",
    "adverse_event_flag",
    "sentiment",
]

# Human/embedding-readable descriptions used by the Matcher.
SLOT_DESCRIPTIONS: dict[str, str] = {
    "products_discussed": "which products were discussed during the visit",
    "samples": "what samples were left and how many",
    "key_points": "the main points, topics, or takeaways from the visit",
    "objections": "concerns, pushback, or objections the HCP raised",
    "commitments_next_steps": "commitments, follow-ups, or next steps agreed",
    "adverse_event_flag": "any side effect or adverse event mentioned",
    "sentiment": "the overall tone or sentiment of the visit",
}


class SlotSchema(BaseModel):
    slots: dict[str, str] = Field(default_factory=lambda: dict(SLOT_DESCRIPTIONS))

    @classmethod
    def default(cls) -> "SlotSchema":
        return cls(slots=dict(SLOT_DESCRIPTIONS))


class SlotState(BaseModel):
    required: list[str] = Field(default_factory=lambda: list(REQUIRED_SLOTS))
    filled: dict[str, bool] = Field(default_factory=dict)
    values: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def fresh(cls) -> "SlotState":
        return cls(
            required=list(REQUIRED_SLOTS),
            filled={s: False for s in REQUIRED_SLOTS},
            values={},
        )

    def mark(self, slot: str, value: Any = True) -> None:
        self.filled[slot] = True
        self.values[slot] = value

    def all_required_filled(self) -> bool:
        return all(self.filled.get(s, False) for s in self.required)

    def open_slots(self) -> list[str]:
        return [s for s in self.required if not self.filled.get(s, False)]


# ---- conversation -------------------------------------------------------------


class Turn(BaseModel):
    speaker: str  # rep | bot
    text: str
    timestamp: float = Field(default_factory=time.time)


class ReasoningProposal(BaseModel):
    """A proposal from the in-call background reasoner (§4a, propose/dispose).

    Hints only — the fast path validates against current state and falls back to
    deterministic selection if a hint is stale/invalid.
    """

    surface: bool = False
    surface_fact: Optional[str] = None  # barrier/insight text to raise now
    next_item_id: Optional[str] = None  # agenda item id to ask next
    wrap: bool = False
    # Off-path coverage judgment: product-checklist topics the reasoner deems already covered
    # by the conversation (common sense, per-patient aware) -> pruned from the follow-up queue.
    covered_topics: list[str] = Field(default_factory=list)
    rationale: str = ""


class Phase:
    """Explicit conversation phase (state machine). The deterministic core routes by
    (phase, intent) — see dialogue_manager. Ordered: a call advances through these and
    never goes backward except WRAP->CAPTURE (rep adds more after we offered to wrap)."""

    GREETING = "greeting"    # bot has greeted / ready-check; nothing captured yet
    IDENTIFY = "identify"    # establishing WHO (HCP/account) and WHICH PRODUCT
    CAPTURE = "capture"      # main debrief — capturing facts, surfacing context
    WRAP = "wrap"            # wrap offered once ("does that cover it?"); awaiting confirm
    CLOSED = "closed"        # rep confirmed done — terminal sign-offs only

    ALL = (GREETING, IDENTIFY, CAPTURE, WRAP, CLOSED)


class CallSession(BaseModel):
    id: str
    hcp_id: str
    rep_id: str
    slot_state: SlotState = Field(default_factory=SlotState.fresh)
    agenda: list[AgendaItem] = Field(default_factory=list)
    covered_agenda_ids: set[str] = Field(default_factory=set)
    transcript: list[Turn] = Field(default_factory=list)
    phase: str = Phase.GREETING  # explicit conversation phase (see Phase)
    status: str = "active"  # active | wrapped | finalized (derived from phase)
    speculative: bool = False  # transient: this is a parallel speculative pass (no side effects)
    wrap_offered: bool = False  # wrap-up has been offered once (don't repeat it)
    raised_context_ids: set[str] = Field(default_factory=set)  # barriers/insights raised
    # WHO/WHAT established during IDENTIFY (graph-resolved); product drives agenda selection.
    hcp_confirmed: bool = False
    pending_product: str = ""            # product proposed, awaiting the rep's confirm
    identified_products: list[str] = Field(default_factory=list)
    # The debrief checklist for this call: cross-visit CONTINUITY items (last time's
    # commitments/objections) followed by the confirmed product's predefined topics. Each is
    # a rep<->HCP discussion topic the bot prompts the rep to debrief, then pops.
    followup_queue: list[str] = Field(default_factory=list)
    followups_loaded: bool = False       # queue has been populated (once, on product confirm)
    # ---- product query-graph position (when the product has a tree; see query_graph.py) ----
    qg_id: str = ""           # id of the active product query graph (lookup key, not the data)
    qg_stage: str = ""        # this HCP x product's funnel stage (persisted across visits)
    qg_node: str = ""         # node whose topic we are about to ask / just asked
    qg_asked: str = ""        # the node the bot's LAST question came from (gate answers apply here)
    qg_path: list[str] = Field(default_factory=list)  # nodes traversed this call (audit/forensics)
    qg_asks: dict[str, int] = Field(default_factory=dict)  # times each node was asked (re-ask bound)
    qg_skipped: list[str] = Field(default_factory=list)  # nodes moved past unanswered (audit)
    # One entry per recorded answer, newest last: {node, answer, stage_before}. Lets a
    # correction ("wait no, he hasn't decided") UNDO the answer it corrects and re-ask it.
    qg_history: list[dict] = Field(default_factory=list)
    # Answers the rep gave BEFORE the tree asked ({node: answer}). Applied, without asking,
    # when the walk reaches the node - a colleague does not re-ask what they were just told.
    qg_known: dict[str, str] = Field(default_factory=dict)
    # Signal-driven jumps taken this call: [{signal, from, to}] (audit). The pending one,
    # set by the classifier read and applied at the next ask, is `qg_signal`.
    qg_jumps: list[dict] = Field(default_factory=list)
    qg_signal: dict = Field(default_factory=dict)
    # IDENTIFY asked "was that Dr. X?" once - never loop on it.
    hcp_confirm_asked: bool = False
    # Transient, this turn only: what the classifier READ (intent, gate_answer, ...), for
    # diagnosis in exports. Never used for routing.
    last_read: dict = Field(default_factory=dict)
    # Transient, this turn only: [{node, answer}] recorded from qg_known without being asked.
    qg_volunteered_now: list[dict] = Field(default_factory=list)
    # Cross-visit CONTINUITY for a tree-driven product, in STATEMENT form ("last visit you
    # planned to chase the prior auth"). Woven into tree questions as context rather than asked
    # as separate turns — asking them ahead of the tree misaligned every later answer.
    continuity_context: list[str] = Field(default_factory=list)
    # Discrete free-form facts captured this call (patient, demo request, scheduled
    # procedure) — first-class so on-demand recall/summaries are COMPLETE.
    captured_notes: list[str] = Field(default_factory=list)
    # Utterances we DECLINED (off-domain). Kept so they are never fed back to the phraser
    # as captured content — declining something and then acknowledging it as logged is worse
    # than either alone: it tells the rep we did something we refused to do.
    declined_utterances: list[str] = Field(default_factory=list)
    proposal: Optional[ReasoningProposal] = None  # latest §4a background proposal
    rolling_interaction: Optional[Interaction] = None  # latest background rolling extraction


class TurnTelemetry(BaseModel):
    session_id: str
    turn_index: int
    top_match_score: float
    matched_slot: Optional[str] = None
    matched_agenda_id: Optional[str] = None
    novel_entities: list[str] = Field(default_factory=list)
    question_unanswered: bool = False
    latency_ms: float = 0.0  # fast-path turn latency (process_turn + phrase)


# ---- transient/value objects --------------------------------------------------


class MatchResult(BaseModel):
    top_score: float
    matched_slot: Optional[str] = None
    matched_agenda_id: Optional[str] = None


class ResolvedEntities(BaseModel):
    product_ids: list[str] = Field(default_factory=list)
    hcp_ids: list[str] = Field(default_factory=list)
    novel_entities: list[str] = Field(default_factory=list)


class BotAction(BaseModel):
    """The next move, chosen by the deterministic policy.

    `kind` is a small, CLOSED vocabulary of response *strategies* — NOT one entry per
    scenario. Nuance within a strategy is expressed through the modifier fields below
    (followup/category/recall), not by adding new kinds. The phraser has a DEFAULT
    catch-all, so any kind it doesn't explicitly template still yields a graceful reply —
    continuity never breaks even for an unforeseen situation.
    """

    # closed set: ASK | ACKNOWLEDGE | ACK_CONCERN | AE_ACK | SURFACE | DECLINE | WRAP_UP | RECAP
    # (anything else -> phraser's default catch-all)
    kind: str
    agenda_item: Optional[AgendaItem] = None
    text: Optional[str] = None
    # ---- modifiers: add nuance WITHOUT inventing a new kind ----
    followup: bool = False  # SURFACE of a fact captured FROM the conversation (E2)
    category: str = ""      # barrier category for category-aware phrasing (E3)
    recall: bool = False    # rep re-raised something ALREADY discussed -> show memory
    recall_text: str = ""   # the already-discussed item being recalled
    final: bool = False      # WRAP_UP terminal sign-off: close out, ask nothing further
    intro: bool = False      # ASK is the opener's identity question (who/account/location)
    node_id: str = ""        # query-graph node this ASK came from (so its answer can advance it)
    clarify: bool = False    # ASK is a re-orient after the rep was confused (plain restate)
    # A predefined product discussion-TOPIC (a question the rep would raise with the HCP) to
    # DEBRIEF — the phraser frames it as "did this come up / what did you capture?", never
    # quizzes the rep with the raw clinical question.
    topic: str = ""
    # The remaining OPEN checklist (hybrid coverage): the on-path phraser sees the whole open
    # pool + what's discussed and picks the next genuinely-open topic with common sense (skip
    # covered, re-ask per-patient). The deterministic core never decides coverage itself.
    topics_open: list[str] = Field(default_factory=list)
    discussed: str = ""   # compact "what's been captured so far" context for that judgment
    # A grounded account fact (§4a-proposed barrier/insight) to LEAD WITH while still asking
    # the question above — so the reasoner can enrich a turn instead of consuming one. Empty
    # when there is nothing worth weaving in.
    context_fact: str = ""
    # Answers recorded WITHOUT asking because the rep already gave them. Said back before the
    # question, so an answer the bot misheard is audible and the rep can correct it.
    confirmed: str = ""
    # The same say-back as a READY spoken line ("Got it — the script's in.") when the tree
    # defines the words. Prefixed to the phrased question by the API, so the question itself
    # can be the pre-phrased one (speculation) instead of a fresh phrasing call.
    confirmed_line: str = ""


# Closed set of per-turn dialogue intents — the comprehension layer's read of what the rep
# is DOING this turn. The deterministic core routes by (phase, intent). `provide_info` is the
# catch-all default so an unclassified turn is always captured, never dropped.
INTENTS: tuple[str, ...] = (
    "provide_info",   # giving visit content (a fact, product, sample, barrier, next-step)
    "affirm",         # content-free agreement / go-ahead ("yes", "sure", "let's start")
    "decline_more",   # nothing more to add ("no", "that's it", "nothing else")
    "end_call",       # wants to end now ("let's wrap up", "end the call")
    "question",       # asking the bot something (recall / "when is the procedure?")
    "confusion",      # doesn't follow / unclear ("I'm not sure I'm following you")
    "correction",     # correcting the bot ("I said wrap up, not products")
    "off_domain",     # non-pharma chit-chat (traffic/weather/lunch)
)


class TurnAnalysis(BaseModel):
    """Comprehension-based classification of one rep utterance (LLM, not regex)."""

    in_domain: bool = True  # is this about logging the pharma visit?
    adverse_event: bool = False  # a PATIENT experienced a side effect/event (not HCP opinion)
    objection: bool = False  # HCP objection OR an access/formulary/payer barrier
    fills: list[str] = Field(default_factory=list)  # slots this utterance fills
    # Closed-answer read of a GATE question: when the assistant's last line was a yes/no-style
    # gate ("any patient-level barriers?", "is the insertion scheduled?", "treatment ongoing?"),
    # this is the rep's answer. "" when the last line was not a gate or the reply doesn't answer
    # it. Costs nothing extra - it rides the classifier call that is already on the path.
    gate_answer: str = ""  # yes | no | ongoing | modified | discontinued | ""
    # True when the rep is REVISING or CONTRADICTING something THEY said earlier in the call
    # ("wait no, he hasn't decided", "hang on, the PA is still pending" after saying access was
    # sorted). A revision undoes the answer it corrects instead of answering the pending question.
    revises_earlier: bool = False
    # When revises_earlier: the rep's NEW answer to that earlier question, if the correction
    # states it ("wait no, he hasn't decided" -> "no"). "" when the correction doesn't say.
    revised_answer: str = ""
    # Answers to LATER tree questions the rep already gave ("there's a patient AND he's going
    # ahead"), as "node_id=answer | the rep's words that say it", chosen only from the upcoming
    # questions listed in the classifier context. Banked on the session and applied when the
    # walk reaches them - if the quoted evidence checks out (dialogue_manager.usable_ahead).
    ahead_answers: list[str] = Field(default_factory=list)
    # The rep's own words that answer the pending gate (evidence: the same words cannot also
    # be the answer to a later question).
    gate_quote: str = ""
    # A state change the rep plainly stated, from the closed set the tree defines for the
    # pending question's `transitions` ("patients_on_treatment"). The walk JUMPS to the
    # transition's target. "" when none.
    signal: str = ""
    # dialogue intent (closed set above) — what the rep is DOING this turn. Drives routing.
    intent: str = "provide_info"
    # discrete free-form facts stated this turn (patient, demo request, scheduled procedure)
    notes: list[str] = Field(default_factory=list)


class SurfacedContext(BaseModel):
    """An account barrier/insight surfaced because the rep mentioned a related entity."""

    id: str  # stable id (for the raised-once set)
    kind: str  # barrier | insight | followup
    text: str
    category: str = ""   # billing | prior_auth | formulary | copay | clinical | access
    node_id: str = ""    # graph node id (to clear needs_followup once raised)


class AEEvent(BaseModel):
    """A suspected adverse event routed to the safety queue (fail-open; §14)."""

    id: str
    hcp_id: str
    rep_id: str
    session_id: str
    text: str  # the utterance / transcript snippet that triggered it
    source: str  # fast_tripwire | writeback_llm | ...
    status: str = "suspected"  # always 'suspected' -> human triage decides
    timestamp: float = Field(default_factory=time.time)


class HCPContext(BaseModel):
    hcp: HCP
    interactions: list[Interaction] = Field(default_factory=list)
    open_commitments: list[Commitment] = Field(default_factory=list)
    open_objections: list[Objection] = Field(default_factory=list)
    products_discussed: list[str] = Field(default_factory=list)
    products_carried: list[str] = Field(default_factory=list)
    segment: str = ""
    # associated account context, pulled in via graph traversal (HCP -> account -> ...)
    accounts: list[Account] = Field(default_factory=list)
    account_barriers: list[str] = Field(default_factory=list)
    account_insights: list[str] = Field(default_factory=list)
    # structured barrier nodes (id, text, category, code, source, needs_followup, turn) —
    # richer than the flat strings above; powers category-aware follow-ups + freshness.
    account_barrier_nodes: list[dict] = Field(default_factory=list)


class RetrievedContext(BaseModel):
    hcp_context: HCPContext
    summaries: list[str] = Field(default_factory=list)


class WorkingSet(BaseModel):
    """One rep's working set, loaded/warmed into the in-memory graph (§19.4)."""

    rep: Rep
    hcps: list[HCP] = Field(default_factory=list)
    products: list[Product] = Field(default_factory=list)
    accounts: list[Account] = Field(default_factory=list)
    interactions: list[Interaction] = Field(default_factory=list)
    commitments: list[Commitment] = Field(default_factory=list)
    objections: list[Objection] = Field(default_factory=list)
    cached_agendas: dict[str, list[AgendaItem]] = Field(default_factory=dict)
