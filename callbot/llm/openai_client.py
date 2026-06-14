"""OpenAI LLM client — thin wrapper, returns raw text."""

from __future__ import annotations

import json
import typing
from typing import Any, Iterator, Optional

from callbot.interfaces import LLMClient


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
    """

    def __init__(
        self,
        model_id: str,
        api_key: str,
        timeout_ms: int = 30000,
        max_retries: int = 1,
    ) -> None:
        self._model_id = model_id
        self._api_key = api_key
        self._timeout_s = timeout_ms / 1000.0
        self._max_retries = max_retries
        # Lazy import: resolved on first use
        self._client: Any = None

    @property
    def model_id(self) -> str:
        return self._model_id

    def _get_client(self) -> Any:
        if self._client is None:
            from openai import OpenAI  # lazy import
            self._client = OpenAI(
                api_key=self._api_key,
                timeout=self._timeout_s,
                max_retries=self._max_retries,
            )
        return self._client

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

        kwargs: dict[str, Any] = {"model": self._model_id, "messages": msg_list}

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
            kwargs["messages"] = msg_list
            # json_object response_format only supports an object top-level, not array
            if not is_array:
                kwargs["response_format"] = {"type": "json_object"}

        response = client.chat.completions.create(**kwargs)
        return response.choices[0].message.content or ""

    def stream(self, system: str, messages: list[dict[str, str]]) -> Iterator[str]:
        """Real token streaming for lower time-to-first-token (text only)."""
        client = self._get_client()
        msg_list: list[dict[str, str]] = [
            {"role": "system", "content": system},
            *messages,
        ]
        resp = client.chat.completions.create(
            model=self._model_id, messages=msg_list, stream=True
        )
        for chunk in resp:
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta.content
            if delta:
                yield delta
