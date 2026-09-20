"""OpenAI-protocol LLM client - thin wrapper, returns raw text.

ONE class serves every provider that speaks the OpenAI chat-completions protocol:
OpenAI itself, Azure OpenAI (via the SDK's AzureOpenAI client), MiniMax, and any
other OpenAI-compatible endpoint (vLLM, Groq, Together, OpenRouter, ...). The
provider is selected purely by constructor options - base_url / azure / json_mode /
extra_body - so swapping a model or vendor is a `.env` change, never a code change
(see Settings.client_options_for and llm/factory.py).

Reasoning models (e.g. MiniMax M2.x) may emit their thinking inline in `content` as
<think>...</think>; it is stripped here (complete AND stream) so callers only ever
see the answer - essential for the phraser, whose output is spoken to the rep.
"""

from __future__ import annotations

import json
import re
import threading
import typing
from typing import Any, Iterator, Optional

from callbot.interfaces import LLMClient

# One limit PER ENDPOINT, shared by every client object in the process: a plan with a throughput cap (MiniMax's
# subscription 'Token Plan' answers 429 to a burst) is only usable when the whole process stays under it. A debrief turn
# fires ~10 readings at once and a gate runs many calls side by side, each through its own client object.
_LIMITS: dict[str, threading.BoundedSemaphore] = {}
_LIMITS_LOCK = threading.Lock()


def _limit_for(key: str, n: int) -> Optional[threading.BoundedSemaphore]:
    if n <= 0:
        return None
    with _LIMITS_LOCK:
        return _LIMITS.setdefault(f"{key}|{n}", threading.BoundedSemaphore(n))


_THINK_OPEN = "<think>"
_THINK_CLOSE = "</think>"
_THINK_RE = re.compile(r"<think>.*?</think>\s*", re.DOTALL)


def strip_think(text: str) -> str:
    """Drop inline reasoning blocks; an unterminated block (model cut off mid-thought)
    drops everything from its opening tag."""
    if _THINK_OPEN not in text:
        return text
    out = _THINK_RE.sub("", text)
    i = out.find(_THINK_OPEN)
    return (out[:i] if i >= 0 else out).strip()


def _partial_tag_len(s: str, tag: str) -> int:
    """Length of the longest proper prefix of `tag` that `s` ends with (0 if none)."""
    for k in range(min(len(s), len(tag) - 1), 0, -1):
        if s.endswith(tag[:k]):
            return k
    return 0


class _ThinkFilter:
    """Incremental <think>...</think> suppressor for streamed deltas. Holds back a partial
    tag at the end of the buffer so a tag split across chunks is still caught."""

    def __init__(self) -> None:
        self._buf = ""
        self._inside = False

    def feed(self, delta: str) -> str:
        self._buf += delta
        out: list[str] = []
        while self._buf:
            if self._inside:
                j = self._buf.find(_THINK_CLOSE)
                if j < 0:
                    self._buf = self._buf[-(len(_THINK_CLOSE) - 1):]  # keep a possible partial close
                    break
                self._buf = self._buf[j + len(_THINK_CLOSE):].lstrip()
                self._inside = False
                continue
            i = self._buf.find(_THINK_OPEN)
            if i >= 0:
                out.append(self._buf[:i])
                self._buf = self._buf[i + len(_THINK_OPEN):]
                self._inside = True
                continue
            cut = len(self._buf) - _partial_tag_len(self._buf, _THINK_OPEN)
            out.append(self._buf[:cut])
            self._buf = self._buf[cut:]
            break
        return "".join(out)

    def flush(self) -> str:
        s = "" if self._inside else self._buf
        self._buf, self._inside = "", False
        return s


def _json_schema(response_model: type) -> tuple[dict, bool]:
    """Return (schema, is_array). Handles list[Model]/tuple/set generics safely."""
    origin = typing.get_origin(response_model)
    if origin in (list, tuple, set):
        inner = typing.get_args(response_model)[0]
        return {"type": "array", "items": inner.model_json_schema()}, True
    return response_model.model_json_schema(), False


class OpenAIClient(LLMClient):
    """Wraps the official OpenAI Python SDK.

    SDK is imported lazily so this module can be imported without the package
    being installed or API keys being present.

    Options (all optional; defaults == plain OpenAI):
      base_url       - any OpenAI-compatible endpoint (MiniMax, vLLM, ...)
      azure          - {"endpoint": ..., "api_version": ...} -> uses AzureOpenAI;
                       model_id is then the deployment name
      json_mode      - send response_format=json_object for structured calls (some
                       compatible vendors reject it; ValidatingLLM still extracts JSON)
      extra_body     - vendor-specific request fields (e.g. MiniMax reasoning_split)
      strip_thinking - drop inline <think>...</think> from replies (complete + stream)
      max_concurrency - at most N requests in flight to this endpoint, process-wide (0 = no limit)
    """

    def __init__(
        self,
        model_id: str,
        api_key: str,
        timeout_ms: int = 30000,
        max_retries: int = 1,
        *,
        base_url: Optional[str] = None,
        azure: Optional[dict] = None,
        json_mode: bool = True,
        extra_body: Optional[dict] = None,
        strip_thinking: bool = True,
        max_concurrency: int = 0,
    ) -> None:
        self._model_id = model_id
        self._api_key = api_key
        self._timeout_s = timeout_ms / 1000.0
        self._max_retries = max_retries
        self._base_url = base_url or None
        self._azure = dict(azure) if azure else None
        self._json_mode = json_mode
        self._extra_body = dict(extra_body) if extra_body else {}
        self._strip_thinking = strip_thinking
        self._limit = _limit_for(base_url or (azure or {}).get("endpoint") or "openai", int(max_concurrency or 0))
        # Lazy import: resolved on first use
        self._client: Any = None

    @property
    def model_id(self) -> str:
        return self._model_id

    def _get_client(self) -> Any:
        if self._client is None:
            common: dict[str, Any] = {
                "api_key": self._api_key,
                "timeout": self._timeout_s,
                "max_retries": self._max_retries,
            }
            if self._azure:
                from openai import AzureOpenAI  # lazy import
                self._client = AzureOpenAI(
                    azure_endpoint=self._azure["endpoint"],
                    api_version=self._azure.get("api_version") or "2024-10-21",
                    **common,
                )
            else:
                from openai import OpenAI  # lazy import
                if self._base_url:
                    common["base_url"] = self._base_url
                self._client = OpenAI(**common)
        return self._client

    def _request(self, msg_list: list[dict[str, str]], **more: Any) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"model": self._model_id, "messages": msg_list}
        if self._extra_body:
            kwargs["extra_body"] = dict(self._extra_body)
        kwargs.update(more)
        return kwargs

    def complete(
        self,
        system: str,
        messages: list[dict[str, str]],
        response_model: Optional[type] = None,
    ) -> str:
        client = self._get_client()

        msg_list: list[dict[str, str]] = [
            {"role": "system", "content": system},
            *messages,
        ]
        more: dict[str, Any] = {}

        if response_model is not None:
            schema, is_array = _json_schema(response_model)
            instruction = (
                "\n\nRespond with ONLY valid JSON"
                + (" array" if is_array else "")
                + f" matching this schema:\n{json.dumps(schema)}"
            )
            # Append instruction to the last user message or add a new one
            msg_list = list(msg_list)  # copy
            if msg_list and msg_list[-1]["role"] == "user":
                msg_list[-1] = {
                    **msg_list[-1],
                    "content": msg_list[-1]["content"] + instruction,
                }
            else:
                msg_list.append({"role": "user", "content": instruction})
            # json_object response_format only supports an object top-level, not array
            if self._json_mode and not is_array:
                more["response_format"] = {"type": "json_object"}

        if self._limit is None:
            response = client.chat.completions.create(**self._request(msg_list, **more))
        else:
            with self._limit:                       # held through the SDK's own 429 back-off, which is the point
                response = client.chat.completions.create(**self._request(msg_list, **more))
        content = response.choices[0].message.content or ""
        return strip_think(content) if self._strip_thinking else content

    def stream(self, system: str, messages: list[dict[str, str]]) -> Iterator[str]:
        """Real token streaming for lower time-to-first-token (text only)."""
        client = self._get_client()
        msg_list: list[dict[str, str]] = [
            {"role": "system", "content": system},
            *messages,
        ]
        if self._limit is not None:                 # one slot for the whole stream
            self._limit.acquire()
        try:
            yield from self._stream(client, msg_list)
        finally:
            if self._limit is not None:
                self._limit.release()

    def _stream(self, client: Any, msg_list: list[dict[str, str]]) -> Iterator[str]:
        resp = client.chat.completions.create(**self._request(msg_list, stream=True))
        filt = _ThinkFilter() if self._strip_thinking else None
        for chunk in resp:
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta.content
            if not delta:
                continue
            if filt is None:
                yield delta
                continue
            out = filt.feed(delta)
            if out:
                yield out
        if filt is not None:
            tail = filt.flush()
            if tail:
                yield tail
