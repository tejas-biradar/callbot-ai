"""LLM factory — builds provider clients and wraps them in ValidatingLLM.

The JSON-only + validate + retry-once-then-fail contract (§5) lives here so
provider clients stay thin and only need to return raw text.
"""

from __future__ import annotations

import json
import re
import typing
from typing import Any, Optional

from callbot.interfaces import LLMClient
from callbot.llm.mock_client import MockLLMClient


# ---------------------------------------------------------------------------
# JSON extraction helper
# ---------------------------------------------------------------------------

_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


def _extract_json(text: str) -> Any:
    """Extract the first JSON object or array from text.

    Tolerates markdown code fences and surrounding prose.
    Picks whichever of { or [ appears first in the text.
    """
    # Try code fence first
    fence_match = _FENCE_RE.search(text)
    if fence_match:
        text = fence_match.group(1).strip()

    # Find the FIRST occurrence of { or [
    obj_idx = text.find("{")
    arr_idx = text.find("[")

    if obj_idx == -1 and arr_idx == -1:
        # Last resort: try the whole text
        return json.loads(text.strip())

    # Pick whichever starts first (ignoring -1 as "not found")
    if obj_idx == -1:
        candidates = [("[", "]", arr_idx)]
    elif arr_idx == -1:
        candidates = [("{", "}", obj_idx)]
    elif arr_idx < obj_idx:
        candidates = [("[", "]", arr_idx), ("{", "}", obj_idx)]
    else:
        candidates = [("{", "}", obj_idx), ("[", "]", arr_idx)]

    for start_char, end_char, idx in candidates:
        depth = 0
        for i, ch in enumerate(text[idx:], start=idx):
            if ch == start_char:
                depth += 1
            elif ch == end_char:
                depth -= 1
                if depth == 0:
                    fragment = text[idx: i + 1]
                    try:
                        return json.loads(fragment)
                    except json.JSONDecodeError:
                        break  # try next candidate

    # Last resort: try the whole text
    return json.loads(text.strip())


def _validate_into(data: Any, response_model: type) -> Any:
    """Validate raw data (dict, list, or JSON string) into response_model.

    Supports `list[SomeModel]` generic aliases as well as plain Pydantic
    BaseModel subclasses.
    """
    origin = getattr(response_model, "__origin__", None)

    if isinstance(data, str):
        data = _extract_json(data)

    if origin is list:
        args = getattr(response_model, "__args__", ())
        item_cls = args[0] if args else None
        if not isinstance(data, list):
            raise ValueError(f"Expected a JSON array, got {type(data).__name__}")
        if item_cls is not None:
            return [
                item_cls.model_validate(item) if isinstance(item, dict) else item
                for item in data
            ]
        return data
    else:
        if isinstance(data, dict):
            return response_model.model_validate(data)
        return data


# ---------------------------------------------------------------------------
# ValidatingLLM
# ---------------------------------------------------------------------------


class ValidatingLLM(LLMClient):
    """Wraps any text-returning LLMClient and adds the JSON-only contract.

    When response_model is given:
      1. Call inner.complete() → raw text.
      2. Extract + validate JSON into response_model.
      3. On failure, retry ONCE with a corrective instruction.
      4. If still failing, raise.
    """

    def __init__(self, inner: LLMClient) -> None:
        self._inner = inner

    @property
    def model_id(self) -> str:
        return self._inner.model_id

    def stream(self, system: str, messages: list[dict[str, str]]):
        """Delegate to the inner client's real streaming (text only, no validation)."""
        return self._inner.stream(system, messages)

    def complete(
        self,
        system: str,
        messages: list[dict[str, str]],
        response_model: Optional[type] = None,
    ) -> Any:
        if response_model is None:
            return self._inner.complete(system, messages, response_model=None)

        # First attempt
        raw = self._inner.complete(system, messages, response_model=response_model)
        first_err_str: str = ""
        try:
            return _validate_into(raw, response_model)
        except Exception as exc:
            first_err_str = str(exc)  # save before exc binding is deleted

        # Retry with a corrective instruction
        retry_messages = list(messages) + [
            {"role": "assistant", "content": str(raw)},
            {
                "role": "user",
                "content": (
                    "Your previous response could not be parsed as valid JSON "
                    f"matching the required schema. Error: {first_err_str}. "
                    "Please respond with ONLY valid JSON, no prose, no code fences."
                ),
            },
        ]
        raw2 = self._inner.complete(system, retry_messages, response_model=response_model)
        try:
            return _validate_into(raw2, response_model)
        except Exception as second_err:
            raise ValueError(
                f"LLM response could not be validated after retry. "
                f"First error: {first_err_str}. Second error: {second_err}. "
                f"Last raw response: {raw2!r}"
            ) from second_err


# ---------------------------------------------------------------------------
# Factory functions
# ---------------------------------------------------------------------------


_OPENAI_PROTOCOL = ("openai", "azure", "minimax", "openai_compat")
_MINIMAX_BASE_URL = "https://api.minimax.io/v1"


def build_llm_client(
    provider: str,
    model_id: str,
    api_key: str,
    timeout_ms: int = 30000,
    max_retries: int = 1,
    client_options: Optional[dict] = None,
) -> LLMClient:
    """Build and return an LLMClient for the given provider.

    Real providers are wrapped in ValidatingLLM (JSON-only contract).
    MockLLMClient handles validation internally and is returned as-is.

    Every OpenAI-protocol provider (openai / azure / minimax / openai_compat) shares ONE
    client class and differs only by `client_options` (base_url, azure auth, json_mode,
    extra_body) - see Settings.client_options_for. Adding a vendor is config, not code.
    """
    provider = provider.lower()
    opts = dict(client_options or {})

    if provider == "mock":
        return MockLLMClient(model_id=model_id)

    if provider in _OPENAI_PROTOCOL:
        from callbot.llm.openai_client import OpenAIClient
        if provider == "minimax":
            opts.setdefault("base_url", _MINIMAX_BASE_URL)
            opts.setdefault("json_mode", False)
        elif provider == "openai_compat":
            if not opts.get("base_url"):
                raise ValueError("provider 'openai_compat' needs OPENAI_COMPAT_BASE_URL")
            opts.setdefault("json_mode", False)
        elif provider == "azure":
            if not (opts.get("azure") or {}).get("endpoint"):
                raise ValueError("provider 'azure' needs AZURE_OPENAI_ENDPOINT "
                                 "(and *_MODEL_ID set to the deployment name)")
        inner = OpenAIClient(
            model_id=model_id,
            api_key=api_key,
            timeout_ms=timeout_ms,
            max_retries=max_retries,
            **opts,
        )
        return ValidatingLLM(inner)

    if provider == "google":
        from callbot.llm.google_client import GoogleClient
        inner = GoogleClient(
            model_id=model_id,
            api_key=api_key,
            timeout_ms=timeout_ms,
            max_retries=max_retries,
        )
        return ValidatingLLM(inner)

    if provider == "anthropic":
        from callbot.llm.anthropic_client import AnthropicClient
        inner = AnthropicClient(
            model_id=model_id,
            api_key=api_key,
            timeout_ms=timeout_ms,
            max_retries=max_retries,
        )
        return ValidatingLLM(inner)

    raise ValueError(
        f"Unknown provider {provider!r}. "
        "Supported: 'openai', 'azure', 'minimax', 'openai_compat', 'google', 'anthropic', 'mock'."
    )


def build_llm_from_settings(settings: Any, role: str) -> LLMClient:
    """Build an LLMClient using Settings for the given role ('large'|'small'|'incall'...)."""
    provider = settings.provider_for(role)
    model_id = settings.model_for(role)
    api_key = settings.api_key_for(provider)
    opts_fn = getattr(settings, "client_options_for", None)
    try:
        client_options = opts_fn(provider, role) if callable(opts_fn) else {}
    except TypeError:            # a Settings stub without the role parameter
        client_options = opts_fn(provider) if callable(opts_fn) else {}
    timeout_ms = settings.llm_timeout_ms
    # On-path roles (the synchronous classifier + user-facing phrasing) must fail FAST on a
    # stalled connection so the turn falls back to the instant deterministic phraser instead
    # of freezing the UI. Slow background/oneshot roles (agenda/writeback on gpt-5) keep the
    # full budget. (This is a per-read stall timeout for streaming, not a total cap.)
    if role in ("classifier", "small"):
        timeout_ms = min(timeout_ms, 12000)
    max_retries = settings.llm_max_retries
    return build_llm_client(
        provider=provider,
        model_id=model_id,
        api_key=api_key,
        timeout_ms=timeout_ms,
        max_retries=max_retries,
        client_options=client_options,
    )
