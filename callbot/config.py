"""Configuration — env-overridable via `.env` (pydantic-settings).

Model IDs and providers are NEVER hardcoded in logic; everything reads from here.
Defaults to the `mock` provider so the system runs fully offline with no keys.
"""

from __future__ import annotations

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


# Roles that are NOT on any latency path: agenda generation runs once before the call,
# write-back runs after it. They can afford the strongest configuration available. The in-call
# background lanes (incall/extract) are deliberately NOT here — they run DURING the call and
# have to finish inside the gap between turns.
# `memory` (the debrief core's reading of the conversation per question) is here too: it decides what the bot says next, it
# was only consistent with reasoning on, and its latency is hidden by starting it ahead of the turn (`debrief_hear_ahead`).
SLOW_ROLES: frozenset[str] = frozenset({"large", "writeback", "memory"})
# The roles ON the turn path: the synchronous classifier and user-facing phrasing.
HOT_ROLES: frozenset[str] = frozenset({"classifier", "small"})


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
    # OpenAI priority processing for the HOT roles only (classifier + phrasing): same model,
    # same outputs, lower and steadier latency at a higher per-token price. "" = standard.
    # Measured on this key: gpt-5.4-mini is served at "priority"; gpt-5.4-nano is not.
    openai_service_tier_hot: str = ""
    google_api_key: str = ""
    anthropic_api_key: str = ""

    # ---- pluggable OpenAI-protocol providers (client side: llm/openai_client.py) ----
    # Any vendor that speaks the OpenAI chat-completions protocol plugs in with a key +
    # base URL and NO code change; select it per role via *_PROVIDER (openai | azure |
    # minimax | openai_compat). One client class serves them all (see client_options_for).
    # MiniMax: M2.x models always think (returned inline as <think>...</think> unless
    # reasoning_split is on; the client strips it either way); only M3 can disable thinking.
    minimax_api_key: str = ""
    minimax_base_url: str = "https://api.minimax.io/v1"
    minimax_json_mode: bool = False  # send response_format=json_object (enable once verified)
    minimax_extra_body: dict = Field(default_factory=dict)  # e.g. {"reasoning_split": true}
    # Applied INSTEAD of the above for the off-path roles (agenda generation, end-of-call
    # write-back). Those have no latency budget, so this is where thinking belongs.
    minimax_extra_body_slow: dict = Field(default_factory=dict)
    # requests in flight to MiniMax, process-wide (0 = no limit). The subscription 'Token Plan' answers 429 to a burst.
    minimax_max_concurrency: int = 0
    # debrief core: how many upcoming questions get their memory reading started WHILE the reply is read (latency for
    # tokens). 0 on a rate-limited key - the extra calls would only queue behind the cap.
    debrief_hear_ahead: int = 2
    # debrief core: send one tiny request through each model client at start-up, so no rep pays connection set-up
    # (9-15 s per client, measured) on the first turn after a start
    debrief_warm_up: bool = True
    # debrief core: how old (days) a fact from an earlier call may be and still be SAID BACK. It stays on file either way;
    # this only governs speech, because 'last time you logged ...' about something months old is not continuity, it is noise.
    debrief_file_days: int = 120
    # debrief core: bring up barriers DOCUMENTED at the visited account (docs/ACCOUNT_BARRIERS.md). Off in code; .env turns it on.
    debrief_account_barriers: bool = False
    debrief_barrier_days: int = 180           # a barrier last confirmed longer ago than this is not said as a fact
    debrief_barriers_per_call: int = 1        # the tree has two slots; one per call until measured otherwise
    debrief_barrier_cooldown_days: int = 14   # after this rep said 'no update', not raised again for this long
    debrief_barrier_state: str = ".debrief_state/account_barriers.json"   # status + history per barrier, survives a restart
    debrief_barrier_position: str = "start"   # start = right after the identity is confirmed (domain request 2026-09-29); end = before the close
    debrief_detection_min_confidence: float = 0.8   # a detection-engine barrier nobody reviewed is spoken only at or above this
    # The business's compliance classifier (callbot/core/slm_guard.py): every question ADDED during a call is sent there with
    # the conversation so far, off the latency path; a question not cleared is never asked. Off = nothing is sent.
    slm_compliance_enabled: bool = False
    slm_compliance_url: str = ""
    debrief_max_followups: int = -1           # follow-up questions after the open question: -1 = the tree's budget, 0 = no limit
    # the PRE-CALL prep (callbot/precall/, endpoints /precalls): independent of DIALOGUE_CORE; off unless set in .env
    precall_enabled: bool = True              # PRECALL_ENABLED=false turns the /precalls route off
    precall_tree_path: str = "fixtures/jnj/precall/inlexzo_os_precall_tree.json"
    # where `python -m callbot.apps.api` listens. 127.0.0.1 keeps a laptop private; a container MUST use 0.0.0.0, or the
    # service is unreachable from outside it.
    api_host: str = "127.0.0.1"
    api_port: int = 8080
    # Browser origins allowed to call the API cross-origin (the dev UI runs on a different port, so
    # without this the browser blocks every response for lack of an Access-Control-Allow-Origin header).
    # Comma-separated; "*" allows any origin. Defaults cover the local dev UI. Override in .env (CORS_ALLOW_ORIGINS).
    cors_allow_origins: str = "http://localhost:3000,http://127.0.0.1:3000"
    # Azure OpenAI: *_MODEL_ID is the DEPLOYMENT name; auth = key + resource endpoint.
    azure_openai_api_key: str = ""
    azure_openai_endpoint: str = ""  # https://<resource>.openai.azure.com
    azure_openai_api_version: str = "2024-10-21"
    # Any other OpenAI-compatible endpoint (vLLM, Groq, Together, OpenRouter, ...).
    openai_compat_api_key: str = ""
    openai_compat_base_url: str = ""
    openai_compat_json_mode: bool = False
    openai_compat_extra_body: dict = Field(default_factory=dict)
    openai_compat_extra_body_slow: dict = Field(default_factory=dict)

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

    # ---- test support (NEVER enable in a deployed environment) ----
    # Exposes POST /test/reset so an API-level test run (apps/api_check) can put the store and
    # an HCP's query-graph stage back to a known state between scenarios. Unauthenticated and
    # state-mutating: off by default, and loopback-only even when on.
    test_endpoints_enabled: bool = False

    # Which dialogue core answers a call. `debrief` = the tree-walk core (callbot/postcall): ONE
    # domain-authored tree file, a visit record, the domain team's own question wordings.
    # `legacy` = the phase x intent manager with the query-graph cursor. Brands without a debrief
    # tree always use `legacy`.
    dialogue_core: str = "legacy"
    debrief_tree_path: str = "fixtures/jnj/postcall/inlexzo_os_tree.json"

    @field_validator("debrief_tree_path")
    @classmethod
    def _moved_tree(cls, v: str) -> str:
        """The post-call tree moved from fixtures/jnj/debrief/ to fixtures/jnj/postcall/ (2026-10-02): an old path still set
        in a .env or the OS environment is pointed at the new folder instead of failing at start-up."""
        old = (v or "").replace("\\", "/")
        if "fixtures/jnj/debrief/" in old:
            return old.replace("fixtures/jnj/debrief/", "fixtures/jnj/postcall/")
        return v
    # A DEMO PACK (callbot/demo/): the same engine on a fictional product, switched on by this one line. The pack sets its
    # own trees, data and barrier-state file, OVERRIDING the paths above; unset = the real product, nothing changes.
    demo_pack: str = ""

    @model_validator(mode="after")
    def _apply_demo_pack(self):
        if (self.demo_pack or "").strip():
            from callbot.demo import settings_for
            for key, value in settings_for(self.demo_pack.strip().lower()).items():
                setattr(self, key, value)
        return self

    debrief_richness: int = 0            # 0 = the tree's default; 1 essentials .. 3 full debrief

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
    # debrief core: the model that reads the CONVERSATION per question (what was already said, what is still missing).
    # Unset = the CLASSIFIER model. Size it on evidence (`apps/hear_eval`): the fast reader flipped PART/ALL on the same input.
    memory_provider: str = ""
    memory_model_id: str = ""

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

    def cors_origin_list(self) -> list[str]:
        """Allowed browser origins for CORS. '*' (any token) means allow all origins."""
        items = [o.strip() for o in self.cors_allow_origins.split(",") if o.strip()]
        return ["*"] if "*" in items else items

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
        if role == "memory":
            return self.memory_provider or self.classifier_provider or self.small_provider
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
        if role == "memory":
            return self.memory_model_id or self.classifier_model_id or self.small_model_id
        raise ValueError(f"unknown role: {role}")

    def api_key_for(self, provider: str) -> str:
        return {
            "openai": self.openai_api_key,
            "azure": self.azure_openai_api_key,
            "minimax": self.minimax_api_key,
            "openai_compat": self.openai_compat_api_key,
            "google": self.google_api_key,
            "anthropic": self.anthropic_api_key,
            "mock": "",
        }.get(provider, "")

    def client_options_for(self, provider: str, role: str = "") -> dict:
        """Client-side options for the OpenAI-protocol providers (base URL / Azure auth /
        JSON-mode support / vendor-specific request fields). Empty for everything else, so
        the factory can pass it through unconditionally.

        `role` selects the vendor request fields: the OFF-PATH roles (see SLOW_ROLES) take
        `*_EXTRA_BODY_SLOW` when set, so reasoning can be enabled for the end-of-call
        write-back while the hot path keeps it disabled for speed."""
        p = provider.lower()
        slow = role in SLOW_ROLES
        if p == "minimax":
            extra = (self.minimax_extra_body_slow if slow and self.minimax_extra_body_slow
                     else self.minimax_extra_body)
            return {"base_url": self.minimax_base_url, "json_mode": self.minimax_json_mode,
                    "extra_body": dict(extra), "max_concurrency": self.minimax_max_concurrency}
        if p == "openai":
            tier = self.openai_service_tier_hot if role in HOT_ROLES else ""
            return {"extra_body": {"service_tier": tier}} if tier else {}
        if p == "azure":
            return {"azure": {"endpoint": self.azure_openai_endpoint,
                              "api_version": self.azure_openai_api_version}}
        if p == "openai_compat":
            extra = (self.openai_compat_extra_body_slow
                     if slow and self.openai_compat_extra_body_slow
                     else self.openai_compat_extra_body)
            return {"base_url": self.openai_compat_base_url,
                    "json_mode": self.openai_compat_json_mode,
                    "extra_body": dict(extra)}
        return {}


def load_settings() -> Settings:
    return Settings()
