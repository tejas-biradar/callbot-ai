"""Domain flow requests of 2026-09-29 (docs/DOMAIN_FLOW.md): barriers up front, the open question after them, the
follow-up budget, 'last time' only with proof, detection-engine records. Offline."""

from __future__ import annotations

import json

import pytest

from callbot.account_barriers import AccountBarrier, BarrierRepository
from callbot.debrief.engine import DebriefEngine
from callbot.debrief.inventory import Inventory
from callbot.debrief.policy import next_node
from callbot.debrief.record import Case, TurnReading, VisitRecord
from callbot.debrief.tree import DebriefTree


@pytest.fixture(scope="module")
def tree() -> DebriefTree:
    return DebriefTree.load()


@pytest.fixture(scope="module")
def inv() -> Inventory:
    return Inventory.load()


def _confirmed(barriers=(), position="start", cases=(), budget=0) -> VisitRecord:
    r = VisitRecord(rep_name="Carlos Jones", ready=True)
    for n in ("greet_ready", "id_who", "id_lookup", "id_confirm_match"):
        r.asked.append(n)
        r.said.setdefault(n, []).append("ok")
    r.identity.hcp_name, r.identity.has_first_and_last_name, r.identity.confirmed = "Dr. Elena Marsh", True, True
    r.account_barriers = [dict(b) for b in barriers]
    r.barrier_position = position
    r.cases = list(cases)
    r.max_followups = budget
    return r


B1 = {"slot": 1, "id": "b1", "say": "the Blue Cross prior authorization pending for the first two patients",
      "mine": True, "last": True, "about_doctor": False, "when": "in September", "label": "the prior authorization"}
B2 = {"slot": 2, "id": "b2", "say": "cystoscopy slots booked about six weeks out", "mine": False, "about_doctor": False,
      "label": "the scheduling capacity"}


# ---- barriers up front ----

def test_the_barrier_comes_right_after_the_identity_before_the_open_question(tree):
    r = _confirmed([B1])
    assert next_node(r, tree) == "account_barrier_1"
    r.asked.append("account_barrier_1")
    assert next_node(r, tree) == "opener_broad"


def test_at_the_end_position_nothing_changes(tree):
    assert next_node(_confirmed([B1], position="end"), tree) == "opener_broad"


def test_only_one_barrier_up_front_the_second_at_the_end(tree):
    r = _confirmed([B1, B2])
    assert next_node(r, tree) == "account_barrier_1"
    r.asked += ["account_barrier_1", "opener_broad"]
    r.said["account_barrier_1"] = ["still pending"]
    order = []
    while (nxt := next_node(r, tree)) and nxt != "close" and len(order) < 40:
        order.append(nxt)
        r.asked.append(nxt)
    assert "account_barrier_2" in order and order.count("account_barrier_1") == 0


def test_nothing_up_front_on_an_identity_we_are_not_sure_of(tree):
    r = _confirmed([B1])
    r.identity.match_rejected = True
    assert next_node(r, tree) != "account_barrier_1"


@pytest.mark.parametrize("b,start", [
    ({**B1}, "Last time you logged the Blue Cross"),
    ({**B1, "last": False}, "Before we start - in September you logged the Blue Cross"),
    ({**B1, "mine": False, "last": False}, "Before we start - the account's file has the Blue Cross"),
    ({**B1, "mine": False, "last": False, "detected": True}, "Before we start - the account's file flags the Blue Cross"),
])
def test_last_time_only_with_proof_the_accounts_file_otherwise_and_a_detection_is_a_question(tree, inv, b, start):
    eng = DebriefEngine(tree, inv, None, rep_name="Carlos Jones", seed=1)
    eng.record = _confirmed([b])
    line, _ = eng._say("account_barrier_1")
    assert line.split(". ", 1)[-1].startswith(start) or line.startswith(start), line
    if b.get("detected"):
        assert line.endswith("Is that the case there?") and "you logged" not in line
    if not b.get("mine"):
        assert "you logged" not in line.lower()


def test_the_open_question_follows_the_barrier(tree):
    r = _confirmed([B1])
    r.asked.append("account_barrier_1")
    ws = tree.wordings("opener_broad", r.present(), r)
    assert ws and all(w.startswith("Anything else") for w in ws)
    plain = _confirmed([])
    assert all(not w.startswith("Anything else") for w in tree.wordings("opener_broad", plain.present(), plain))


class _Reads:
    def __init__(self, reading):
        self.reading = reading

    def read(self, node_id, question, reply, record):
        return self.reading


def _engine(tree, inv, reading, barriers=(B1,)) -> DebriefEngine:
    eng = DebriefEngine(tree, inv, _Reads(reading), rep_name="Carlos Jones", seed=1)
    eng.record = _confirmed(barriers)
    eng._next()                                       # asks the barrier up front
    assert eng._last[0] == "account_barrier_1"
    return eng


def test_a_reply_up_front_with_no_status_is_deferred_never_no_update_and_comes_back_once_before_the_close(tree, inv):
    eng = _engine(tree, inv, TurnReading(move="more_info"))
    line = eng.turn("yeah so we covered a lot, she's got two new patients she's looking at")
    rec = eng.record
    assert "account_barrier_1" in rec.barrier_deferred and "account_barrier_1" not in rec.outcomes
    assert eng._last[0] == "opener_broad" and "Coming back to my question" not in line
    rec.asked.append("opener_broad")
    order = []
    while (nxt := next_node(rec, tree)) and nxt != "close" and len(order) < 40:
        order.append(nxt)
        rec.asked.append(nxt)
    assert order.count("account_barrier_1") == 1 and order[-1] == "account_barrier_1"
    rec.asked.pop()
    back, _ = eng._say("account_barrier_1")
    assert back.startswith("Coming back to the prior authorization"), back


def test_a_stated_status_up_front_is_said_back_and_then_the_open_question(tree, inv):
    eng = _engine(tree, inv, TurnReading(move="answers", outcome="still_open"))
    line = eng.turn("still with Blue Cross")
    assert eng.record.outcomes["account_barrier_1"] == "still_open"
    assert line.startswith("Noted - still open.") and "Anything else" in line, line


class _Rechecks(_Reads):
    def outcome(self, node, question, words, options=None):
        return "resolved" if "came through" in words else ""

    def about_item(self, item, words):
        return True


def test_a_later_status_in_the_call_replaces_the_early_one_and_is_said_back(tree, inv):
    eng = DebriefEngine(tree, inv, _Rechecks(TurnReading()), rep_name="Carlos Jones", seed=1)
    rec = eng.record = _confirmed([B1])
    rec.asked += ["account_barrier_1", "opener_broad"]
    rec.outcomes["account_barrier_1"] = "still_open"
    rec.barrier_answer_at["account_barrier_1"] = 2
    rec.convo = ["AI : any update?", "REP: still pending", "AI : anything else?", "REP: oh and the PA came through this morning"]
    eng._recheck_barriers()
    assert rec.outcomes["account_barrier_1"] == "resolved"
    assert rec.say_back and rec.say_back[-1]["node"] == "account_barrier_1"


def test_the_counts_are_not_read_back_before_anything_else(tree, inv):
    from callbot.debrief.record import OnFile
    eng = DebriefEngine(tree, inv, None, rep_name="Carlos Jones", seed=1)
    eng.record = _confirmed([B1])
    eng.record.on_file = OnFile(identified=5, started=1, counts_as_of="2099-01-01", as_of="2099-01-01")
    eng.record.asked.append("account_barrier_1")
    assert eng._file_prefix("opener_broad") == ""


# ---- the follow-up budget ----

def test_the_budget_asks_level_one_questions_first_then_stops_and_logs_what_it_cut(tree):
    r = _confirmed([], cases=[Case(who="on treatment", phase="M", count=1), Case(who="being evaluated", phase="U", count=1)],
                   budget=2)
    r.asked.append("opener_broad")
    order = []
    while (nxt := next_node(r, tree)) and nxt != "close" and len(order) < 40:
        order.append(nxt)
        r.asked.append(nxt)
    counted = [n for n in order if not tree.node(n).ask_always]
    assert len(counted) == 2 and all(tree.node(n).level == 1 for n in counted), order
    assert r.cut, "what the budget left out is logged"


def test_no_budget_means_the_walk_is_unchanged(tree):
    a = _confirmed([], cases=[Case(who="on treatment", phase="M", count=1)])
    b = _confirmed([], cases=[Case(who="on treatment", phase="M", count=1)], budget=0)
    for r in (a, b):
        r.asked.append("opener_broad")
    walk = []
    for r in (a, b):
        seq = []
        while (nxt := next_node(r, tree)) and nxt != "close" and len(seq) < 40:
            seq.append(nxt)
            r.asked.append(nxt)
        walk.append(seq)
    assert walk[0] == walk[1] and len(walk[0]) > 2


# ---- detection-engine records and sources ----

def _repo(tmp_path, **kw) -> BarrierRepository:
    seed = tmp_path / "seed.json"
    b = {"id": "d1", "account": "acct_a", "category": "prior_auth", "say": "PAs pending with the main payer",
         "as_of": "2099-01-01", "source": "detection engine", "status": "open", **kw}
    seed.write_text(json.dumps({"product_id": "brand_inlexzo", "barriers": [b]}), encoding="utf-8")
    return BarrierRepository(seed)


def test_a_detection_is_spoken_only_when_reviewed_or_confident(tmp_path):
    from datetime import date
    today = date(2099, 1, 2)
    assert [b.id for b in _repo(tmp_path, reviewed=True).for_visit("acct_a", "brand_inlexzo", "h", "r", today)] == ["d1"]
    assert [b.id for b in _repo(tmp_path, confidence=0.95).for_visit("acct_a", "brand_inlexzo", "h", "r", today)] == ["d1"]
    assert _repo(tmp_path, confidence=0.5).for_visit("acct_a", "brand_inlexzo", "h", "r", today) == []


def test_an_unknown_source_is_never_spoken():
    assert not AccountBarrier(id="x", account_id="a", say="something", source="scraped website").speakable()
    assert AccountBarrier(id="x", account_id="a", say="something", source="account manager").speakable()


def test_every_you_logged_wording_needs_the_reps_own_note(tree):
    for nid in ("account_barrier_1", "account_barrier_2"):
        node = tree.node(nid)
        for w, spec in node.builds_on.items():
            if "you logged" in w.lower():
                needs = " ".join(spec["needs"])
                assert f"barrier:{nid[-1]}_mine" in needs or f"barrier:{nid[-1]}_last" in needs, w
                assert f"not:barrier:{nid[-1]}_mine" not in needs, w


class _VagueLater(_Rechecks):
    def outcome(self, node, question, words, options=None):
        return "partly_resolved"


def test_a_later_bare_mention_does_not_overwrite_the_status_given_up_front(tree, inv):
    eng = DebriefEngine(tree, inv, _VagueLater(TurnReading()), rep_name="Carlos Jones", seed=1)
    rec = eng.record = _confirmed([B1])
    rec.asked += ["account_barrier_1", "opener_broad"]
    rec.outcomes["account_barrier_1"] = "still_open"
    rec.barrier_answer_at["account_barrier_1"] = 2
    rec.convo = ["AI : any update?", "REP: still pending", "AI : any challenges?", "REP: the PA thing came up again"]
    eng._recheck_barriers()
    assert rec.outcomes["account_barrier_1"] == "still_open" and not rec.say_back



def test_after_the_open_question_an_empty_patient_picture_is_asked_once_never_assumed(tree):
    r = _confirmed([B1])
    r.asked += ["account_barrier_1", "opener_broad"]
    assert next_node(r, tree) == "patients_check"
    r.asked.append("patients_check")
    assert next_node(r, tree) != "patients_check"
    placed = _confirmed([B1], cases=[Case(who="on treatment", phase="M", count=1)])
    placed.asked += ["account_barrier_1", "opener_broad"]
    assert next_node(placed, tree) != "patients_check"
    plain = _confirmed([], cases=[])
    plain.asked.append("opener_broad")
    assert next_node(plain, tree) != "patients_check"       # the broad opener already asks about patients
