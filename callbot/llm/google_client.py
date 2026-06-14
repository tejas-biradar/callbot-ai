"""Google Gemini LLM client — thin wrapper, returns raw text."""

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


class GoogleClient(LLMClient):
    """Wraps the google-genai SDK.

    SDK is imported lazily so this module can be imported without keys.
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
        self._timeout_ms = timeout_ms
        self._max_retries = max_retries
        self._client: Any = None

    @property
    def model_id(self) -> str:
        return self._model_id

    def _get_client(self) -> Any:
        if self._client is None:
            from google import genai  # lazy import
            self._client = genai.Client(api_key=self._api_key)
        return self._client

    @staticmethod
    def _build_contents(system: str, messages: list[dict[str, str]]) -> list[dict]:
        """Convert system + messages into Gemini contents format."""
        contents = []
        for msg in messages:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            # Gemini uses "user" and "model" roles
            if role == "assistant":
                role = "model"
            elif role not in ("user", "model"):
                role = "user"
            contents.append({"role": role, "parts": [{"text": content}]})
        return contents

    def complete(
        self,
        system: str,
        messages: list[dict[str, str]],
        response_model: Optional[type] = None,
    ) -> str:
        from google import genai  # lazy import
        from google.genai import types  # lazy import

        client = self._get_client()
        contents = self._build_contents(system, messages)

        config_kwargs: dict[str, Any] = {}

        if response_model is not None:
            schema, is_array = _json_schema(response_model)
            json_instruction = (
                "\n\nRespond with ONLY valid JSON"
                + (" array" if is_array else "")
                + f" matching this schema:\n{json.dumps(schema)}"
            )
            # Append to the last user message or create a new one
            if contents and contents[-1]["role"] == "user":
                last = contents[-1]
                new_text = last["parts"][0]["text"] + json_instruction
                contents[-1] = {"role": "user", "parts": [{"text": new_text}]}
            else:
                contents.append(
                    {"role": "user", "parts": [{"text": json_instruction}]}
                )
            config_kwargs["response_mime_type"] = "application/json"

        generate_config = types.GenerateContentConfig(
            system_instruction=system,
            **config_kwargs,
        )

        response = client.models.generate_content(
            model=self._model_id,
            contents=contents,
            config=generate_config,
        )
        return response.text or ""

    def stream(self, system: str, messages: list[dict[str, str]]) -> Iterator[str]:
        """Real token streaming for lower time-to-first-token (text only)."""
        from google.genai import types  # lazy import

        client = self._get_client()
        contents = self._build_contents(system, messages)
        config = types.GenerateContentConfig(system_instruction=system)
        for chunk in client.models.generate_content_stream(
            model=self._model_id, contents=contents, config=config
        ):
            text = getattr(chunk, "text", None)
            if text:
                yield text
