"""Regression (offline/mock): the phase × intent redesign. Reproduces the four failures
from live session 4ee76d539b7f and asserts each is fixed BY CONSTRUCTION:

  1. the "anything else?" loop — repeated "no" must close, not loop;
  2. agenda/product bleed after the rep is done;
  3. a fabricated "access issue" when the rep is merely confused;
  4. incomplete recall — volunteered facts must surface in a summary.

Plus: the bot INITIATES the call, and IDENTIFY pins down the HCP before CAPTURE.

Routing is intent-driven (the deterministic mock classifier supplies the intent), so this
runs fully offline with no network.
"""

from __future__ import annotations

from callbot.config import Settings
from callbot.container import build_system
from callbot.llm.mock_client import MockLLMClient
from callbot.models import CallSession, SlotState

REP = "rep1"
HCP = "hcp_sharma"


def _system(tmp_path):
    s = build_system(Settings(
        large_provider="mock", small_provider="mock", extractor_provider="mock",
        classifier_provider="mock", incall_provider="mock", matcher_impl="lexical",
        incall_reasoning_enabled=False, working_set_loader="seed",
        warm_on_startup=True, warm_reps=REP, fixtures_dir="fixtures",
        snapshot_path=str(tmp_path / "snap.json"),
    ))
    assert isinstance(s.large_llm, MockLLMClient)  # really offline
    return s


def _sess(s):
    store, _r, _ = s.warmer.get(REP)
    agenda = store.get_cached_agenda(HCP) or []
    return CallSession(id="reg", hcp_id=HCP, rep_id=REP,
                       slot_state=SlotState.fresh(), agenda=agenda)


def test_bot_initiates_and_identifies(tmp_path):
    s = _system(tmp_path)
    dm = s.dialogue_manager
    sess = _sess(s)

    # Bot speaks first (GREETING -> IDENTIFY).
    greet = dm.open_call(sess)
    assert greet.kind == "ASK" and greet.agenda_item is None
    assert sess.phase == "identify"

    # A go-ahead -> ask WHO they met with (identity), not the product agenda (no bleed).
    a = dm.process_turn(sess, "yeah, let's get started")
    assert a.kind == "ASK" and a.intro is True
    assert sess.phase == "identify"


def test_no_anything_else_loop(tmp_path):
    s = _system(tmp_path)
    dm = s.dialogue_manager
    sess = _sess(s)
    sess.phase = "capture"  # in the debrief

    # Repeated decline: ONE wrap offer, then a terminal sign-off — never a loop.
    a1 = dm.process_turn(sess, "no")
    assert a1.kind == "WRAP_UP" and a1.final is False and sess.phase == "wrap"
    a2 = dm.process_turn(sess, "no")
    assert a2.kind == "WRAP_UP" and a2.final is True and sess.phase == "closed"
    a3 = dm.process_turn(sess, "no")
    assert a3.kind == "WRAP_UP" and a3.final is True  # stays terminal, asks nothing further


def test_no_product_bleed_after_done(tmp_path):
    s = _system(tmp_path)
    dm = s.dialogue_manager
    sess = _sess(s)
    sess.phase = "closed"  # rep already wrapped

    # A short affirmation after the rep is done must NOT pull an agenda/product question.
    a = dm.process_turn(sess, "you got it")
    assert a.kind != "ASK"  # no "which products are you focusing on?" leak


def test_confusion_is_not_a_fabricated_concern(tmp_path):
    s = _system(tmp_path)
    dm = s.dialogue_manager
    sess = _sess(s)
    sess.phase = "capture"

    a = dm.process_turn(sess, "I'm not sure I'm following you")
    assert a.kind == "ASK" and a.clarify is True   # re-orient
    assert a.kind != "ACK_CONCERN"                 # NOT a fabricated access barrier


def test_recall_includes_volunteered_facts(tmp_path):
    s = _system(tmp_path)
    dm = s.dialogue_manager
    sess = _sess(s)
    sess.phase = "capture"
    # facts captured this call (the kind the live model emits as `notes`)
    sess.captured_notes = ["one eligible post-BCG patient",
                           "an OCE anatomical-model demo was requested"]

    a = dm.process_turn(sess, "what did I log today?")
    assert a.kind == "RECAP"
    assert "post-BCG" in (a.text or "") and "OCE" in (a.text or "")
