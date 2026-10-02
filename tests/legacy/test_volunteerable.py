"""Which answers may be taken from something the rep said in passing is TREE config."""

from __future__ import annotations

from pathlib import Path

import pytest

from callbot.legacy.dialogue_manager import ahead_hint, usable_ahead
from callbot.models import TurnAnalysis
from callbot.legacy.query_graph import QueryGraph

TREE = Path("fixtures/jnj/query_graphs/inlexzo_os.json")


@pytest.fixture(scope="module")
def qg() -> QueryGraph:
    return QueryGraph.load(TREE)


def test_the_prescribing_decision_may_be_taken_as_yes_but_never_as_no(qg):
    assert qg.volunteerable("g_hcp_prescribing", "yes")
    assert not qg.volunteerable("g_hcp_prescribing", "no")
    assert qg.volunteerable("g_patient_barrier", "no")          # unrestricted elsewhere


def test_a_clear_yes_is_taken_and_an_inferred_no_is_not(qg):
    utt = "There's a patient, and he's going ahead."
    kept = usable_ahead(qg, qg.ahead("g_patient_identified", 3), "g_patient_identified",
                        TurnAnalysis(intent="provide_info", gate_answer="yes", gate_quote="There's a patient",
                                     ahead_answers=["g_hcp_prescribing=yes | he's going ahead"]), utt)
    assert kept == {"g_hcp_prescribing": "yes"}
    utt = "There's a patient he's keen on, but he wants to see what P&T says before doing anything."
    kept = usable_ahead(qg, qg.ahead("g_patient_identified", 3), "g_patient_identified",
                        TurnAnalysis(intent="provide_info", gate_answer="yes", gate_quote="There's a patient he's keen on",
                                     ahead_answers=["g_hcp_prescribing=no | he wants to see what P&T says before doing anything"]),
                        utt)
    assert kept == {}


def test_the_hint_offers_only_the_volunteerable_answers(qg):
    h = ahead_hint(qg, ["g_hcp_prescribing"])
    assert "yes (" in h and "no (" not in h


def test_ask_always_still_blocks_every_answer():
    g = QueryGraph({"nodes": {"g": {"kind": "gate", "topic": "t", "ask_always": True,
                                   "on": {"yes": {"to": "e"}, "no": {"to": "e"}}},
                              "e": {"kind": "terminal"}}})
    assert not g.volunteerable("g", "yes") and not g.volunteerable("g", "no")
