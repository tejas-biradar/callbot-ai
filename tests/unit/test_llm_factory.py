"""Unit tests for ValidatingLLM and build_llm_client factory."""

from __future__ import annotations

import json
from typing import Any, Optional
from unittest.mock import MagicMock

import pytest
from pydantic import BaseModel

from callbot.interfaces import LLMClient
from callbot.llm.factory import ValidatingLLM, build_llm_client, _extract_json


# ---------------------------------------------------------------------------
# A tiny Pydantic model for test validation
# ---------------------------------------------------------------------------


class Widget(BaseModel):
    name: str
    value: int


# ---------------------------------------------------------------------------
# Fake inner client helpers
# ---------------------------------------------------------------------------


class _FakeTextClient(LLMClient):
    """Returns a preset raw text string."""

    def __init__(self, responses: list[str], model: str = "fake") -> None:
        self._responses = list(responses)
        self._call_count = 0
        self._model = model

    @property
    def model_id(self) -> str:
        return self._model

    def complete(
        self,
        system: str,
        messages: list[dict[str, str]],
        response_model: Optional[type] = None,
    ) -> Any:
        resp = self._responses[min(self._call_count, len(self._responses) - 1)]
        self._call_count += 1
        return resp


# ---------------------------------------------------------------------------
# _extract_json tests
# ---------------------------------------------------------------------------


class TestExtractJson:
    def test_plain_json_object(self):
        raw = '{"name": "foo", "value": 42}'
        assert _extract_json(raw) == {"name": "foo", "value": 42}

    def test_plain_json_array(self):
        raw = '[{"name": "foo", "value": 1}]'
        result = _extract_json(raw)
        assert isinstance(result, list)
        assert result[0]["name"] == "foo"

    def test_prose_wrapped_object(self):
        raw = 'Here is the result: {"name": "bar", "value": 99} — enjoy!'
        assert _extract_json(raw) == {"name": "bar", "value": 99}

    def test_fenced_json(self):
        raw = '```json\n{"name": "baz", "value": 7}\n```'
        assert _extract_json(raw) == {"name": "baz", "value": 7}

    def test_fenced_without_lang_tag(self):
        raw = '```\n{"name": "qux", "value": 3}\n```'
        assert _extract_json(raw) == {"name": "qux", "value": 3}

    def test_array_in_prose(self):
        raw = 'Result: [{"name": "a", "value": 1}, {"name": "b", "value": 2}]'
        result = _extract_json(raw)
        assert len(result) == 2


# ---------------------------------------------------------------------------
# ValidatingLLM — happy path
# ---------------------------------------------------------------------------


class TestValidatingLLM:
    def test_plain_text_passthrough(self):
        inner = _FakeTextClient(["hello world"])
        vlm = ValidatingLLM(inner)
        result = vlm.complete("sys", [{"role": "user", "content": "hi"}])
        assert result == "hello world"

    def test_model_id_delegates(self):
        inner = _FakeTextClient(["x"], model="my-model")
        vlm = ValidatingLLM(inner)
        assert vlm.model_id == "my-model"

    def test_validates_object_on_first_try(self):
        payload = json.dumps({"name": "foo", "value": 42})
        inner = _FakeTextClient([payload])
        vlm = ValidatingLLM(inner)
        result = vlm.complete("sys", [{"role": "user", "content": "go"}], response_model=Widget)
        assert isinstance(result, Widget)
        assert result.name == "foo"
        assert result.value == 42

    def test_validates_list_on_first_try(self):
        payload = json.dumps([{"name": "a", "value": 1}, {"name": "b", "value": 2}])
        inner = _FakeTextClient([payload])
        vlm = ValidatingLLM(inner)
        result = vlm.complete("sys", [{"role": "user", "content": "go"}], response_model=list[Widget])
        assert isinstance(result, list)
        assert len(result) == 2
        assert all(isinstance(w, Widget) for w in result)

    def test_validates_from_fenced_text(self):
        payload = '```json\n{"name": "fenced", "value": 5}\n```'
        inner = _FakeTextClient([payload])
        vlm = ValidatingLLM(inner)
        result = vlm.complete("sys", [{"role": "user", "content": "go"}], response_model=Widget)
        assert result.name == "fenced"

    def test_validates_from_prose_wrapped(self):
        payload = 'Sure! Here you go: {"name": "prose", "value": 10}. That is all.'
        inner = _FakeTextClient([payload])
        vlm = ValidatingLLM(inner)
        result = vlm.complete("sys", [{"role": "user", "content": "go"}], response_model=Widget)
        assert result.name == "prose"


# ---------------------------------------------------------------------------
# ValidatingLLM — retry path
# ---------------------------------------------------------------------------


class TestValidatingLLMRetry:
    def test_succeeds_on_retry(self):
        bad = "Sorry, I cannot help with that."
        good = json.dumps({"name": "retry_success", "value": 99})
        inner = _FakeTextClient([bad, good])
        vlm = ValidatingLLM(inner)
        result = vlm.complete("sys", [{"role": "user", "content": "go"}], response_model=Widget)
        assert result.name == "retry_success"
        assert inner._call_count == 2

    def test_raises_after_two_failures(self):
        inner = _FakeTextClient(["bad json 1", "bad json 2"])
        vlm = ValidatingLLM(inner)
        with pytest.raises(ValueError, match="after retry"):
            vlm.complete("sys", [{"role": "user", "content": "go"}], response_model=Widget)
        assert inner._call_count == 2


# ---------------------------------------------------------------------------
# build_llm_client
# ---------------------------------------------------------------------------


class TestBuildLlmClient:
    def test_mock_provider_returns_mock_client(self):
        from callbot.llm.mock_client import MockLLMClient
        client = build_llm_client("mock", "mock-model", "", 5000, 1)
        assert isinstance(client, MockLLMClient)

    def test_mock_model_id(self):
        client = build_llm_client("mock", "test-mock", "", 5000, 1)
        assert client.model_id == "test-mock"

    def test_openai_returns_validating_llm(self):
        client = build_llm_client("openai", "gpt-4", "fake-key", 5000, 1)
        assert isinstance(client, ValidatingLLM)

    def test_google_returns_validating_llm(self):
        client = build_llm_client("google", "gemini-flash", "fake-key", 5000, 1)
        assert isinstance(client, ValidatingLLM)

    def test_anthropic_returns_validating_llm(self):
        client = build_llm_client("anthropic", "claude-3", "fake-key", 5000, 1)
        assert isinstance(client, ValidatingLLM)

    def test_unknown_provider_raises(self):
        with pytest.raises(ValueError, match="Unknown provider"):
            build_llm_client("bogus", "model", "", 5000, 1)

    def test_mock_complete_with_response_model(self):
        """Mock client validates response_model without network."""
        from callbot.models import AgendaItem
        client = build_llm_client("mock", "mock", "", 5000, 1)
        # Provide a system prompt that triggers agenda path
        items = client.complete(
            system="Generate an agenda for this HCP context.",
            messages=[{"role": "user", "content": "hcp context: Dr. Smith"}],
            response_model=list[AgendaItem],
        )
        assert isinstance(items, list)
        assert len(items) > 0
        assert all(isinstance(i, AgendaItem) for i in items)


# ---------------------------------------------------------------------------
# Pluggable OpenAI-protocol providers (azure / minimax / openai_compat)
# ---------------------------------------------------------------------------


class TestPluggableProviders:
    def test_azure_returns_validating_llm(self):
        client = build_llm_client(
            "azure", "gpt-4.1-mini-deploy", "k", 5000, 1,
            client_options={"azure": {"endpoint": "https://r.openai.azure.com",
                                      "api_version": "2024-10-21"}},
        )
        assert isinstance(client, ValidatingLLM)
        assert client.model_id == "gpt-4.1-mini-deploy"

    def test_azure_requires_endpoint(self):
        with pytest.raises(ValueError, match="AZURE_OPENAI_ENDPOINT"):
            build_llm_client("azure", "deploy", "k", 5000, 1)

    def test_minimax_defaults_base_url_and_no_json_mode(self):
        client = build_llm_client("minimax", "MiniMax-M2.7-highspeed", "k", 5000, 1)
        assert isinstance(client, ValidatingLLM)
        inner = client._inner
        assert inner._base_url == "https://api.minimax.io/v1"
        assert inner._json_mode is False

    def test_openai_compat_requires_base_url(self):
        with pytest.raises(ValueError, match="OPENAI_COMPAT_BASE_URL"):
            build_llm_client("openai_compat", "m", "k", 5000, 1)

    def test_openai_compat_with_base_url(self):
        client = build_llm_client("openai_compat", "m", "k", 5000, 1,
                                  client_options={"base_url": "http://localhost:8001/v1"})
        assert isinstance(client, ValidatingLLM)

    def test_settings_client_options_and_keys(self):
        from callbot.config import Settings
        s = Settings(_env_file=None, minimax_api_key="mk", azure_openai_api_key="ak",
                     azure_openai_endpoint="https://r.openai.azure.com",
                     minimax_extra_body={"reasoning_split": True},
                     small_provider="minimax", small_model_id="MiniMax-M2.7-highspeed")
        assert s.api_key_for("minimax") == "mk"
        assert s.api_key_for("azure") == "ak"
        assert s.client_options_for("minimax") == {
            "base_url": "https://api.minimax.io/v1", "json_mode": False,
            "extra_body": {"reasoning_split": True}, "max_concurrency": 0}
        assert Settings(_env_file=None, minimax_max_concurrency=4).client_options_for("minimax")["max_concurrency"] == 4
        assert s.client_options_for("azure")["azure"]["endpoint"] == "https://r.openai.azure.com"
        assert s.client_options_for("openai") == {}
        assert s.provider_for("small") == "minimax"

    def test_build_from_settings_passes_options(self):
        from callbot.config import Settings
        from callbot.llm.factory import build_llm_from_settings
        s = Settings(_env_file=None, minimax_api_key="mk", small_provider="minimax",
                     small_model_id="MiniMax-M3",
                     minimax_extra_body={"thinking": {"type": "disabled"}})
        client = build_llm_from_settings(s, "small")
        inner = client._inner
        assert inner._extra_body == {"thinking": {"type": "disabled"}}
        assert inner._api_key == "mk"
        assert inner._timeout_s == 12.0  # on-path role cap


class TestTwoSpeedClientOptions:
    """The hot path does closed-set classification + surface realization (the query graph
    picks the questions), so it runs with reasoning OFF for speed. Agenda generation and the
    end-of-call write-back are on no latency path and take the strongest configuration."""

    def _settings(self, **kw):
        from callbot.config import Settings
        # every provider pinned explicitly: tests/conftest.py forces the roles to `mock`
        base = dict(minimax_api_key="k",
                    minimax_extra_body={"thinking": {"type": "disabled"}},
                    minimax_extra_body_slow={"reasoning_split": True},
                    large_provider="minimax", large_model_id="MiniMax-M3",
                    small_provider="minimax", small_model_id="MiniMax-M3",
                    classifier_provider="minimax", extractor_provider="minimax",
                    incall_provider="minimax", writeback_provider="minimax")
        base.update(kw)
        return Settings(_env_file=None, **base)

    def test_hot_roles_get_the_fast_body(self):
        s = self._settings()
        for role in ("classifier", "small", "incall", "extract"):
            opts = s.client_options_for(s.provider_for(role), role)
            assert opts["extra_body"] == {"thinking": {"type": "disabled"}}, role

    def test_off_path_roles_get_the_slow_body(self):
        s = self._settings()
        for role in ("large", "writeback"):
            opts = s.client_options_for(s.provider_for(role), role)
            assert opts["extra_body"] == {"reasoning_split": True}, role

    def test_in_call_background_lanes_stay_fast(self):
        """incall/extract run DURING the call and must finish inside the gap between turns —
        they are background, but they are not slow-path."""
        from callbot.config import SLOW_ROLES
        assert "incall" not in SLOW_ROLES and "extract" not in SLOW_ROLES

    def test_without_a_slow_body_every_role_shares_one(self):
        s = self._settings(minimax_extra_body_slow={})
        assert (s.client_options_for("minimax", "writeback")["extra_body"]
                == s.client_options_for("minimax", "small")["extra_body"])

    def test_factory_wires_the_role_through(self):
        from callbot.llm.factory import build_llm_from_settings
        s = self._settings(writeback_provider="minimax", writeback_model_id="MiniMax-M3")
        assert build_llm_from_settings(s, "writeback")._inner._extra_body == {
            "reasoning_split": True}
        assert build_llm_from_settings(s, "small")._inner._extra_body == {
            "thinking": {"type": "disabled"}}


def test_priority_tier_applies_to_the_turn_path_only():
    from callbot.config import Settings
    st = Settings(openai_service_tier_hot="priority")
    assert st.client_options_for("openai", "classifier") == {"extra_body": {"service_tier": "priority"}}
    assert st.client_options_for("openai", "small") == {"extra_body": {"service_tier": "priority"}}
    assert st.client_options_for("openai", "writeback") == {}
    assert st.client_options_for("openai", "extract") == {}
    assert Settings(openai_service_tier_hot="").client_options_for("openai", "classifier") == {}


def test_a_capped_endpoint_never_has_more_requests_in_flight_than_the_cap():
    """MiniMax's subscription plan answers 429 to a burst; the cap is per ENDPOINT and shared by every client object."""
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    from callbot.llm.openai_client import OpenAIClient

    in_flight, peak, lock = [0], [0], threading.Lock()

    class _Completions:
        def create(self, **kwargs):
            with lock:
                in_flight[0] += 1
                peak[0] = max(peak[0], in_flight[0])
            time.sleep(0.02)
            with lock:
                in_flight[0] -= 1
            msg = type("M", (), {"content": "ok"})()
            return type("R", (), {"choices": [type("C", (), {"message": msg})()]})()

    fake = type("Client", (), {"chat": type("Chat", (), {"completions": _Completions()})()})()
    clients = [OpenAIClient("m", "k", base_url="https://capped.example/v1", max_concurrency=3) for _ in range(4)]
    for c in clients:
        c._client = fake
    with ThreadPoolExecutor(16) as pool:
        list(pool.map(lambda i: clients[i % 4].complete("s", [{"role": "user", "content": "u"}]), range(40)))
    assert 1 <= peak[0] <= 3

    free = OpenAIClient("m", "k", base_url="https://free.example/v1")
    assert free._limit is None
