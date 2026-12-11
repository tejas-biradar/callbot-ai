"""Domain flow requests of 2026-09-29 (docs/postcall/DOMAIN_FLOW.md): barriers up front, the open question after them, the
follow-up budget, 'last time' only with proof, detection-engine records. Offline."""

from __future__ import annotations

import json

import pytest

from callbot.account_barriers import AccountBarrier, BarrierRepository
from callbot.postcall.engine import DebriefEngine
from callbot.postcall.inventory import Inventory
from callbot.postcall.policy import next_node
from callbot.core.record import Case, TurnReading, VisitRecord
from callbot.core.tree import DebriefTree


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


_NEWS = "it is still pending for one patient. Doctor has identified a patient who is eligible for Inlexzo"
_NEWS_BACK = "Noted - one patient is still pending, and the doctor has identified an eligible patient."


def _news(**kw) -> TurnReading:
    """The reviewer's call (2026-09-30): the answer to 'Any update?' gives the status AND a new eligible patient."""
    from callbot.core.record import PlacementReading
    base = dict(move="answers", outcome="still_open", about_patients=True, says_more=True, reflection=_NEWS_BACK,
                placement=PlacementReading(cases=[Case(who="a patient who is eligible for Inlexzo", phase="B", count=1)]))
    return TurnReading(**{**base, **kw})


def test_an_answer_up_front_that_tells_the_visit_is_said_back_and_the_walk_follows_it(tree, inv):
    eng = _engine(tree, inv, _news())
    line = eng.turn(_NEWS)
    rec = eng.record
    # the open question would ask for what was just said: taken with these words, never asked
    assert "opener_broad" in rec.taken and "opener_broad" not in rec.asked
    assert rec.said["opener_broad"] == [_NEWS] and _NEWS not in rec.unscripted
    # the next question is the one the NEW patient opens, built on what was heard
    assert eng._last[0] == "decision_status", eng._last
    # both parts are heard: the news (checked restatement), then the status that will be written
    assert line.startswith(_NEWS_BACK + " I'll note the prior authorization on the account's file as still open."), line
    assert "Anything else" not in line and "You mentioned" not in line, line
    assert rec.outcomes["account_barrier_1"] == "still_open"


def test_the_news_restatement_rejected_the_status_line_is_said_and_the_walk_still_follows_the_patient(tree, inv):
    eng = _engine(tree, inv, _news(reflection=""))
    line = eng.turn(_NEWS)
    assert line.startswith("Noted - still open.") and eng._last[0] == "decision_status", line


def test_a_status_only_answer_still_gets_the_open_question(tree, inv):
    eng = _engine(tree, inv, TurnReading(move="answers", outcome="still_open"))
    line = eng.turn("still pending with Blue Cross")
    assert "opener_broad" not in eng.record.taken and eng._last[0] == "opener_broad", line


def test_the_barriers_own_patients_are_not_visit_news(tree, inv):
    # a count the reply gives about the barrier's OWN patients is not a patient 'not mentioned before' (about_patients)
    eng = _engine(tree, inv, _news(about_patients=False, says_more=False, reflection=""))
    eng.turn("still pending for one of the two")
    assert "opener_broad" not in eng.record.taken and eng._last[0] == "opener_broad"


def test_an_adverse_event_in_the_answer_up_front_is_followed_up_first_and_the_open_question_is_not_asked(tree, inv):
    eng = _engine(tree, inv, TurnReading(move="answers", outcome="still_open", events=["adverse_event"]))
    eng.turn("still pending - and one of her patients had a bad reaction after the insertion")
    assert "opener_broad" in eng.record.taken
    assert eng._last[0] == tree.events["adverse_event"].node, eng._last


def test_at_the_end_position_the_open_question_is_never_taken(tree, inv):
    eng = DebriefEngine(tree, inv, _Reads(_news()), rep_name="Carlos Jones", seed=1)
    eng.record = _confirmed([B1], position="end")
    eng.record.asked += ["opener_broad"]
    eng.record.cases = [Case(who="x", phase="M", count=1)]
    eng.record.asked += [n for n in tree.branch_node_ids()]
    eng._next()
    if eng._last[0] == "account_barrier_1":
        eng.turn(_NEWS)
    assert eng.record.taken.count("opener_broad") == 0


def test_only_the_news_is_restated_the_status_words_are_cut_out():
    from callbot.core.comprehend import _without
    assert _without(_NEWS, "it is still pending for one patient") == \
        "Doctor has identified a patient who is eligible for Inlexzo"
    assert _without("Still pending, and she's got two new patients.", "still pending") == "and she's got two new patients."
    assert _without(_NEWS, "not in the reply at all") == _NEWS      # no proof: nothing is cut


# ---- the catch-all sweep says back only what RAISED a challenge ----

class _SweepLLM:
    """Hears the given words for the sweep; the challenge check answers BARRIER only for words that raise one."""
    model_id = "fake"

    def __init__(self, heard: str, barrier_when: str = "need", fail: bool = False):
        self.heard, self.barrier_when, self.fail = heard, barrier_when, fail

    def complete(self, system, messages, response_model=None):
        user = messages[-1]["content"]
        name = response_model.__name__ if response_model else ""
        if name == "HeardReading":
            return json.dumps({"rep_words": self.heard, "restated": "", "still_missing": "any other challenge", "gives": "PART"})
        if name == "OutcomeReading" and "NOTHING_RAISED" in system:
            if self.fail:
                raise RuntimeError("the reading failed")
            said = user.split('"')[1] if '"' in user else user
            return json.dumps({"outcome": "BARRIER" if self.barrier_when in said and "no " not in said.lower() else "NOTHING_RAISED"})
        return "{}"


def _sweep(tree, llm):
    from callbot.core.comprehend import Comprehender
    comp = Comprehender(llm, tree, cache_path=None, speaker=llm, memory=llm)
    convo = ["AI : Has an insertion been scheduled yet?", "REP: yes it has been scheduled, next couple of weeks",
             "AI : Is any day-of or prep support needed?", f"REP: {llm.heard.split(' ... ')[-1]}",
             "AI : How does the doctor think through options?", "REP: clinical trial first"]
    if " ... " in llm.heard:
        convo.insert(2, f"REP: {llm.heard.split(' ... ')[0]}")
    return comp.hear(convo, "challenge_sweep", "Are there any challenges that could affect the upcoming procedure?")


def test_the_sweep_never_says_back_no_problem_as_a_challenge(tree):
    # reviewer note (export eaf060): 'You said: "no they don't need any kind of support". Any other challenges ...?'
    h = _sweep(tree, _SweepLLM("no they don't need any kind of support"))
    assert h["gives"] == "NOTHING" and h["words"] == ""


def test_the_sweep_still_builds_on_a_real_challenge(tree):
    # export 18fe37: 'yes they need day of support for the insertion' - a need the account has
    h = _sweep(tree, _SweepLLM("yes they need day of support for the insertion"))
    assert h["gives"] == "PART" and h["words"] == "yes they need day of support for the insertion"


def test_the_sweep_keeps_only_the_passages_that_raise_a_challenge(tree):
    h = _sweep(tree, _SweepLLM("yes it has been scheduled, next couple of weeks ... they need day of support"))
    assert h["words"] == "they need day of support", h


def test_a_failed_challenge_check_asks_the_plain_sweep(tree):
    h = _sweep(tree, _SweepLLM("yes they need day of support for the insertion", fail=True))
    assert h["gives"] == "NOTHING"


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
    from callbot.core.record import OnFile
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
    # the broad opener answered with something else entirely ('it was about educating the nurse care coordinators',
    # frustrated transcript 6): nothing placed, no flag - the patients question is asked once, never assumed
    plain = _confirmed([], cases=[])
    plain.asked.append("opener_broad")
    assert next_node(plain, tree) == "patients_check"
    plain.asked.append("patients_check")
    assert next_node(plain, tree) != "patients_check"
    # an opener that DID say where things stand (patients placed, or 'no current patients') is not asked again
    said = _confirmed([], cases=[Case(who="on treatment", phase="M", count=1)])
    said.asked.append("opener_broad")
    assert next_node(said, tree) != "patients_check"
    none = _confirmed([], cases=[])
    none.flags = ["no_current_patients"]
    none.asked.append("opener_broad")
    assert next_node(none, tree) != "patients_check"
