"""The flow block for the demo UI: the business's compliance check on questions added during a call (core/slm_guard.py),
the % next to queued questions, moved-up questions and the hand-off cards. Offline: the SLM endpoint is a fake transport."""

from __future__ import annotations

import json
import time
import uuid

import pytest

pytest.importorskip("fastapi")
import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import callbot.apps.api as api  # noqa: E402
from callbot.config import Settings  # noqa: E402
from callbot.core.flow_view import FlowView  # noqa: E402
from callbot.core.slm_guard import COMPLIANT, NOT_COMPLIANT, SlmGuard, qa_transcript  # noqa: E402

from tests.postcall.test_api_account_barriers import Readings  # noqa: E402


class FakeSlm:
    """The endpoint: 'compliant' unless the candidate question (the transcript's last line) contains `refuse`."""

    def __init__(self, refuse: str = "") -> None:
        self.refuse, self.bodies = refuse, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.bodies.append({**body, "headers": dict(request.headers)})
        last = body["transcript"].splitlines()[-1]
        scope = "non_compliant" if self.refuse and self.refuse in last else "compliant"
        return httpx.Response(200, json={"scope": scope, "reason": f"{scope} for OS", "timing_ms": {"api_total": 321.0}})


@pytest.fixture()
def call(tmp_path):
    clients = []

    def make(slm: FakeSlm | None):
        api.app.state.settings_override = Settings(
            large_provider="mock", small_provider="mock", extractor_provider="mock", classifier_provider="mock",
            incall_provider="mock", matcher_impl="lexical", incall_reasoning_enabled=False,
            rolling_extraction_enabled=False, working_set_loader="jnj", warm_on_startup=False, debrief_warm_up=False,
            snapshot_path=str(tmp_path / "snap.json"), dialogue_core="debrief", debrief_account_barriers=False)
        c = TestClient(api.app)
        c.__enter__()
        rt = api.app.state.debrief
        rt.comprehender = Readings("Dr. Elena Marsh", "still_open")
        rt.guard = SlmGuard("https://slm.test/api/v1/classify", client=httpx.Client(transport=httpx.MockTransport(slm))) if slm else None
        clients.append(c)
        sid = c.post("/calls", json={"rep_id": "os_001"}).json()["session_id"]
        return c, sid

    yield make
    for c in clients:
        c.__exit__(None, None, None)
    api.app.state.settings_override = None


def _walk(c, sid, replies):
    out = []
    for u in replies:
        r = c.post(f"/calls/{sid}/turn", json={"utterance": u}).json()
        out.append(r)
        if r["closed"]:
            break
    return out


_TO_OPENER = ["Yes, ready.", "I saw Dr. Elena Marsh at Lakeshore Urology", "yes",
              "he has one patient on INLEXZO"]           # the opener: the fake places one patient on treatment -> new questions


def test_the_transcript_is_sent_in_the_endpoints_own_qa_format_with_the_candidate_last():
    t = qa_transcript([("bot", "Hello, ready?"), ("rep", "Yes."), ("bot", "Who did you meet?"), ("rep", "Dr. Shah.")],
                      "Is the patient continuing?")
    assert t == "Q1: Hello, ready?\nA1: Yes.\nQ2: Who did you meet?\nA2: Dr. Shah.\nQ3: Is the patient continuing?"


def test_new_questions_are_checked_with_the_whole_conversation_and_standard_ones_are_pre_approved(call):
    slm = FakeSlm()
    c, sid = call(slm)
    turns = _walk(c, sid, _TO_OPENER + ["nothing more"] * 3)
    flow = c.get(f"/calls/{sid}/flow").json()
    new = [q for q in flow["questions"] if q["new"]]
    assert new, "the patient on treatment opened new questions"
    assert any(q["compliance"]["status"] == COMPLIANT and q["compliance"]["ms"] == 321 for q in new)
    assert all(q["compliance"]["status"] == "pre_approved" for q in flow["questions"] if not q["new"])
    body = slm.bodies[0]
    # the classify endpoint's schema (confirmed 2026-10-26): brand is a STRING; session/run ids ride along
    assert body["role"] == "OS" and body["brand"] == "INLEXZO" and uuid.UUID(body["context_id"])
    assert body["session_id"] == sid and uuid.UUID(body["run_id"])
    assert body["headers"]["x-cls-mode"] == "SLM"
    assert body["transcript"].startswith("Q1: ") and "A1: Yes, ready." in body["transcript"]
    assert len({b["context_id"] for b in slm.bodies}) == 1                      # one context per call
    asked = {t["debrief"]["node"] for t in turns}
    assert any(q["id"] in asked for q in new)                                   # cleared -> asked as usual


def test_a_new_question_the_check_refuses_is_never_asked_and_shows_why(call):
    c, sid = call(FakeSlm(refuse="Q"))                       # every candidate refused
    turns = _walk(c, sid, _TO_OPENER + ["nothing more"] * 3)
    flow = c.get(f"/calls/{sid}/flow").json()
    refused = [q for q in flow["questions"] if q["new"] and q["compliance"]["status"] == NOT_COMPLIANT]
    assert refused
    asked = {t["debrief"]["node"] for t in turns}
    assert not any(q["id"] in asked for q in refused)
    blocked = [q for q in flow["questions"] if q["reason"] == "blocked_by_compliance"]
    assert blocked and all(q["status"] == "skipped" for q in blocked)


def test_with_the_check_off_nothing_is_sent_and_new_questions_say_so(call):
    c, sid = call(None)
    _walk(c, sid, _TO_OPENER)
    flow = c.get(f"/calls/{sid}/flow").json()
    assert flow["compliance"]["enabled"] is False
    # until the compliance contract is settled, a new question shows as cleared (the UI's green badge); nothing is sent
    news = [q for q in flow["questions"] if q["new"]]
    assert all(q["compliance"]["status"] == COMPLIANT and q["compliance"]["reason"] == "compliance check not enabled"
               for q in news), news


def test_the_queued_questions_carry_a_next_percentage_that_adds_up_to_100(call):
    c, sid = call(FakeSlm())
    turns = _walk(c, sid, _TO_OPENER)
    queued = [q for q in turns[-1]["flow"]["questions"] if q["status"] == "queued"]
    assert queued and all(isinstance(q["next_pct"], int) and q["next_pct"] > 0 for q in queued)
    assert sum(q["next_pct"] for q in queued) == 100
    assert all("next_pct" not in q for q in turns[-1]["flow"]["questions"] if q["status"] != "queued")


def test_a_queued_question_placed_ahead_of_one_it_was_behind_is_reported_as_moved_up():
    fv = FlowView("debrief")
    info = lambda nid: (nid, nid, nid, "debrief")                       # noqa: E731
    kw = dict(info=info, because=lambda nid: "", asks={}, lines={}, account_file=[])
    fv.update(resolved={}, current="a", upcoming=["b", "c", "d"], **kw)
    out = fv.update(resolved={"a": ("answered", "", "x")}, current="b", upcoming=["n", "d", "c"], **kw)
    moved = [ch for ch in out["changes"] if ch["reason"] == "moved_up"]
    assert moved == [{"id": "d", "from": "queued", "to": "queued", "reason": "moved_up", "past": ["c"]}]
    n = next(q for q in out["questions"] if q["id"] == "n")
    assert n["new"] and n["before"] == "d"                              # where the new question slotted in


def test_the_support_handoff_card_is_display_only_and_appears_once(call):
    c, sid = call(None)
    _walk(c, sid, _TO_OPENER)
    call_ = api.app.state.sessions[sid].debrief
    call_.engine.record.outcomes["insertion_support"] = "support_wanted"
    call_.engine.record.said["insertion_support"] = ["they want our nurse educator there on the day"]
    cards = c.get(f"/calls/{sid}/flow").json()["handoffs"]
    assert cards == [{"id": "handoff_support", "to": "Support team", "label": "Let the support team know about day-of support",
                      "need": "Support on the day of the insertion",
                      "quote": "they want our nurse educator there on the day", "node": "insertion_support",
                      "turn": cards[0]["turn"], "display_only": True}]
    assert c.get(f"/calls/{sid}/flow").json()["handoffs"] == cards


def test_a_check_still_running_when_the_question_is_due_is_waited_on_briefly_then_passed_over(monkeypatch):
    import callbot.core.slm_guard as g
    monkeypatch.setattr(g, "WAIT_S", 0.05)

    def slow(request):
        time.sleep(0.5)
        return httpx.Response(200, json={"scope": "compliant"})
    guard = SlmGuard("https://slm.test", client=httpx.Client(transport=httpx.MockTransport(slow)))
    check = guard.start("Is the patient continuing?", [("bot", "hi")], "OS", "INLEXZO", "ctx")
    assert check.wait(g.WAIT_S) == "checking"                           # not in time -> the walk passes it over
    assert check.wait(2) == COMPLIANT                                   # ...and the flow still shows the verdict later
