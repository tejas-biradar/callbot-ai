"""Unit tests for downstream sinks (downstream.py) + container wiring."""

from __future__ import annotations

import json
import os
import tempfile

import pytest

from callbot import registry
from callbot.config import Settings
from callbot.container import build_system
from callbot.legacy.downstream import JsonlDownstreamSink, NullDownstreamSink
from callbot.interfaces import DownstreamSink
from callbot.models import Interaction, Sentiment


def _interaction() -> Interaction:
    return Interaction(
        id="ix1", hcp_id="hcp1", rep_id="rep1", date="2026-06-13",
        products_discussed=["prod1"], key_points="left 3 samples",
        sentiment=Sentiment.positive,
    )


class TestJsonlSink:
    def test_emit_appends_ndjson(self):
        fd, path = tempfile.mkstemp(suffix=".jsonl")
        os.close(fd)
        try:
            sink = JsonlDownstreamSink(path)
            sink.emit(_interaction())
            sink.emit(_interaction())
            lines = [ln for ln in open(path, encoding="utf-8").read().splitlines() if ln]
            assert len(lines) == 2
            rec = json.loads(lines[0])
            assert rec["id"] == "ix1" and rec["hcp_id"] == "hcp1"
        finally:
            os.unlink(path)

    def test_null_sink_is_noop(self):
        # Must not raise and must not write anything.
        NullDownstreamSink().emit(_interaction())


class TestRegistryAndWiring:
    def test_registered(self):
        assert set(registry.available(DownstreamSink)) >= {"null", "jsonl"}

    def test_container_wires_default_null(self):
        sys = build_system(Settings())
        assert isinstance(sys.session_manager._downstream, NullDownstreamSink)

    def test_container_selects_jsonl_by_config(self):
        sys = build_system(Settings(downstream_sink_impl="jsonl",
                                    downstream_sink_path="x.jsonl"))
        assert isinstance(sys.session_manager._downstream, JsonlDownstreamSink)
