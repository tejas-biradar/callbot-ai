"""Mock TTS implementation — text-mode stub for dev/test (§8.10)."""

from __future__ import annotations

from callbot.interfaces import TTS
from callbot.registry import register


@register("mock", TTS)
class MockTextTTS(TTS):
    """Prints bot replies to stdout with a ``BOT> `` prefix."""

    def speak(self, text: str) -> None:
        print(f"BOT> {text}")
