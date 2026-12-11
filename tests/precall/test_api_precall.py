"""Integration: the PRE-CALL prep over HTTP (`/precalls`, PRECALL_ENABLED=true). Offline: what each reply is read as is
scripted, so the test exercises the wiring and the walk - greet, roster check, the brief from the mock history and the
account's barriers, the goal question, skipping what the rep already said, the plan read back and saved."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

import callbot.apps.api as api  # noqa: E402
from callbot.config import Settings  # noqa: E402
from callbot.core.record import Filed, IdentityReading, MatchReading, MoveReading  # noqa: E402


class ScriptedReadings:
    """Stands in for the Comprehender's readings the prep uses."""

    def __init__(self) -> None:
        self._pool = ThreadPoolExecutor(max_workers=8)
        self.routed: list[dict] = []

    def events(self, question, reply, followed_up=(), earlier=None):
        return ["adverse_event"] if "reaction" in reply.lower() else []

    def move(self, question, reply, known="", topic=""):
        low = reply.lower()
        if "weather" in low:
            return MoveReading(move="off_topic")
        if "go ahead" in low:
            return MoveReading(move="resume")
        return MoveReading(move="answers")

    def waits(self, reply):
        return reply.lower().startswith("hold on")

    def identity(self, question, reply):
        low = reply.lower()
        if "marsh" in low:
            return IdentityReading(hcp_name="Dr. Elena Marsh", last_name="Marsh", has_first_and_last_name=True)
        if "nobody" in low:
            return IdentityReading(hcp_name="Dr. Nobody Here", last_name="Here", has_first_and_last_name=True)
        if "hayes" in low:
            return IdentityReading(hcp_name="Dr. Franklin Hayes", last_name="Hayes", has_first_and_last_name=True)
        return IdentityReading()

    def match_reply(self, doctor, account, location, reply):
        return MatchReading(verdict="CONFIRMS" if reply.lower().startswith("yes") else "REJECTS_NO_DETAIL")

    def outcome(self, node, question, reply, options=None):
        low = reply.lower()
        options = options or node.outcomes
        if "details" in options:
            return "details" if "detail" in low else ("plan" if "plan" in low else "")
        if "yes" in options:
            return "yes" if low.startswith(("yes", "sure")) else ("no" if low.startswith("no") else "")
        if "needs" in options:
            return "none" if low.startswith("no") else "needs"
        if "done" in options:
            return "done" if low.startswith(("no", "that's it")) else "more"
        if "reported" in options:
            return "reported"
        return ""

    def _route_raw(self, topics, reply, said_before=""):
        self.routed.append(dict(topics))
        low, out = reply.lower(), []
        for k, v in topics.items():
            if k == "support_needed" and "msl" in low:
                out.append(Filed(node=k, quote=reply))
            if k.startswith("file:") and "maureen" in low and "maureen" in v.lower():
                out.append(Filed(node=k, quote=reply))
            # 'this' points at what the bot had just read out (the routing is given that line)
            if k.startswith("barrier:") and " this" in low and "prior authorization" in said_before.lower() \
                    and "prior authorization" in v.lower():
                out.append(Filed(node=k, quote=reply))
        return out

    def acts_on(self, item, words, said_before=""):
        return "approved" not in words.lower()          # 'it got approved' only reports; anything else acts on it

    def as_action(self, words, about="", already=()):
        low = words.lower()
        if already and "this" in low:
            return "none", ""                            # nothing beyond the item it pointed at
        if "eliguible" in low:
            return "ok", "check whether there are any new eligible patients"
        if "benefits verification moving" in low:
            return "ok", "get the eligible patient's benefits verification moving"
        return "fail", ""

    def _makes_pointless(self, filed):
        return True

    def _ends_call(self, question, reply):
        return True

    def summarise(self, topic, words):
        return ""


@pytest.fixture()
def client(tmp_path):
    api.app.state.settings_override = Settings(
        large_provider="mock", small_provider="mock", extractor_provider="mock", classifier_provider="mock",
        incall_provider="mock", matcher_impl="lexical", incall_reasoning_enabled=False,
        rolling_extraction_enabled=False, working_set_loader="jnj", warm_on_startup=False,
        snapshot_path=str(tmp_path / "snap.json"), dialogue_core="legacy", precall_enabled=True,
        debrief_barrier_state=str(tmp_path / "barriers.json"), debrief_warm_up=False)
    with TestClient(api.app) as c:
        fake = ScriptedReadings()
        api.app.state.precall.comprehender = fake
        c.fake = fake
        yield c
    api.app.state.settings_override = None


def _start(c, rep="os_001"):
    r = c.post("/precalls", json={"rep_id": rep, "client": "test"}).json()
    assert "next visit" in r["greeting"].lower()
    return r["session_id"]


def _say(c, sid, text):
    r = c.post(f"/precalls/{sid}/turn", json={"utterance": text})
    assert r.status_code == 200, r.text
    return r.json()


def test_a_prep_with_history_briefs_plans_and_saves(client):
    sid = _start(client)
    r = _say(client, sid, "yes, I'm seeing Dr. Marsh this afternoon")
    assert "Elena Marsh" in r["reply"] and "Lakeshore" in r["reply"] and r["debrief"]["node"] == "id_confirm_match"
    r = _say(client, sid, "yes that's her")
    brief = r["reply"]
    # the brief: last visit (the mock history) - patients first, what is coming up, what the rep promised
    assert "On your last visit" in brief and "2 patients on INLEXZO" in brief and "Coming up:" in brief, brief
    assert "brief read from: mock history" in " ".join(r["debrief"]["notes"])
    if r["debrief"]["node"] == "brief":                       # more on file than was said: details on request
        r = _say(client, sid, "let's plan")
    assert r["debrief"]["node"] == "visit_goal", r
    # the goal names Maureen: that open item goes on the plan and is not offered again
    r = _say(client, sid, "get the eligible patient scheduled and see Maureen about the benefits verification")
    # the goal names Maureen: that open item is COVERED by the rep's own words - not offered again, not copied onto the plan
    state = client.get(f"/precalls/{sid}").json()
    maureen = next(i["id"] for i in state["brief"] if "Maureen" in i["text"])
    assert maureen in state.get("covered", [maureen]) or r["debrief"]["node"] != "followup_items"
    if r["debrief"]["node"] == "followup_items":
        assert "Maureen" not in r["reply"], r["reply"]
    asked = []
    for _ in range(6):
        if r["closed"] or r["debrief"]["node"] == "close":
            break
        asked.append(r["debrief"]["node"])
        r = _say(client, sid, {"followup_items": "yes", "meeting_who": "yes",
                               "support_needed": "no, nothing needed"}.get(r["debrief"]["node"], "ok"))
    assert "visit_goal" not in asked and len(asked) <= 2, asked          # the budget: goal + at most 2 more
    # no faithful to-do could be made of this goal (the fake model): it is read back as the rep's own words
    assert r["debrief"]["node"] == "close" and "For Doctor Marsh, you said:" in r["reply"], r["reply"]
    assert "get the eligible patient scheduled" in r["reply"]
    r = _say(client, sid, "no that's it")
    assert r["closed"] and "Good luck" in r["reply"] or "good visit" in r["reply"].lower()
    end = client.post(f"/precalls/{sid}/end").json()
    assert end["written"] and end["hcp_id"] == "hcp_us_01"
    kinds = [p["kind"] for p in end["plan"]]
    assert kinds[0] == "goal"
    md = client.get(f"/precalls/{sid}/export?fmt=md").text
    assert md.startswith("# Pre-call prep") and "Dr. Elena Marsh" in md


def test_a_question_already_answered_is_not_asked(client):
    sid = _start(client)
    _say(client, sid, "yes, Dr. Marsh")
    r = _say(client, sid, "yes")
    if r["debrief"]["node"] == "brief":
        r = _say(client, sid, "let's plan")
    r = _say(client, sid, "get the patient scheduled, and I'm bringing the MSL along")
    asked = [r["debrief"]["node"]]
    for _ in range(5):
        if r["closed"] or r["debrief"]["node"] == "close":
            break
        r = _say(client, sid, "no")
        asked.append(r["debrief"]["node"])
    assert "support_needed" not in asked, asked


def test_first_visit_nothing_on_file_goes_straight_to_the_goal(client):
    # Dr. Hayes: no history, and the account's only barrier is the reimbursement team's (never spoken to a rep)
    sid = _start(client, "os_003")
    r = _say(client, sid, "yes, Dr. Franklin Hayes")
    r = _say(client, sid, "yes")
    assert "don't have earlier notes" in r["reply"] and r["debrief"]["node"] == "visit_goal", r["reply"]


def test_a_name_not_in_the_roster_is_asked_once_more_then_prepped_without_notes(client):
    sid = _start(client)
    r = _say(client, sid, "yes, Dr. Nobody Here")
    assert r["debrief"]["node"] == "id_not_found", r["reply"]
    r = _say(client, sid, "Dr. Nobody Here again")
    assert "don't have earlier notes" in r["reply"] and r["debrief"]["node"] == "visit_goal"
    for text in ("check the account", "no"):
        r = _say(client, sid, text)
    end = client.post(f"/precalls/{sid}/end").json()
    assert end["written"] is False and end["hcp_id"] is None        # nobody's file is written


def test_after_a_pause_at_the_greeting_the_reply_is_read_as_who(client):
    sid = _start(client)
    r = _say(client, sid, "hold on a sec")
    assert r["debrief"]["node"] == "pause"
    r = _say(client, sid, "ok I'm back, seeing Dr. Marsh")
    assert r["debrief"]["node"] == "id_confirm_match" and "Elena Marsh" in r["reply"], r


def test_hold_on_keeps_the_question(client):
    sid = _start(client)
    _say(client, sid, "yes, Dr. Marsh")
    r = _say(client, sid, "yes")
    if r["debrief"]["node"] == "brief":
        r = _say(client, sid, "let's plan")
    r = _say(client, sid, "hold on a sec")
    assert r["debrief"]["node"] == "pause"
    r = _say(client, sid, "ok go ahead")
    assert r["debrief"]["node"] == "visit_goal", r


def test_an_adverse_event_is_followed_up_and_routed(client):
    sid = _start(client)
    _say(client, sid, "yes, Dr. Marsh")
    r = _say(client, sid, "yes")
    if r["debrief"]["node"] == "brief":
        r = _say(client, sid, "let's plan")
    r = _say(client, sid, "check on the patient who had a bad reaction last week")
    assert r["ae_routed"] and r["debrief"]["node"] == "ae_reported", r


def test_off_when_not_enabled(tmp_path):
    api.app.state.settings_override = Settings(
        large_provider="mock", small_provider="mock", extractor_provider="mock", classifier_provider="mock",
        incall_provider="mock", working_set_loader="jnj", warm_on_startup=False, snapshot_path=str(tmp_path / "s.json"),
        precall_enabled=False)
    try:
        with TestClient(api.app) as c:
            assert c.post("/precalls", json={"rep_id": "os_001"}).status_code == 503
    finally:
        api.app.state.settings_override = None


def test_pre_and_post_call_run_one_after_another_on_one_server(tmp_path):
    """Both routes live in ONE server: a debrief (/calls), then a prep (/precalls), then a debrief again - no restart."""
    from callbot.core.record import TurnReading

    class DebriefReadings:
        def read(self, node_id, question, reply, record):
            if node_id == "greet_ready":
                return TurnReading(outcome="yes")
            return TurnReading()

    api.app.state.settings_override = Settings(
        large_provider="mock", small_provider="mock", extractor_provider="mock", classifier_provider="mock",
        incall_provider="mock", matcher_impl="lexical", incall_reasoning_enabled=False, rolling_extraction_enabled=False,
        working_set_loader="jnj", warm_on_startup=False, snapshot_path=str(tmp_path / "snap.json"),
        dialogue_core="debrief", precall_enabled=True, debrief_warm_up=False,
        debrief_barrier_state=str(tmp_path / "barriers.json"))
    try:
        with TestClient(api.app) as c:
            api.app.state.debrief.comprehender = DebriefReadings()
            api.app.state.precall.comprehender = ScriptedReadings()
            assert c.get("/health").json()["precall"] is True
            post = c.post("/calls", json={"rep_id": "os_001"}).json()
            assert c.post(f"/calls/{post['session_id']}/turn", json={"utterance": "yes"}).status_code == 200
            pre = c.post("/precalls", json={"rep_id": "os_001"}).json()
            r = c.post(f"/precalls/{pre['session_id']}/turn", json={"utterance": "yes, Dr. Marsh"}).json()
            assert r["debrief"]["node"] == "id_confirm_match"
            assert c.post(f"/calls/{post['session_id']}/end").status_code == 200
            assert c.post(f"/precalls/{pre['session_id']}/end").status_code == 200
            again = c.post("/calls", json={"rep_id": "os_001"}).json()
            assert again["greeting"]
    finally:
        api.app.state.settings_override = None


def test_this_after_the_details_puts_that_item_on_the_plan_and_the_ending_says_what_was_added(client):
    """The reviewer's call (export f0ff1f): 'I'll just get the info about this' right after the PA was read out meant the
    PA - it goes on the plan as a to-do; the vague words are not read back; the addition at the end is said back."""
    sid = _start(client)
    _say(client, sid, "yes, Dr. Marsh")
    r = _say(client, sid, "yes")
    assert r["debrief"]["node"] == "brief"
    r = _say(client, sid, "want the details as well")
    assert "Blue Cross prior authorization" in r["reply"] and r["debrief"]["node"] == "visit_goal", r["reply"]
    r = _say(client, sid, "I'll just get the info about this as well real quick")
    for _ in range(4):
        if r["debrief"]["node"] == "close":
            break
        r = _say(client, sid, "no")
    recap = r["reply"]
    assert "check on the Blue Cross prior authorization" in recap, recap
    assert "about this as well" not in recap, recap                  # the vague words are not the plan
    r = _say(client, sid, "yes will check whetehr they ahve any new eliguible patient as well")
    assert r["closed"] and r["reply"].startswith("Added: check whether there are any new eligible patients."), r["reply"]
    assert "Your plan for Doctor Marsh:" in r["reply"] and "Good luck" in r["reply"]


def test_a_goal_restated_as_a_todo_and_a_status_report_is_not_a_todo(client):
    sid = _start(client)
    _say(client, sid, "yes, Dr. Marsh")
    r = _say(client, sid, "yes")
    if r["debrief"]["node"] == "brief":
        r = _say(client, sid, "let's plan")
    r = _say(client, sid, "get the eligible patient's benefits verification moving, and Maureen said it got approved")
    for _ in range(4):
        if r["debrief"]["node"] == "close":
            break
        r = _say(client, sid, "no")
    assert "Your plan for Doctor Marsh: get the eligible patient's benefits verification moving" in r["reply"], r["reply"]
    assert "meet the office manager" not in r["reply"]                # Maureen's item was only REPORTED: not a to-do



def test_not_seeing_the_contact_keeps_the_plan_and_a_todo_naming_them_raises_no_question(client):
    """'not this time' to 'will you see <contact>?' only means no meeting is added: the items the rep accepted stay. And a
    to-do that already names its contact ('meet ... Maureen') raises no question about her."""
    sid = _start(client)
    _say(client, sid, "yes, Dr. Marsh")
    r = _say(client, sid, "yes")
    if r["debrief"]["node"] == "brief":
        r = _say(client, sid, "let's plan")
    r = _say(client, sid, "get the patient started")
    assert r["debrief"]["node"] == "followup_items", r
    r = _say(client, sid, "yes")                                  # the insertion (navigator, Angela) and Maureen's BV
    assert r["debrief"]["node"] == "meeting_who" and "Angela" in r["reply"], r["reply"]
    _say(client, sid, "no, not this time")
    plan = [p["text"] for p in client.get(f"/precalls/{sid}").json()["plan"]]
    assert any("insertion" in p for p in plan) and any("Maureen" in p for p in plan), plan
    assert not any(p.startswith("see ") for p in plan), plan


def test_every_prep_response_carries_the_question_flow_for_a_ui(client):
    """The `flow` block: the queue at the start, the brief's items with who logged them and
    when they were said, questions opened by what is on file marked NEW, and plan entries added this turn."""
    r = client.post("/precalls", json={"rep_id": "os_001", "client": "test"}).json()
    sid, flow = r["session_id"], r["flow"]
    assert {"visit_goal", "close"} <= {q["id"] for q in flow["questions"]} and flow["turn"] == 0
    assert next(q for q in flow["questions"] if q["id"] == "visit_goal")["sentence"] == "What you want out of this visit"
    _say(client, sid, "yes, I'm seeing Dr. Marsh this afternoon")
    r = _say(client, sid, "yes that's her")
    f = r["flow"]
    said = [a for a in f["account_file"] if a["this_turn"]]
    assert said and all(a["spoken"] and a["who"] for a in said), f["account_file"]
    assert next(q for q in f["questions"] if q["id"] == "id_who")["status"] == "skipped"     # named with 'ready?'
    if r["debrief"]["node"] == "brief":
        r = _say(client, sid, "let's plan")
    r = _say(client, sid, "get the eligible patient scheduled")
    assert any(p["kind"] == "goal" for p in r["flow"]["plan_added"])
    for _ in range(6):
        if r["closed"]:
            break
        r = _say(client, sid, "no")
    assert r["closed"] and not [q for q in r["flow"]["questions"] if q["status"] in ("queued", "current")]
    assert not any(p["new"] for p in r["flow"]["plan"]) or r["flow"]["plan_added"]
