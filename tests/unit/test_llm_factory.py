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
