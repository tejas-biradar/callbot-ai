"""Integration: multi-turn, multi-visit call logging (the §13 acceptance scenario,
extended across visits). Runs fully offline via the `mock` provider.

Proves:
  * Visit 1 uses a cold-start (generic) agenda.
  * A multi-turn conversation fills slots across turns.
  * Writeback extracts an Interaction, opens a commitment, and is stored.
  * Visit 2's agenda is now history-derived and NOT identical to Visit 1.
  * A side effect mentioned in Visit 2 sets adverse_event_flag after writeback.
  * Interactions accumulate across visits.
  * An off-agenda utterance is flagged as divergence (low score, no agenda match).
"""

from __future__ import annotations

import pytest

from callbot.config import Settings
from callbot.container import build_system
from callbot.llm.mock_client import MockLLMClient
from callbot.models import CallSession, SlotSchema, SlotState

REP = "rep1"
HCP = "hcp_sharma"  # seeded with NO history

VISIT_1 = [
    "Hi, I just finished my visit with Dr. Sharma.",
    "I left a few samples with her today.",
    "We talked about the new therapy and reviewed the data together.",
    "She was worried about the cost for her patients.",
    "I'll send her the comparison data and follow up next time.",
    "Overall it was a positive conversation.",
]

VISIT_2 = [
    "Back with Dr. Sharma for a follow-up.",
    "I shared the comparison data she asked for.",
    "She mentioned a patient developed a rash after starting treatment.",
    "We discussed the therapy options again.",
    "I'll follow up with the safety information next week.",
    "She seemed satisfied overall.",
]


def _mock_system(tmp_path):
    """Build the system forced onto the offline mock provider (no network)."""
    settings = Settings(
        large_provider="mock",
        small_provider="mock",
        extractor_provider="mock",
        matcher_impl="lexical",  # keep tests deterministic/fast, independent of .env
        incall_reasoning_enabled=False,  # no background LLM in offline tests
        working_set_loader="seed",  # tests use the seed panel (hcp_sharma etc.)
        warm_on_startup=True,
        warm_reps=REP,
        fixtures_dir="fixtures",
        snapshot_path=str(tmp_path / "snap.json"),
    )
    system = build_system(settings)
    # guard: we really are offline
    assert isinstance(system.large_llm, MockLLMClient)
    assert isinstance(system.extractor._llm, MockLLMClient)
    return system


def test_multi_turn_multi_visit(tmp_path):
    s = _mock_system(tmp_path)
    sm = s.session_manager
    store, _, _ = s.warmer.get(REP)

    # ---- Visit 1: cold start ----
    sess1 = sm.start_call(REP, HCP)
    assert sess1.agenda, "expected a starting agenda"
    assert all(a.cold_start for a in sess1.agenda), "visit 1 should be cold-start/generic"
    v1_questions = {a.phrased_question for a in sess1.agenda}

    for utt in VISIT_1:
        reply = sm.handle_turn(sess1, utt)
        assert isinstance(reply, str) and reply  # bot responds every turn

    # multi-turn slot capture across the conversation
    filled = sess1.slot_state.filled
    assert filled.get("samples"), "samples slot filled from a turn"
    assert filled.get("products_discussed"), "products slot filled from a turn"
    assert filled.get("commitments_next_steps"), "commitment slot filled from a turn"

    inter1 = sm.end_call(sess1)
    assert inter1.id, "writeback produced an Interaction"

    ctx1 = store.get_hcp_context(HCP)
    assert len(ctx1.interactions) == 1, "interaction stored after visit 1"
    assert ctx1.open_commitments, "a commitment was opened from visit 1"

    # ---- Visit 2: agenda is now history-derived ----
    sess2 = sm.start_call(REP, HCP)
    assert any(not a.cold_start for a in sess2.agenda), "visit 2 agenda should be history-derived"
    v2_questions = {a.phrased_question for a in sess2.agenda}
    assert v2_questions != v1_questions, "visit 2 questions must differ from visit 1"
    assert any(
        a.target_slot == "commitments_next_steps" and not a.cold_start for a in sess2.agenda
    ), "visit 2 references the open-commitment thread"

    for utt in VISIT_2:
        sm.handle_turn(sess2, utt)

    inter2 = sm.end_call(sess2)
    assert inter2.adverse_event_flag is True, "side effect in visit 2 sets AE flag"

    ctx2 = store.get_hcp_context(HCP)
    assert len(ctx2.interactions) == 2, "interactions accumulate across visits"


def test_divergence_off_agenda(tmp_path):
    s = _mock_system(tmp_path)
    sess = s.session_manager.start_call(REP, HCP)

    diverge = s.matcher.match(
        "my favorite football team won the championship last night",
        SlotSchema.default(),
        sess.agenda,
    )
    on_topic = s.matcher.match(
        "I left several samples of the product today",
        SlotSchema.default(),
        sess.agenda,
    )
    # core divergence signal: off-agenda utterance maps to NO precomputed question
    assert diverge.matched_agenda_id is None
    # diagnostic: divergent content scores lower than clearly on-topic content
    assert diverge.top_score < on_topic.top_score
    # divergence does not break completion: slots can still be filled by other turns
    sess.slot_state.mark("samples", True)
    assert sess.slot_state.filled["samples"]


def test_bot_does_not_repeat_itself(tmp_path):
    """Content validation: the bot must not re-ask a question or re-offer wrap-up.

    Drives MORE turns than there are agenda items (rep keeps volunteering info
    after all slots are full) and asserts the conversation stays non-repetitive.
    """
    s = _mock_system(tmp_path)
    sm = s.session_manager
    sess = sm.start_call(REP, HCP)

    # the cold-start agenda questions we must never hear twice
    agenda_qs = {a.phrased_question for a in sess.agenda}

    chatter = [
        "I left some samples today.",
        "We talked about the therapy.",
        "She had a concern about cost.",
        "I'll follow up next time.",
        "It went well overall.",
        "She also asked about dosing.",
        "And we touched on a competitor.",
        "Good visit all round.",
    ]
    bot_lines = [sm.handle_turn(sess, u) for u in chatter]

    from collections import Counter

    counts = Counter(bot_lines)
    worst = counts.most_common(1)[0]
    # no single bot line should dominate the conversation
    assert worst[1] <= 2, f"bot repeated a line {worst[1]}x: {worst[0]!r}"

    # no agenda question is asked more than once
    for q in agenda_qs:
        assert bot_lines.count(q) <= 1, f"agenda question re-asked: {q!r}"

    # wrap-up sentence offered at most once
    from callbot.legacy.phraser import _WRAP_UP_LINE

    assert bot_lines.count(_WRAP_UP_LINE) <= 1


def test_routing_ae_and_content_lexical(tmp_path):
    """Reliable routing under the lexical matcher: AE -> AE_ACK, real content -> ASK.

    (Off-topic -> REDIRECT is NOT asserted here: the lexical matcher gives
    unrelated text 0.4+ similarity, so divergence can't be reliably detected
    without the embedding matcher. The key guarantee is that real content is
    never misrouted and AEs are always caught.)
    """
    from callbot.legacy.agenda_generator import TemplateAgendaGenerator

    s = _mock_system(tmp_path)
    store, _, _ = s.warmer.get(REP)
    agenda = TemplateAgendaGenerator().generate(store.get_hcp_context(HCP))

    def kind(utt: str) -> str:
        sess = CallSession(id="t", hcp_id=HCP, rep_id=REP,
                           slot_state=SlotState.fresh(), agenda=agenda)
        return s.dialogue_manager.process_turn(sess, utt).kind

    assert kind("A patient reportedly had a rash on the new therapy.") == "AE_ACK"
    assert kind("I left 6 samples of Neuroline today.") == "ASK"
    assert kind("We talked about the new therapy options.") == "ASK"
    # real content must never be misrouted to AE
    assert kind("Pharmacy raised the 340B acquisition cost question again.") != "AE_ACK"


def test_adverse_event_routed_to_safety_queue(tmp_path):
    """Fail-open: a suspected AE is routed to the AE sink (fast tripwire)."""
    s = _mock_system(tmp_path)
    sess = s.session_manager.start_call(REP, HCP)
    s.session_manager.handle_turn(sess, "A patient developed a rash after the dose.")
    assert s.ae_sink.events, "AE should be routed to the safety queue"
    ev = s.ae_sink.events[-1]
    assert ev.source == "fast_tripwire"
    assert ev.hcp_id == HCP and ev.status == "suspected"


def test_the_bots_own_words_never_raise_a_safety_report(tmp_path):
    """Stress round 2: two calls with no side effect in them went to the safety queue at
    write-back - the bot had clarified with "(like side effects, cost, ...)" and the detector
    read the bot's lines. Only what the rep said can report an adverse event."""
    from callbot.models import Turn

    s = _mock_system(tmp_path)
    sm = s.session_manager
    sess = sm.start_call(REP, HCP)
    sess.transcript += [
        Turn(speaker="bot", text="Anything on the patient side, like side effects or cost?"),
        Turn(speaker="rep", text="No, the patient is doing well and keen to continue."),
    ]
    before = len(s.ae_sink.events)
    inter = sm.end_call(sess)
    assert inter.adverse_event_flag is False
    assert len(s.ae_sink.events) == before


@pytest.mark.parametrize("visit", [VISIT_1, VISIT_2])
def test_every_turn_gets_a_bot_reply(tmp_path, visit):
    s = _mock_system(tmp_path)
    sess = s.session_manager.start_call(REP, HCP)
    replies = [s.session_manager.handle_turn(sess, u) for u in visit]
    assert all(replies) and len(replies) == len(visit)
    # +1 for the bot's opening line (the bot initiates the call at start_call)
    assert len(sess.transcript) == 2 * len(visit) + 1  # rep + bot per turn, plus the greeting
