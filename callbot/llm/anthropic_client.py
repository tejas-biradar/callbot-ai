"""Anthropic LLM client — thin wrapper, returns raw text.

The `anthropic` package is optional: if it is not installed an ImportError is
raised only at call time (not at module import time).
"""

from __future__ import annotations

import json
from typing import Any, Optional

from callbot.interfaces import LLMClient


class AnthropicClient(LLMClient):
    """Wraps the official Anthropic Python SDK.

    SDK is imported lazily so this module can be imported without the package
    installed or API keys present.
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
        self._client: Any = None

    @property
    def model_id(self) -> str:
        return self._model_id

    def _get_client(self) -> Any:
        if self._client is None:
            import anthropic  # lazy import — optional dependency
            self._client = anthropic.Anthropic(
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

        msg_list = list(messages)

        if response_model is not None:
            schema_str = json.dumps(response_model.model_json_schema(), indent=2)
            instruction = (
                f"\n\nRespond with ONLY valid JSON matching this schema:\n{schema_str}"
            )
            if msg_list and msg_list[-1].get("role") == "user":
                last = msg_list[-1]
                msg_list[-1] = {
                    **last,
                    "content": last["content"] + instruction,
                }
            else:
                msg_list.append({"role": "user", "content": instruction})

        response = client.messages.create(
            model=self._model_id,
            system=system,
            messages=msg_list,
            max_tokens=4096,
        )
        # response.content is a list of ContentBlock
        text_blocks = [
            block.text
            for block in response.content
            if hasattr(block, "text")
        ]
        return "".join(text_blocks)
