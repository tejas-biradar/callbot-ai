"""Configuration — env-overridable via `.env` (pydantic-settings).

Model IDs and providers are NEVER hardcoded in logic; everything reads from here.
Defaults to the `mock` provider so the system runs fully offline with no keys.
"""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", case_sensitive=False
    )

    # ---- LARGE model (slow path): agenda generation, extraction ----
    large_provider: str = "mock"  # openai | google | anthropic | mock
    large_model_id: str = "gpt-5"

    # ---- SMALL model (fast path): real-time phrasing ----
    small_provider: str = "mock"  # google | openai | anthropic | mock
    small_model_id: str = "gemini-2.0-flash-lite"

    # ---- CLASSIFIER model (fast path): per-turn comprehension classification ----
    # Falls back to the small model if unset. Classification is a structured JSON
    # judgment (backstopped by regex), so a cheaper/faster model than the phrasing
    # model is fine here even though it runs every turn.
    classifier_provider: str = ""
    classifier_model_id: str = ""

    # ---- EXTRACTOR model: rolling (in-call) extraction + default writeback ----
    # Falls back to the large model if unset. Used by the in-call rolling extraction
    # lane, so it must be FAST (it runs in the background every N turns).
    extractor_provider: str = ""
    extractor_model_id: str = ""

    # ---- WRITEBACK model: the final end-of-call structured commit ----
    # NOT latency-constrained (post-call), so it can use the strongest model for max
    # fidelity. Falls back to the EXTRACTOR role (then LARGE) if unset.
    writeback_provider: str = ""
    writeback_model_id: str = ""

    # ---- provider API keys (env only; never committed) ----
    openai_api_key: str = ""
    google_api_key: str = ""
    anthropic_api_key: str = ""

    # ---- LLM call behaviour ----
    llm_timeout_ms: int = 30000
    llm_max_retries: int = 1

    # ---- matching / resolution ----
    matcher_impl: str = "lexical"  # lexical | embedding
    match_threshold: float = 0.35
    resolve_threshold: float = 80.0  # rapidfuzz 0-100
    embedding_model: str = "all-MiniLM-L6-v2"

    # ---- component implementations (registry names; container resolves via the
    # plugin registry, not hardcoded classes). Each maps to an @register("<name>",
    # Interface). Swap an implementation by editing .env — no code change. ----
    resolver_impl: str = "rapidfuzz"
    compliance_impl: str = "rules_llm"
    telemetry_impl: str = "memory"  # memory | otel (needs the `otel` extra)
    ae_sink_impl: str = "log"
    # Downstream system-of-record for the end-of-call record (CRM/warehouse/iPaaS).
    downstream_sink_impl: str = "null"  # null | jsonl
    downstream_sink_path: str = "callbot_downstream.jsonl"  # used by the jsonl sink
    agenda_generator_impl: str = "llm"  # llm | template
    extractor_impl: str = "llm"
    phraser_impl: str = "passthrough"   # passthrough | llm
    classifier_impl: str = "llm"        # llm | noop
    surfacer_impl: str = "graph"
    policy_impl: str = "priority_uncovered"
    retriever_impl: str = "deterministic"
    reasoner_impl: str = "llm"          # llm | noop (only used when incall enabled)

    # ---- dialogue ----
    divergence_handling: str = "defer"  # inline | defer

    # ---- rolling extraction (§10): background, every N turns, OFF the latency path ----
    # Keeps slot_state / the agenda thread authoritative DURING the call by extracting
    # the structured log incrementally in the background (the structured extractor is
    # more accurate than the fast per-turn tagging). Never blocks a turn. Uses the
    # EXTRACTOR model role. Default off; consumed opportunistically like §4a.
    rolling_extraction_enabled: bool = False
    rolling_extraction_every_n: int = 3

    # ---- store / data ----
    snapshot_path: str = "callbot_snapshot.json"
    # Durable backend for the per-rep graph. The in-memory `networkx` graph always
    # serves the hot read path; for `postgres`/`sqlite` the SAME graph is also
    # write-through persisted to SQL (system-of-record + a SQL-queryable node/edge
    # projection). See `sql_store.SqlGraphStore`.
    graph_backend: str = "networkx"  # networkx | postgres | sqlite
    # DSN for the SQL backends. Postgres: "postgresql://user:pass@host:5432/callbot".
    # SQLite: a file path, or ":memory:". Ignored when graph_backend == networkx.
    db_dsn: str = ""
    working_set_loader: str = "seed"
    fixtures_dir: str = "fixtures"

    # ---- in-call background reasoning (§4a; opportunistic) ----
    incall_reasoning_enabled: bool = False
    incall_provider: str = ""
    incall_model_id: str = ""

    # ---- hot-load / warming (§19.8) ----
    warm_strategy: str = "eager"  # eager | scheduled | lazy
    warm_on_startup: bool = True
    warm_reps: str = "rep1"  # comma-separated rep ids to warm on this node
    max_hot_reps: int = 64
    hot_set_ttl_seconds: float = 0.0  # 0 = no TTL eviction
    node_id: int = 0  # affinity routing: which node this process is
    num_nodes: int = 1  # affinity routing: total nodes

    def warm_rep_list(self) -> list[str]:
        return [r.strip() for r in self.warm_reps.split(",") if r.strip()]

    def provider_for(self, role: str) -> str:
        """Return provider name for role: 'large' | 'small' | 'incall'."""
        if role == "large":
            return self.large_provider
        if role == "small":
            return self.small_provider
        if role == "incall":
            return self.incall_provider or self.large_provider
        if role == "extract":
            return self.extractor_provider or self.large_provider
        if role == "classifier":
            return self.classifier_provider or self.small_provider
        if role == "writeback":
            return self.writeback_provider or self.extractor_provider or self.large_provider
        raise ValueError(f"unknown role: {role}")

    def model_for(self, role: str) -> str:
        if role == "large":
            return self.large_model_id
        if role == "small":
            return self.small_model_id
        if role == "incall":
            return self.incall_model_id or self.large_model_id
        if role == "extract":
            return self.extractor_model_id or self.large_model_id
        if role == "classifier":
            return self.classifier_model_id or self.small_model_id
        if role == "writeback":
            return self.writeback_model_id or self.extractor_model_id or self.large_model_id
        raise ValueError(f"unknown role: {role}")

    def api_key_for(self, provider: str) -> str:
        return {
            "openai": self.openai_api_key,
            "google": self.google_api_key,
            "anthropic": self.anthropic_api_key,
            "mock": "",
        }.get(provider, "")


def load_settings() -> Settings:
    return Settings()
