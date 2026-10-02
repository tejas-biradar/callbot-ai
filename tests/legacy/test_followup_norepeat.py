"""Integration (offline/mock): real-time enrichment → grounded follow-up (E2) →
no-repeat. The agent follows up on an issue it captured FROM the conversation, then does
NOT raise it again — i.e. it checks what's already been discussed and doesn't repeat."""

from __future__ import annotations

from callbot.config import Settings
from callbot.container import build_system
from callbot.data.jnj import JnjWorkingSetLoader, build_jnj_dataset
from callbot.models import CallSession, Interaction, SlotState, Turn
from callbot.legacy.session import enrich_store_from_interaction


def _system(tmp_path):
    return build_system(Settings(
        large_provider="mock", small_provider="mock", extractor_provider="mock",
        classifier_provider="mock", incall_provider="mock", matcher_impl="lexical",
        incall_reasoning_enabled=False, rolling_extraction_enabled=False,
        working_set_loader="jnj", warm_on_startup=False,
        snapshot_path=str(tmp_path / "s.json"),
    ))


def test_followup_then_norepeat(tmp_path):
    s = _system(tmp_path)
    rep_id, hcp_id = JnjWorkingSetLoader.first_barrier_os(build_jnj_dataset())
    store, _r, _ = s.warmer.get(rep_id)
    if store.account_for_hcp(hcp_id) is None:  # robustness: pick an HCP with an account
        for h in store.hcps_for_rep(rep_id):
            if store.account_for_hcp(h.id):
                hcp_id = h.id
                break
    ctx = store.get_hcp_context(hcp_id)
    agenda = store.get_cached_agenda(hcp_id) or s.agenda_generator.generate(ctx)
    sess = CallSession(id="d1", hcp_id=hcp_id, rep_id=rep_id, phase="capture",
                       slot_state=SlotState.fresh(), agenda=agenda)
    # past the greet/identify opener — in the CAPTURE phase
    sess.transcript += [Turn(speaker="rep", text="Hi, just finished."),
                        Turn(speaker="bot", text="How did it go?")]

    # The rep raised a NEW J-code billing issue -> enrich the LIVE graph (E1/E3)
    issue = "Pharmacy flagged a J3590 unclassified-drug billing denial on the claim"
    new_ids = enrich_store_from_interaction(
        store, hcp_id, Interaction(id="x", hcp_id=hcp_id, rep_id=rep_id, objections=[issue]),
        turn=2, session_id="d1")
    assert new_ids, "the new issue was written into the graph as a barrier node"

    # Next substantive (provide_info) turn -> the agent surfaces a category-aware
    # FOLLOW-UP about the issue it just captured (E2). The fresh in-call barrier fires
    # regardless of the utterance's topic, because the rep already provided the hook.
    trigger = "Yeah, and we also went over the dosing schedule."
    sess.transcript.append(Turn(speaker="rep", text=trigger))
    a1 = s.dialogue_manager.process_turn(sess, trigger)
    assert a1.kind == "SURFACE" and a1.followup is True
    assert a1.category == "billing"
    assert "J3590" in (a1.text or "")
    sess.transcript.append(Turn(speaker="bot", text="(billing follow-up asked)"))

    # NO-REPEAT: the same captured issue is not raised again on a later substantive turn
    nxt = "We also touched on the formulary tier."
    sess.transcript.append(Turn(speaker="rep", text=nxt))
    a2 = s.dialogue_manager.process_turn(sess, nxt)
    assert not (a2.kind == "SURFACE" and "J3590" in (a2.text or "")), \
        "agent must not repeat a follow-up it already raised"

    # and the graph node is now cleared of needs_followup (won't re-fire)
    node = next(n for n in store.get_hcp_context(hcp_id).account_barrier_nodes
                if n["id"] == new_ids[0])
    assert node["needs_followup"] is False
