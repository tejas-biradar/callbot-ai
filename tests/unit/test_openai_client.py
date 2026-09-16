"""OpenAI-protocol client: provider options (base_url / Azure), JSON-mode gating,
extra_body pass-through and <think> stripping - all offline via a fake SDK."""

from __future__ import annotations

import types

from pydantic import BaseModel

from callbot.llm.openai_client import OpenAIClient, _ThinkFilter, strip_think


# ---- minimal SDK response shapes -------------------------------------------------

class _Msg:
    def __init__(self, content):
        self.content = content


class _Choice:
    def __init__(self, content):
        self.message = _Msg(content)
        self.delta = _Msg(content)


class _Resp:
    def __init__(self, content):
        self.choices = [_Choice(content)]


class _FakeCompletions:
    def __init__(self, reply="", chunks=None):
        self.reply, self.chunks, self.calls = reply, list(chunks or []), []

    def create(self, **kw):
        self.calls.append(kw)
        if kw.get("stream"):
            return iter(_Resp(c) for c in self.chunks)
        return _Resp(self.reply)


class _FakeSDK:
    def __init__(self, reply="", chunks=None):
        self.chat = types.SimpleNamespace(completions=_FakeCompletions(reply, chunks))


class Widget(BaseModel):
    name: str


def _client(**kw) -> OpenAIClient:
    return OpenAIClient(model_id="m", api_key="k", **kw)


# ---- think stripping -------------------------------------------------------------

def test_strip_think_removes_block():
    assert strip_think("<think>plan plan</think>\nSure, noted.") == "Sure, noted."


def test_strip_think_passthrough_without_tags():
    assert strip_think("Got it.") == "Got it."


def test_strip_think_unterminated_drops_tail():
    assert strip_think("Got it. <think>still thinking") == "Got it."


def test_think_filter_across_chunk_boundaries():
    f = _ThinkFilter()
    chunks = ["Hel", "lo <thi", "nk>secret", " stuff</th", "ink>Wor", "ld"]
    out = "".join(f.feed(c) for c in chunks) + f.flush()
    assert out == "Hello World"


def test_think_filter_leading_block_then_answer():
    f = _ThinkFilter()
    out = "".join(f.feed(c) for c in ["<think>", "a", "b", "</think>", "Yes."]) + f.flush()
    assert out == "Yes."


def test_think_filter_unterminated_yields_nothing_after_open():
    f = _ThinkFilter()
    out = "".join(f.feed(c) for c in ["Ok. ", "<think>never", " closes"]) + f.flush()
    assert out == "Ok. "


def test_think_filter_lone_angle_bracket_is_emitted():
    f = _ThinkFilter()
    out = "".join(f.feed(c) for c in ["a < b", " and c > d"]) + f.flush()
    assert out == "a < b and c > d"


# ---- request shaping -------------------------------------------------------------

def test_complete_strips_think_and_passes_extra_body():
    c = _client(extra_body={"reasoning_split": True}, json_mode=False)
    c._client = _FakeSDK(reply="<think>hmm</think>Sure.")
    assert c.complete("s", [{"role": "user", "content": "u"}]) == "Sure."
    kw = c._client.chat.completions.calls[0]
    assert kw["extra_body"] == {"reasoning_split": True}
    assert "response_format" not in kw


def test_complete_json_mode_on_by_default_for_structured():
    c = _client()
    c._client = _FakeSDK(reply='{"name": "x"}')
    c.complete("s", [{"role": "user", "content": "u"}], response_model=Widget)
    kw = c._client.chat.completions.calls[0]
    assert kw["response_format"] == {"type": "json_object"}
    assert "matching this schema" in kw["messages"][-1]["content"]
    assert "extra_body" not in kw


def test_complete_json_mode_off_keeps_schema_instruction_only():
    c = _client(json_mode=False)
    c._client = _FakeSDK(reply='{"name": "x"}')
    c.complete("s", [{"role": "user", "content": "u"}], response_model=Widget)
    kw = c._client.chat.completions.calls[0]
    assert "response_format" not in kw
    assert "matching this schema" in kw["messages"][-1]["content"]


def test_complete_no_strip_when_disabled():
    c = _client(strip_thinking=False)
    c._client = _FakeSDK(reply="<think>x</think>y")
    assert c.complete("s", [{"role": "user", "content": "u"}]) == "<think>x</think>y"


def test_stream_filters_think_and_passes_extra_body():
    c = _client(extra_body={"reasoning_split": True})
    c._client = _FakeSDK(chunks=["<thi", "nk>reason", "ing</think>", "Got ", "it."])
    assert "".join(c.stream("s", [{"role": "user", "content": "u"}])) == "Got it."
    kw = c._client.chat.completions.calls[0]
    assert kw["stream"] is True and kw["extra_body"] == {"reasoning_split": True}


# ---- SDK construction (base_url / Azure) -----------------------------------------

def test_base_url_passed_to_openai_sdk(monkeypatch):
    import openai
    captured = {}

    class FakeOpenAI:
        def __init__(self, **kw):
            captured.update(kw)

    monkeypatch.setattr(openai, "OpenAI", FakeOpenAI)
    c = _client(base_url="https://api.minimax.io/v1", timeout_ms=12000, max_retries=2)
    c._get_client()
    assert captured == {"api_key": "k", "timeout": 12.0, "max_retries": 2,
                        "base_url": "https://api.minimax.io/v1"}


def test_plain_openai_has_no_base_url(monkeypatch):
    import openai
    captured = {}

    class FakeOpenAI:
        def __init__(self, **kw):
            captured.update(kw)

    monkeypatch.setattr(openai, "OpenAI", FakeOpenAI)
    _client()._get_client()
    assert "base_url" not in captured


def test_azure_uses_azure_sdk_client(monkeypatch):
    import openai
    captured = {}

    class FakeAzure:
        def __init__(self, **kw):
            captured.update(kw)

    monkeypatch.setattr(openai, "AzureOpenAI", FakeAzure)
    c = _client(azure={"endpoint": "https://r.openai.azure.com", "api_version": "2024-10-21"})
    c._get_client()
    assert captured["azure_endpoint"] == "https://r.openai.azure.com"
    assert captured["api_version"] == "2024-10-21"
    assert captured["api_key"] == "k"
