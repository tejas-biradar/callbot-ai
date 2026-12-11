"""Composition root (§18.2): the ONE place that turns config into wired objects.

`build_system(settings)` resolves each configured implementation **from the plugin
registry** (`registry.get(Interface, name)`) and assembles the object graph. The
container names no concrete component class directly — every swappable seam is a
registry name in `Settings` (e.g. `matcher_impl`, `phraser_impl`, `graph_backend`),
so changing an implementation is a `.env` edit, not a code change.

Dependency injection is explicit: `_construct` resolves the class by name, then
passes only the constructor parameters it actually declares from a per-interface
dependency pool. Apps call this once; tests call it with a test config (all-mock).
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Any, Callable, Optional

from callbot import registry

# Import implementation modules for their @register side effects ONLY — the
# container resolves classes by name from the registry, not via these symbols.
import callbot.ae_sink as _ae_sink_mod  # noqa: F401
import callbot.legacy.agenda_generator as _agenda_mod  # noqa: F401
import callbot.compliance as _compliance_mod  # noqa: F401
import callbot.legacy.downstream as _downstream_mod  # noqa: F401
import callbot.legacy.extractor as _extractor_mod  # noqa: F401
import callbot.legacy.graph_retriever as _retriever_mod  # noqa: F401
import callbot.legacy.incall_reasoner as _reasoner_mod  # noqa: F401
import callbot.legacy.matcher as _matcher_mod  # noqa: F401
import callbot.legacy.phraser as _phraser_mod  # noqa: F401
import callbot.legacy.resolver as _resolver_mod  # noqa: F401
import callbot.store as _store_mod  # noqa: F401
import callbot.legacy.surfacer as _surfacer_mod  # noqa: F401
import callbot.telemetry as _telemetry_mod  # noqa: F401
import callbot.telemetry_otel as _telemetry_otel_mod  # noqa: F401
import callbot.legacy.turn_classifier as _classifier_mod  # noqa: F401
from callbot.data import loader as _loader_mod  # noqa: F401 — registers "seed"
from callbot.config import Settings, load_settings
from callbot.legacy.agenda_generator import TemplateAgendaGenerator
from callbot.legacy.dialogue_manager import DialogueManager  # core wiring (not a registry seam)
from callbot.interfaces import (
    AESink,
    AgendaGenerator,
    ComplianceEngine,
    ContextSurfacer,
    DownstreamSink,
    Extractor,
    GraphRetriever,
    GraphStore,
    InCallReasoner,
    LLMClient,
    Matcher,
    Phraser,
    Resolver,
    SelectionPolicy,
    TelemetrySink,
    TurnClassifier,
    WorkingSetLoader,
)
from callbot.llm.factory import build_llm_from_settings
from callbot.legacy.session import CallSessionManager
from callbot.store import NetworkxGraphStore
from callbot.warming import AffinityRouter, GraphWarmer


@dataclass
class System:
    settings: Settings
    warmer: GraphWarmer
    ae_sink: object
    store: GraphStore  # representative (default rep) store, for convenience
    retriever: GraphRetriever
    resolver: Resolver
    matcher: Matcher
    compliance: ComplianceEngine
    telemetry: TelemetrySink
    phraser: Phraser
    dialogue_manager: DialogueManager
    session_manager: CallSessionManager
    agenda_generator: AgendaGenerator
    extractor: Extractor
    working_set_loader: WorkingSetLoader
    small_llm: LLMClient
    large_llm: LLMClient


def _construct(interface: type, name: str, pool: dict[str, Any]) -> Any:
    """Resolve `name` for `interface` from the registry and construct it.

    Injects only the constructor parameters the chosen class actually declares
    (pulled from `pool`), so heterogeneous implementations of the same interface
    (e.g. a lexical matcher needing `threshold` vs. an embedding matcher needing
    `model_name` too) wire from one call site without per-impl branching.
    """
    cls = registry.get(interface, name)
    try:
        params = inspect.signature(cls.__init__).parameters
    except (TypeError, ValueError):  # object.__init__ on some builds
        params = {}
    kwargs = {k: v for k, v in pool.items() if k in params}
    return cls(**kwargs)


def _ensure_loader_registered(name: str) -> None:
    """Import the loader module that registers `name` (jnj is import-on-demand)."""
    if name == "jnj":
        from callbot.data import jnj  # noqa: F401 — registers "jnj"


def _store_factory(settings: Settings) -> Callable[[], GraphStore]:
    """Resolve the configured durable backend into a zero-arg store factory.

    `networkx` is the default in-memory store. `postgres`/`sqlite` keep the same
    in-memory serving graph but write-through to SQL (see `sql_store`). The SQL
    backends need a DSN, so they're wired here rather than via the zero-arg
    registry lookup; any other registered GraphStore resolves by name.
    """
    backend = (settings.graph_backend or "networkx").lower()
    if backend == "networkx":
        return NetworkxGraphStore
    if backend in ("postgres", "sqlite"):
        from callbot.sql_store import SqlGraphStore  # lazy: psycopg is an optional dep

        dsn = settings.db_dsn
        return lambda: SqlGraphStore(dsn, dialect=backend)
    return registry.get(GraphStore, backend)


def build_system(
    settings: Settings | None = None,
    *,
    llm_wrapper: Optional[Callable[[str, LLMClient], LLMClient]] = None,
) -> System:
    settings = settings or load_settings()

    # Optional decorator applied to every role's LLM client (e.g. the demo UI's tracer).
    # Default None => clients are used as-is (production / tests unchanged).
    def _llm(role: str) -> LLMClient:
        client = build_llm_from_settings(settings, role)
        return llm_wrapper(role, client) if llm_wrapper is not None else client

    # --- LLM clients (portable; provider/model from .env) ---
    large_llm = _llm("large")
    small_llm = _llm("small")
    extractor_llm = _llm("extract")  # fast writeback model
    # Per-turn comprehension classifier — its own role so it can run a cheaper/faster
    # model (e.g. nano) than the user-facing phrasing model (e.g. mini). Falls back to
    # the small model when CLASSIFIER_* is unset.
    classifier_llm = _llm("classifier")

    # --- data tier (all resolved by registry name from Settings) ---
    resolver = _construct(Resolver, settings.resolver_impl,
                          {"threshold": settings.resolve_threshold})
    matcher = _construct(Matcher, settings.matcher_impl,
                         {"threshold": settings.match_threshold,
                          "model_name": settings.embedding_model})
    _ensure_loader_registered(settings.working_set_loader)
    working_set_loader = _construct(WorkingSetLoader, settings.working_set_loader,
                                    {"fixtures_dir": settings.fixtures_dir})

    # --- hot-load / warming (§19.8): per-rep in-memory graphs, served hot ---
    store_factory = _store_factory(settings)
    retriever_factory = registry.get(GraphRetriever, settings.retriever_impl)
    warmer = GraphWarmer(
        loader=working_set_loader,
        store_factory=store_factory,
        retriever_factory=retriever_factory,
        max_hot_reps=settings.max_hot_reps,
        ttl_seconds=settings.hot_set_ttl_seconds,
    )
    router = AffinityRouter(settings.num_nodes)
    assigned = router.assigned_reps(settings.warm_rep_list(), settings.node_id)
    if settings.warm_on_startup and settings.warm_strategy in ("eager", "scheduled"):
        warmer.warm_all(assigned)

    # representative store/retriever (default rep) for convenience/back-compat
    rep0 = assigned[0] if assigned else (settings.warm_rep_list() or [None])[0]
    if rep0 is not None and warmer.is_hot(rep0):
        store, retriever, _ = warmer.get(rep0)
    else:
        store = store_factory()
        retriever = retriever_factory(store)

    # --- compliance: rules-only on the hot path (no per-turn LLM call) ---
    compliance = _construct(ComplianceEngine, settings.compliance_impl, {})

    # --- telemetry + adverse-event sink (fail-open safety queue) ---
    telemetry = _construct(TelemetrySink, settings.telemetry_impl, {})
    ae_sink = _construct(AESink, settings.ae_sink_impl, {})
    # Downstream system-of-record sink for the end-of-call record (best-effort).
    downstream_sink = _construct(DownstreamSink, settings.downstream_sink_impl,
                                 {"path": settings.downstream_sink_path})

    # --- slow path ---
    agenda_generator = _construct(
        AgendaGenerator, settings.agenda_generator_impl,
        {"llm": large_llm, "fallback": TemplateAgendaGenerator()},
    )
    extractor = _construct(Extractor, settings.extractor_impl, {"llm": extractor_llm})
    # Final end-of-call write-back is post-call (not latency-constrained), so it gets its
    # own role and can run the strongest model. Falls back to the EXTRACT extractor.
    writeback_extractor = _construct(Extractor, settings.extractor_impl,
                                     {"llm": _llm("writeback")})

    # --- §4a in-call background reasoning (opt-in; off => deterministic) ---
    reasoner = (
        _construct(InCallReasoner, settings.reasoner_impl, {"llm": _llm("incall")})
        if settings.incall_reasoning_enabled
        else None
    )

    # --- fast path: pre-phrased agenda => PassthroughPhraser is instant (§8.5) ---
    phraser = _construct(Phraser, settings.phraser_impl,
                         {"compliance": compliance, "llm": small_llm})
    policy = _construct(SelectionPolicy, settings.policy_impl, {})
    surfacer = _construct(ContextSurfacer, settings.surfacer_impl, {"warmer": warmer})
    # Comprehension turn-classifier (LLM PRIMARY — it yields the routing intent). Always
    # wired: with a real model it's the live classifier; with the mock provider it returns a
    # deterministic TurnAnalysis so the offline path is intent-driven (no routing regex).
    classifier = _construct(TurnClassifier, settings.classifier_impl, {"llm": classifier_llm})
    dialogue_manager = DialogueManager(
        matcher, policy, compliance, telemetry, settings,
        surfacer=surfacer, classifier=classifier,
    )

    session_manager = CallSessionManager(
        warmer=warmer,
        dialogue_manager=dialogue_manager,
        phraser=phraser,
        agenda_generator=agenda_generator,
        extractor=extractor,
        writeback_extractor=writeback_extractor,
        resolver=resolver,
        compliance=compliance,
        telemetry=telemetry,
        settings=settings,
        ae_sink=ae_sink,
        reasoner=reasoner,
        downstream_sink=downstream_sink,
    )

    return System(
        settings=settings,
        warmer=warmer,
        ae_sink=ae_sink,
        store=store,
        retriever=retriever,
        resolver=resolver,
        matcher=matcher,
        compliance=compliance,
        telemetry=telemetry,
        phraser=phraser,
        dialogue_manager=dialogue_manager,
        session_manager=session_manager,
        agenda_generator=agenda_generator,
        extractor=extractor,
        working_set_loader=working_set_loader,
        small_llm=small_llm,
        large_llm=large_llm,
    )


def describe(system: System) -> dict[str, Any]:
    s = system.settings
    return {
        "large": f"{s.large_provider}:{s.large_model_id}",
        "small": f"{s.small_provider}:{s.small_model_id}",
        "classifier": f"{s.provider_for('classifier')}:{s.model_for('classifier')}",
        "matcher": s.matcher_impl,
    }
