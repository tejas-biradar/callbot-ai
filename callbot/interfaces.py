"""Abstract interfaces (ABCs) — every component is pluggable behind one of these.

No component imports a concrete sibling; all collaboration is via these types
(dependency inversion, §18). Implementations live in their own modules and
register themselves (callbot.registry).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Iterator, Optional

from callbot.models import (
    AEEvent,
    AgendaItem,
    BotAction,
    CallSession,
    HCP,
    HCPContext,
    Interaction,
    MatchResult,
    Objection,
    Commitment,
    Product,
    ReasoningProposal,
    ResolvedEntities,
    RetrievedContext,
    SlotSchema,
    SurfacedContext,
    TurnAnalysis,
    TurnTelemetry,
    WorkingSet,
)


# ---- LLM ----------------------------------------------------------------------


class LLMClient(ABC):
    """One client == one model bound to one role. Portable across providers.

    `complete` returns plain text when `response_model` is None; otherwise it
    returns a validated instance of `response_model` (JSON-only contract,
    retry-once-then-fail per §5).
    """

    @abstractmethod
    def complete(
        self,
        system: str,
        messages: list[dict[str, str]],
        response_model: Optional[type] = None,
    ) -> Any: ...

    def stream(self, system: str, messages: list[dict[str, str]]) -> "Iterator[str]":
        """Yield text chunks as they arrive (lower time-to-first-token).

        Default is non-streaming (one chunk == the full completion); real
        providers override this with a true streaming API.
        """
        yield self.complete(system, messages)

    @property
    @abstractmethod
    def model_id(self) -> str: ...


# ---- matching / resolution ----------------------------------------------------


class Matcher(ABC):
    @abstractmethod
    def match(
        self, utterance: str, slot_schema: SlotSchema, agenda: list[AgendaItem]
    ) -> MatchResult: ...


class Resolver(ABC):
    @abstractmethod
    def resolve_mentions(
        self, raw_mentions: list[str], products: list[Product], people: list[HCP]
    ) -> ResolvedEntities: ...


# ---- graph store / retrieval / persistence ------------------------------------


class GraphStore(ABC):
    """The hub: in-memory working set + cached agenda (§8.1, §19)."""

    @abstractmethod
    def hydrate(self, working_set: WorkingSet) -> None: ...

    @abstractmethod
    def get_hcp_context(self, hcp_id: str) -> HCPContext: ...

    @abstractmethod
    def add_interaction(self, interaction: Interaction) -> None: ...

    @abstractmethod
    def open_commitment(self, commitment: Commitment) -> None: ...

    @abstractmethod
    def close_commitment(self, commitment_id: str) -> None: ...

    @abstractmethod
    def add_objection(self, objection: Objection) -> None: ...

    @abstractmethod
    def address_objection(self, objection_id: str) -> None: ...

    @abstractmethod
    def products(self) -> list[Product]: ...

    @abstractmethod
    def hcps_for_rep(self, rep_id: str) -> list[HCP]: ...

    @abstractmethod
    def get_cached_agenda(self, hcp_id: str) -> list[AgendaItem]: ...

    @abstractmethod
    def set_cached_agenda(self, hcp_id: str, items: list[AgendaItem]) -> None: ...


class StorePersistence(ABC):
    @abstractmethod
    def snapshot(self, path: str) -> None: ...

    @abstractmethod
    def load(self, path: str) -> None: ...


class GraphRetriever(ABC):
    @abstractmethod
    def retrieve(self, hcp_id: str, intent: Optional[str] = None) -> RetrievedContext: ...


class UnknownRepError(LookupError):
    """No such rep in the source of record. Raised rather than substituting another rep: a call
    started (and logged) under the wrong rep is a data-integrity failure, not a fallback."""

    def __init__(self, rep_id: str) -> None:
        super().__init__(f"unknown rep '{rep_id}'")
        self.rep_id = rep_id


class WorkingSetLoader(ABC):
    @abstractmethod
    def load_working_set(self, rep_id: str) -> WorkingSet:
        """The rep's working set. Raises UnknownRepError for a rep that does not exist."""


# ---- dialogue (fast path) -----------------------------------------------------


class TurnClassifier(ABC):
    """Comprehension classification of a rep utterance (LLM). Replaces brittle
    regex tagging as the PRIMARY signal; regex remains a fail-open backstop."""

    @abstractmethod
    def classify(self, utterance: str, recent: str = "") -> TurnAnalysis: ...


class SelectionPolicy(ABC):
    """Pick the next BotAction. No LLM reasoning — lookups/ranking only (§8.4)."""

    @abstractmethod
    def select(self, session: CallSession) -> BotAction: ...


class Phraser(ABC):
    @abstractmethod
    def phrase(self, action: BotAction, hcp_context: HCPContext) -> str: ...


class ContextSurfacer(ABC):
    """Surfaces a relevant, not-yet-raised account barrier/insight when the rep
    mentions a related entity (graph-triggered; no LLM). Returns None otherwise."""

    @abstractmethod
    def surface(self, session: CallSession, utterance: str) -> Optional[SurfacedContext]: ...


# ---- slow path ----------------------------------------------------------------


class AgendaGenerator(ABC):
    @abstractmethod
    def generate(self, hcp_context: HCPContext) -> list[AgendaItem]: ...


class InCallReasoner(ABC):
    """In-call background reasoner (§4a). Runs off the turn-loop (hidden behind
    speech latency) and PROPOSES the next move; the fast path disposes."""

    @abstractmethod
    def propose(self, session: CallSession, hcp_context: HCPContext) -> ReasoningProposal: ...


class Extractor(ABC):
    @abstractmethod
    def extract(
        self, transcript: str, hcp_id: str, rep_id: str, slot_schema: SlotSchema
    ) -> Interaction: ...


# ---- compliance ---------------------------------------------------------------


class ComplianceEngine(ABC):
    @abstractmethod
    def detect_adverse_event(self, text: str) -> bool: ...

    @abstractmethod
    def guard_output(self, text: str) -> str: ...


class AESink(ABC):
    """Routing hook for suspected adverse events (fail-open, guaranteed delivery)."""

    @abstractmethod
    def route(self, event: AEEvent) -> None: ...


# ---- downstream integration ---------------------------------------------------


class DownstreamSink(ABC):
    """Emits the authoritative end-of-call structured record to an external system
    of record — CRM, data warehouse, or EAI/iPaaS landing (§3 "data out").

    Best-effort and fail-open by contract: a sink error MUST NOT fail the call.
    Implementations are integration-specific (one per target) and selected by
    config; the engine stays decoupled from any particular CRM/warehouse.
    """

    @abstractmethod
    def emit(self, interaction: Interaction) -> None: ...


# ---- voice --------------------------------------------------------------------


class ASR(ABC):
    @abstractmethod
    def listen(self) -> str: ...


class TTS(ABC):
    @abstractmethod
    def speak(self, text: str) -> None: ...


# ---- telemetry ----------------------------------------------------------------


class TelemetrySink(ABC):
    @abstractmethod
    def record_turn(self, telemetry: TurnTelemetry) -> None: ...

    @abstractmethod
    def report(self) -> dict[str, Any]: ...
