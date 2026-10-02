"""Tests for entity-triggered barrier/insight surfacing + no-repeat."""

from __future__ import annotations

from callbot.compliance import RulesPlusLLMCompliance
from callbot.data.jnj import build_jnj_dataset, working_set_for
from callbot.legacy.dialogue_manager import DialogueManager, PriorityUncoveredSlotPolicy
from callbot.legacy.matcher import LexicalMatcher
from callbot.models import CallSession, MatchResult, SlotState, TurnTelemetry
from callbot.store import NetworkxGraphStore
from callbot.legacy.surfacer import GraphContextSurfacer


class _WarmerStub:
    def __init__(self, store):
        self._store = store

    def get(self, rep_id):
        return self._store, None, True


class _NullTelemetry:
    def record_turn(self, t: TurnTelemetry) -> None: ...
    def report(self): return {}


def _barrier_setup():
    ds = build_jnj_dataset()
    # an account with a DARZALEX barrier specifically (the test drives Darzalex surfacing) —
    # skips the GU/urology account whose barrier is INLEXZO-specific.
    baccts = {a.id for a in ds.accounts if any("Darzalex" in b for b in a.barriers)}
    for r in ds.reps:
        if r.role == "OS":
            for aid in r.account_ids:
                if aid in baccts:
                    h = next((x for x in ds.hcps
                              if aid in x.account_ids and x.id in r.hcp_ids), None)
                    if h:
                        store = NetworkxGraphStore()
                        store.hydrate(working_set_for(ds, r.id))
                        return store, r.id, h.id
    raise AssertionError("no barrier-rich OS rep found")


def _mentioned_product_name(store):
    # the brand most likely named in a barrier (Darzalex)
    return "Darzalex"


def test_surface_on_entity_mention_then_no_repeat():
    store, rep_id, hcp_id = _barrier_setup()
    surf = GraphContextSurfacer(_WarmerStub(store))
    sess = CallSession(id="s", hcp_id=hcp_id, rep_id=rep_id, slot_state=SlotState.fresh())

    first = surf.surface(sess, "We talked about Darzalex today.")
    assert first is not None
    assert "darzalex" in first.text.lower()
    assert first.kind in ("barrier", "insight")

    # mark raised (as the DM would) and confirm it is NOT surfaced again
    sess.raised_context_ids.add(first.id)
    second = surf.surface(sess, "More on Darzalex and the committee.")
    assert second is None or second.id != first.id


def test_no_surface_without_entity_mention():
    store, rep_id, hcp_id = _barrier_setup()
    surf = GraphContextSurfacer(_WarmerStub(store))
    sess = CallSession(id="s", hcp_id=hcp_id, rep_id=rep_id, slot_state=SlotState.fresh())
    assert surf.surface(sess, "It was a good visit overall.") is None


def test_dialogue_manager_emits_surface_once():
    store, rep_id, hcp_id = _barrier_setup()
    dm = DialogueManager(
        matcher=LexicalMatcher(0.35),
        policy=PriorityUncoveredSlotPolicy(),
        compliance=RulesPlusLLMCompliance(),
        telemetry=_NullTelemetry(),
        settings=type("S", (), {"match_threshold": 0.35, "divergence_handling": "defer"})(),
        surfacer=GraphContextSurfacer(_WarmerStub(store)),
    )
    sess = CallSession(id="s", hcp_id=hcp_id, rep_id=rep_id, slot_state=SlotState.fresh(),
                       phase="capture")

    a1 = dm.process_turn(sess, "Let's talk about Darzalex.")
    assert a1.kind == "SURFACE" and a1.text
    # raised once -> a later Darzalex mention does not re-surface the same note
    a2 = dm.process_turn(sess, "Back to Darzalex again.")
    assert not (a2.kind == "SURFACE" and a2.text == a1.text)


class TestContinuityPromiseGrammar:
    """Commitments are stored third-person ("Rep will follow up..."), so splicing them raw
    into "Last time you noted you'd ..." was ungrammatical - and the deterministic fallback
    phraser speaks that string VERBATIM when the live model stalls."""

    def test_strips_third_person_prefix(self):
        from callbot.legacy.surfacer import _as_promise
        assert _as_promise("Rep will follow up on the dossier") == "follow up on the dossier"
        assert _as_promise("will send the data") == "send the data"
        assert _as_promise("to arrange OCE training") == "arrange OCE training"

    def test_lowercases_a_stray_leading_capital(self):
        from callbot.legacy.surfacer import _as_promise
        assert _as_promise("Send the comparison deck") == "send the comparison deck"

    def test_keeps_acronyms_intact(self):
        from callbot.legacy.surfacer import _as_promise
        assert _as_promise("OCE demo for the team") == "OCE demo for the team"
        assert _as_promise("340B pricing follow-up") == "340B pricing follow-up"

    def test_empty_and_odd_input_never_raises(self):
        from callbot.legacy.surfacer import _as_promise
        assert _as_promise("") == ""
        assert _as_promise("   ") == ""
        assert _as_promise("Rep will ")            # degenerate, but never empty/raising
