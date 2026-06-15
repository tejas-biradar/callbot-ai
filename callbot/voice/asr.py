"""Mock ASR implementation — text-mode stub for dev/test (§8.10)."""

from __future__ import annotations

from callbot.interfaces import ASR
from callbot.registry import register


@register("mock", ASR)
class MockTextASR(ASR):
    """Returns scripted lines in order, then falls back to stdin.

    When the scripted list is exhausted ``listen()`` returns ``None`` once as
    a sentinel so the CLI loop can detect end-of-script.  Subsequent calls
    resume reading from stdin so the session stays usable interactively.
    """

    def __init__(self, scripted: list[str] | None = None) -> None:
        self._scripted: list[str] = list(scripted) if scripted else []
        self._had_scripted: bool = bool(scripted)
        self._sentinel_sent: bool = False

    def listen(self) -> str | None:  # type: ignore[override]
        """Return next scripted line, or None (once) when scripted list runs out, then stdin."""
        if self._scripted:
            return self._scripted.pop(0)

        # If we were given a scripted list and just exhausted it, signal once.
        if self._had_scripted and not self._sentinel_sent:
            self._sentinel_sent = True
            return None

        # Interactive fallback — also returns None on EOF.
        try:
            return input("REP> ")
        except EOFError:
            return None
