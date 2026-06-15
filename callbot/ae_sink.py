"""Adverse-event routing sinks (§14, §17.6).

Fail-open by design: EVERY suspected AE is routed to a human/safety queue,
from any source (fast keyword tripwire OR slow writeback LLM). No single model
gates it. The default sink logs + retains; production swaps in a webhook/queue
to the pharmacovigilance system behind the same interface.
"""

from __future__ import annotations

import logging

from callbot.interfaces import AESink
from callbot.models import AEEvent
from callbot.registry import register

logger = logging.getLogger("callbot.ae")


@register("log", AESink)
class LogAESink(AESink):
    """v1 sink: log a warning and retain the event for audit/inspection."""

    def __init__(self) -> None:
        self.events: list[AEEvent] = []

    def route(self, event: AEEvent) -> None:
        self.events.append(event)
        logger.warning(
            "ADVERSE EVENT (suspected, source=%s) hcp=%s rep=%s -> safety queue: %s",
            event.source, event.hcp_id, event.rep_id, event.text,
        )
