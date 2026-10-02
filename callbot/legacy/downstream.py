"""Downstream sinks — emit the end-of-call structured record to a system of record.

The end-of-call write-back (§3 "data out") produces an authoritative `Interaction`.
That record is handed to a pluggable `DownstreamSink` so it can land in a CRM /
data warehouse / iPaaS pipeline. The engine names no specific target — a new
integration is a new sink (registered + selected by config), not an engine change.

Two backends ship here:
  - ``null``  — default, does nothing (back-compat: the record still folds into the
    graph + snapshot regardless of the sink).
  - ``jsonl`` — appends each record as one NDJSON line to a file, the canonical
    landing format for warehouse / iPaaS ingestion. A real CRM/Kafka/HTTP sink is
    the same shape with a different `emit` body.

Sinks are best-effort: `CallSessionManager.end_call` calls `emit` inside a guard,
so a sink failure never fails the call.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

from callbot.interfaces import DownstreamSink
from callbot.models import Interaction
from callbot.registry import register


@register("null", DownstreamSink)
class NullDownstreamSink(DownstreamSink):
    """No-op sink (default). The record still persists via the graph + snapshot."""

    def emit(self, interaction: Interaction) -> None:  # noqa: D102
        return None


@register("jsonl", DownstreamSink)
class JsonlDownstreamSink(DownstreamSink):
    """Append each end-of-call record as one NDJSON line to ``path``.

    NDJSON is append-only and trivially ingestible by a warehouse/iPaaS loader.
    Writes are serialized by a lock so concurrent end-of-call commits don't
    interleave partial lines.
    """

    def __init__(self, path: str = "callbot_downstream.jsonl") -> None:
        self._path = Path(path)
        self._lock = threading.Lock()

    def emit(self, interaction: Interaction) -> None:  # noqa: D102
        line = json.dumps(interaction.model_dump(), default=str, ensure_ascii=False)
        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
