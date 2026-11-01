"""Barriers DOCUMENTED at an account, brought up by the debrief (docs/ACCOUNT_BARRIERS.md). Offline."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from callbot.account_barriers import BarrierRepository
from callbot.postcall.engine import DebriefEngine, fold, question_for
from callbot.postcall.inventory import Inventory
from callbot.postcall.policy import next_node
from callbot.core.record import Case, TurnReading, VisitRecord
from callbot.core.tree import DebriefTree

TODAY = date.today()


def _d(days_ago: int) -> str:
    return (TODAY - timedelta(days=days_ago)).isoformat()


@pytest.fixture(scope="module")
def tree() -> DebriefTree:
    return DebriefTree.load()


@pytest.fixture(scope="module")
def inv() -> Inventory:
    return Inventory.load()


def _repo(tmp_path, barriers, state=None) -> BarrierRepository:
    seed = tmp_path / "seed.json"
    seed.write_text(json.dumps({"product_id": "brand_inlexzo", "barriers": barriers}), encoding="utf-8")
    return BarrierRepository(seed, state)


def _b(bid, **kw):
    base = {"id": bid, "account": "acct_a", "category": "prior_auth", "documented": "CRM text", "say": f"{bid} still pending",
            "as_of": _d(10), "logged_by": "os_001", "source": "rep call note", "status": "open"}
    return {**base, **kw}


# ---- the repository: what a visit may raise ----

def test_only_open_fresh_speakable_barriers_for_this_account_and_doctor_are_offered(tmp_path):
    repo = _repo(tmp_path, [
        _b("ok"),
        _b("stale", as_of=_d(400)),
        _b("past_review", review_by=_d(1)),
        _b("resolved", status="resolved"),
        _b("frm", source="field reimbursement manager"),                 # firewalled from sales until compliance rules
        _b("pref", category="clinical_preference"),                        # never read to a rep as something to overcome
        _b("unsaid", say=""),                                              # nothing checked to say: never raised
        _b("other_doc", hcp="hcp_other"),
        _b("other_acct", account="acct_b"),
    ])
    got = [b.id for b in repo.for_visit("acct_a", "brand_inlexzo", "hcp_1", "os_001")]
    assert got == ["ok"]


def test_this_doctors_barrier_comes_first_then_the_one_raised_least_recently(tmp_path):
    repo = _repo(tmp_path, [_b("acct_new", as_of=_d(2)), _b("acct_old", as_of=_d(30)), _b("mine", hcp="hcp_1", as_of=_d(60))])
    assert [b.id for b in repo.for_visit("acct_a", "brand_inlexzo", "hcp_1", "os_001")] == ["mine", "acct_new", "acct_old"]
    repo.record("acct_new", {"date": TODAY.isoformat(), "rep_id": "os_002", "outcome": "still_open"})
    # raised today: the other account barrier now comes before it (a third barrier is not starved by a cap of one)
    assert [b.id for b in repo.for_visit("acct_a", "brand_inlexzo", "hcp_1", "os_001")] == ["mine", "acct_old", "acct_new"]


def test_an_answer_puts_it_on_cooldown_for_that_rep_only_and_still_open_keeps_it_fresh(tmp_path):
    repo = _repo(tmp_path, [_b("x", as_of=_d(170))])
    repo.record("x", {"date": TODAY.isoformat(), "rep_id": "os_001", "outcome": "no_update", "next_visit": True})
    assert repo.for_visit("acct_a", "brand_inlexzo", "hcp_1", "os_001") == []
    assert [b.id for b in repo.for_visit("acct_a", "brand_inlexzo", "hcp_1", "os_002")] == ["x"]
    # confirmed still open today: fresh again, even though it was logged long ago
    repo2 = _repo(tmp_path, [_b("y", as_of=_d(300))])
    assert repo2.for_visit("acct_a", "brand_inlexzo", "hcp_1", "os_001") == []
    repo2.record("y", {"date": _d(5), "rep_id": "os_002", "outcome": "still_open"})
    assert [b.id for b in repo2.for_visit("acct_a", "brand_inlexzo", "hcp_1", "os_001")] == ["y"]


def test_only_the_rep_who_logged_it_closes_it_and_every_update_survives_a_restart(tmp_path):
    state = tmp_path / "state.json"
    repo = _repo(tmp_path, [_b("mine", logged_by="os_001"), _b("theirs", logged_by="", source="account manager")], state)
    assert repo.record("mine", {"date": TODAY.isoformat(), "rep_id": "os_001", "outcome": "resolved"}).status == "resolved"
    assert repo.record("theirs", {"date": TODAY.isoformat(), "rep_id": "os_001", "outcome": "resolved"}).status == "reported_resolved"
    again = BarrierRepository(tmp_path / "seed.json", state)             # a restart
    recs = {b.id: b for b in again.for_account("acct_a")}
    assert recs["mine"].status == "resolved" and recs["theirs"].status == "reported_resolved"
    assert recs["theirs"].history[0]["rep_id"] == "os_001"
    assert again.for_visit("acct_a", "brand_inlexzo", "hcp_1", "os_001") == []     # neither is raised again


def test_what_a_caller_reads_is_a_copy(tmp_path):
    repo = _repo(tmp_path, [_b("x")])
    repo.for_account("acct_a")[0].status = "resolved"
    assert repo.for_account("acct_a")[0].status == "open"


# ---- the walk: where it is raised, and when not at all ----

def _identified(barriers=({"slot": 1, "id": "b1", "say": "the Blue Cross prior authorization still pending",
                           "mine": False, "about_doctor": False, "when": "in August"},)) -> VisitRecord:
    r = VisitRecord(rep_name="Carlos Jones", ready=True)
    for n in ("greet_ready", "id_who", "id_lookup", "id_confirm_match", "opener_broad"):
        r.asked.append(n)
        r.said.setdefault(n, []).append("ok")
    r.identity.hcp_name, r.identity.has_first_and_last_name, r.identity.confirmed = "Dr. Elena Marsh", True, True
    r.cases = [Case(who="on treatment", phase="M", count=1)]
    r.account_barriers = [dict(b) for b in barriers]
    return r


def _walk_to_close(r: VisitRecord, tree: DebriefTree) -> list[str]:
    order = []
    while (nxt := next_node(r, tree)) and nxt != "close" and len(order) < 40:
        order.append(nxt)
        r.asked.append(nxt)
        r.said.setdefault(nxt, []).append("ok")
    return order


def test_the_barrier_is_raised_after_the_whole_walk_right_before_the_close(tree):
    r = _identified()
    order = _walk_to_close(r, tree)
    assert order[-1] == "account_barrier_1" and order.count("account_barrier_1") == 1
    assert "challenge_sweep" in order and order.index("challenge_sweep") < order.index("account_barrier_1")
    assert next_node(r, tree) == "close"


@pytest.mark.parametrize("how", ["unconfirmed", "rejected", "other_doctor", "stopping", "none_bound"])
def test_nothing_is_raised_on_an_identity_we_are_not_sure_of_or_a_rep_who_wants_to_stop(tree, how):
    r = _identified()
    if how == "unconfirmed":
        r.identity.confirmed = False
        r.asked += ["id_confirm_match"]                                      # asked twice, never confirmed
    elif how == "rejected":
        r.identity.match_rejected = True
    elif how == "other_doctor":
        r.identity.doctor_changed = True
    elif how == "stopping":
        r.wants_to_stop = True
    elif how == "none_bound":
        r.account_barriers = []
    assert "account_barrier_1" not in _walk_to_close(r, tree)


def test_a_barrier_already_taken_from_what_the_rep_said_is_not_asked(tree):
    r = _identified()
    r.taken.append("account_barrier_1")
    assert "account_barrier_1" not in _walk_to_close(r, tree)


# ---- how it is worded: who logged it, and what it is about ----

@pytest.mark.parametrize("mine,doctor,ends", [(True, False, "from this visit?"), (True, True, "from {dr}?"),
                                               (False, False, "from this visit?"), (False, True, "from {dr}?")])
def test_you_logged_only_for_the_reps_own_call_note_else_the_accounts_file_and_the_doctor_only_for_a_doctors_barrier(
        tree, mine, doctor, ends):
    """A barrier may come from a CRM note, an account manager, the reimbursement team or another rep: it is an item on the
    account's file. Only when it came from THIS rep's own call note is it 'you logged' - dated, because 'earlier' was
    heard as 'earlier in this call' (user rulings)."""
    r = _identified(({"slot": 1, "id": "b1", "say": "x", "mine": mine, "about_doctor": doctor, "when": "in August"},))
    ws = tree.wordings("account_barrier_1", r.present(), r)
    assert len(ws) == 1 and ws[0].endswith(ends)
    low = ws[0].lower()
    assert "earlier" not in low and "last time" not in low
    if mine:
        assert ws[0].startswith("Before we wrap up - {barrier_1_when} you logged")
        r.account_barriers[0]["when"] = ""                                   # no date on record: never a made-up one
        assert tree.wordings("account_barrier_1", r.present(), r)[0].startswith("Before we wrap up - on an earlier call you logged")
    else:
        assert ws[0].startswith("Before we wrap up, one item on the account's file:") and "you logged" not in low


def test_each_barrier_is_read_with_its_own_words(tree):
    r = _identified(({"slot": 1, "id": "a", "say": "the Blue Cross prior authorization still pending"},
                     {"slot": 2, "id": "b", "say": "cystoscopy slots booked about six weeks out"}))
    q1, q2 = question_for(r, tree, "account_barrier_1"), question_for(r, tree, "account_barrier_2")
    assert "Blue Cross prior authorization" in q1 and "cystoscopy slots" in q2 and q1 != q2
    assert "{" not in q1 + q2


# ---- the answer: said back as the status that will be written ----

class _Reads:
    def __init__(self, reading):
        self.reading = reading

    def read(self, node_id, question, reply, record):
        return self.reading


def _engine_at_barrier(tree, inv, reading, mine=True) -> DebriefEngine:
    eng = DebriefEngine(tree, inv, _Reads(reading), rep_name="Carlos Jones", seed=1)
    eng.record = _identified(({"slot": 1, "id": "b1", "say": "the Blue Cross prior authorization still pending",
                               "mine": mine, "about_doctor": False, "when": "in August"},))
    _walk_to_close(eng.record, tree)
    eng.record.asked.remove("account_barrier_1")
    eng.record.said.pop("account_barrier_1", None)
    eng._last = ("account_barrier_1", "Earlier you logged the Blue Cross prior authorization still pending. Any update?")
    eng._asked_now = ""
    return eng


@pytest.mark.parametrize("outcome,mine,said", [
    ("no_update", True, "Okay - I'll keep it as a topic for your next visit."),
    ("resolved", True, "Good to hear - I'll update that on the account's file."),
    ("resolved", False, "Good to hear - I'll update that on the account's file."),
    ("still_open", True, "Noted - still open."),
    ("disputed", True, "Understood - I'll flag that for review."),
])
def test_the_status_is_said_back_before_the_close(tree, inv, outcome, mine, said):
    eng = _engine_at_barrier(tree, inv, TurnReading(move="answers", outcome=outcome), mine=mine)
    line = eng.turn("they resubmitted, still waiting on Blue Cross")
    assert line.startswith(said), line
    assert eng.record.outcomes["account_barrier_1"] == outcome
    if outcome == "no_update":
        assert "For your next visit: the Blue Cross prior authorization still pending" in line      # the recap says it


def test_hold_on_at_the_barrier_question_keeps_it_open(tree, inv):
    eng = _engine_at_barrier(tree, inv, TurnReading(move="answers", waits=True))
    eng.turn("hang on, let me pull up my notes")
    assert eng.record.reask == "account_barrier_1"
    assert "account_barrier_1" not in eng.record.said


def test_a_reply_read_against_the_barrier_question_keeps_its_outcome(tree):
    r = _identified()
    fold(r, tree, _Reads(TurnReading(move="answers", outcome="partly_resolved")), "account_barrier_1",
         "The account file notes the Blue Cross prior authorization still pending. Any update on that from this visit?",
         "approved for one of them, the other one is still pending")
    assert r.outcomes["account_barrier_1"] == "partly_resolved"
    assert r.said["account_barrier_1"] == ["approved for one of them, the other one is still pending"]


def test_the_tree_authoring_for_account_barriers_is_sound(tree):
    from callbot.core.conditions import problems
    for nid in ("account_barrier_1", "account_barrier_2"):
        node = tree.node(nid)
        assert node is not None and nid in tree.frame and not tree.premise(nid)     # a premise would drop 'it got sorted'
        assert set(node.outcomes) == {"resolved", "partly_resolved", "still_open", "no_update", "disputed"}
        assert (tree.questions[nid] or {}).get("answered_by_outcome")
        for w, spec in node.builds_on.items():
            assert all(not problems(c, tree) for c in spec["needs"]), (w, spec)


class _Hears(_Reads):
    """A memory that heard the rep already say where the barrier stands - and nothing about any other question."""
    same_item = True

    def about_item(self, item, words):
        return self.same_item

    def hear(self, convo, node_id, question):
        if node_id.startswith("account_barrier_"):
            return {"words": "the Blue Cross prior auth came through last Tuesday", "gives": "ALL", "restated": "", "ruled_out": None}
        return {"words": "", "gives": "NOTHING", "restated": "", "ruled_out": None}

    def outcome(self, node, question, words, options):
        return "resolved" if node.id.startswith("account_barrier_") else ""


def test_a_barrier_the_rep_already_settled_is_not_asked_and_the_status_written_is_said(tree, inv):
    eng = DebriefEngine(tree, inv, _Hears(TurnReading()), rep_name="Carlos Jones", seed=1)
    eng.record = _identified(({"slot": 1, "id": "b1", "say": "the Blue Cross prior authorization still pending",
                               "mine": False, "about_doctor": False, "label": "the prior authorization"},))
    eng.record.memory = True
    eng.record.convo = ["AI : What happened?", "REP: the Blue Cross prior auth came through last Tuesday"]
    _walk_to_close(eng.record, tree)
    eng.record.asked.remove("account_barrier_1")
    eng.record.said.pop("account_barrier_1", None)
    line = eng._next()
    assert "account_barrier_1" in eng.record.taken and eng.record.outcomes["account_barrier_1"] == "resolved"
    assert line.startswith("Understood - I'll note the prior authorization on the account's file as resolved."), line
    assert "You said" not in line and eng._last[0] == "close"


class _HearsAMention(_Reads):
    """The rep MENTIONED the barrier earlier ('the Blue Cross PA thing came up again'), and a reading calls that 'no update'."""

    def hear(self, convo, node_id, question):
        if node_id.startswith("account_barrier_"):
            return {"words": "the Blue Cross PA thing came up again", "gives": "ALL", "restated": "", "ruled_out": None}
        return {"words": "", "gives": "NOTHING", "restated": "", "ruled_out": None}

    def outcome(self, node, question, words, options):
        return "no_update" if node.id.startswith("account_barrier_") else ""


def test_no_update_is_never_taken_from_earlier_words_the_question_is_asked_on_what_was_heard(tree, inv):
    from callbot.postcall.engine import hear_for
    r = _identified()
    r.convo = ["AI : Any challenges?", "REP: the Blue Cross PA thing came up again"]
    h = hear_for(r, tree, _HearsAMention(TurnReading()), "account_barrier_1")
    assert h["gives"] == "PART" and "account_barrier_1" not in r.outcomes


class _HearsWithoutOutcome(_HearsAMention):
    def outcome(self, node, question, words, options):
        return ""


def test_a_barrier_is_passed_over_only_when_a_status_can_be_written_for_it(tree):
    from callbot.postcall.engine import hear_for
    r = _identified()
    r.convo = ["AI : Any challenges?", "REP: the Blue Cross PA thing came up again"]
    assert hear_for(r, tree, _HearsWithoutOutcome(TurnReading()), "account_barrier_1")["gives"] == "PART"


def test_a_question_back_states_no_status(tree, monkeypatch):
    """'Sorry, which barrier?' was read as 'does not know' = no_update: a status the rep never gave."""
    from callbot.core.comprehend import Comprehender
    from callbot.core.record import MoveReading

    class _LLM:
        model_id = "fake"

        def complete(self, system, messages, response_model=None):
            return "{}"

    comp = Comprehender(_LLM(), tree, cache_path=None)
    monkeypatch.setattr(comp, "move", lambda *a, **k: MoveReading(move="question"))
    monkeypatch.setattr(comp, "outcome", lambda *a, **k: "no_update")
    monkeypatch.setattr(comp, "asks_about", lambda *a, **k: "ABOUT_THE_QUESTION")
    r = _identified()
    got = comp.read("account_barrier_1", "The account file notes X. Any update on that from this visit?",
                    "Sorry, which barrier?", r)
    assert got.move == "question" and got.outcome == ""
    monkeypatch.setattr(comp, "move", lambda *a, **k: MoveReading(move="answers"))
    assert comp.read("account_barrier_1", "The account file notes X. Any update?", "didn't get to it", r).outcome == "no_update"


def test_a_stop_needs_the_rep_to_say_it(tree, monkeypatch):
    """'One on INLEXZO, fine.' to the opener was read as stop and the bot closed the call: a stop is acted on only when a
    second look finds the rep's own words asking to end the call."""
    from callbot.core.comprehend import Comprehender
    from callbot.core.record import MoveReading

    class _LLM:
        model_id = "fake"

        def complete(self, system, messages, response_model=None):
            return "{}"

    comp = Comprehender(_LLM(), tree, cache_path=None)
    monkeypatch.setattr(comp, "move", lambda *a, **k: MoveReading(move="stop"))
    monkeypatch.setattr(comp, "_ends_call", lambda q, r: "gotta run" in r)
    r = _identified()
    assert comp.read("opener_broad", "What came up at the visit?", "One on INLEXZO, fine.", r).move == "answers"
    assert comp.read("opener_broad", "What came up at the visit?", "One on INLEXZO, gotta run.", r).move == "stop"


def test_a_rep_asking_to_wait_states_no_status(tree, monkeypatch):
    """'Hang on, let me pull up my notes' was read as no_update: the bot said 'a topic for your next visit' and never asked
    again after the pause."""
    from callbot.core.comprehend import Comprehender
    from callbot.core.record import MoveReading

    class _LLM:
        model_id = "fake"

        def complete(self, system, messages, response_model=None):
            return "{}"

    comp = Comprehender(_LLM(), tree, cache_path=None)
    monkeypatch.setattr(comp, "move", lambda *a, **k: MoveReading(move="answers"))
    monkeypatch.setattr(comp, "outcome", lambda *a, **k: "no_update")
    monkeypatch.setattr(comp, "waits", lambda *a, **k: True)
    got = comp.read("account_barrier_1", "Any update on that from this visit?", "Hang on, let me pull up my notes.", _identified())
    assert got.waits and got.outcome == ""


def _eng_after_barrier(tree, inv, reading):
    eng = _engine_at_barrier(tree, inv, reading)
    eng.record.account_barriers[0]["label"] = "the prior authorization"
    eng._asked_as["account_barrier_1"] = eng._pending_line = eng._last[1]
    return eng


def test_coming_back_after_which_one_or_a_pause_uses_the_short_form_not_the_whole_line_again(tree, inv):
    eng = _eng_after_barrier(tree, inv, TurnReading(move="question", asks_about="ABOUT_THE_QUESTION"))
    line = eng.turn("Sorry, which barrier?")
    assert line.startswith("Sorry - I mean the Blue Cross prior authorization still pending.")
    assert line.endswith("Any news on that from this visit?") and line.count("Blue Cross") == 1, line
    eng = _eng_after_barrier(tree, inv, TurnReading(move="answers", waits=True))
    eng.turn("hang on, let me pull up my notes")
    eng.last_reading = None
    line, _ = eng._say("account_barrier_1")
    assert "Any update on the prior authorization from this visit?" in line and "Before we wrap up" not in line, line


class _HearsAMentionOnly(_Reads):
    def hear(self, convo, node_id, question):
        if node_id.startswith("account_barrier_"):
            return {"words": "Just the Blue Cross PA thing came up again with the office manager", "gives": "PART",
                    "restated": "", "ruled_out": None}
        return {"words": "", "gives": "NOTHING", "restated": "", "ruled_out": None}

    def outcome(self, node, question, words, options):
        return ""


def test_a_partial_hearing_never_becomes_a_claim_that_the_rep_mentioned_the_barrier(tree, inv):
    """Live: the memory read 'Nope, nothing else' as partly about the barrier and the bot said 'You mentioned the formulary
    review earlier' to a rep who never had. A barrier is asked in full unless the rep STATED where it stands."""
    eng = DebriefEngine(tree, inv, _HearsAMentionOnly(TurnReading()), rep_name="Carlos Jones", seed=1)
    eng.record = _identified(({"slot": 1, "id": "b1", "say": "the Blue Cross prior authorization still pending",
                               "mine": False, "about_doctor": False, "label": "the prior authorization"},))
    eng.record.memory = True
    eng.record.convo = ["AI : Any other challenges?", "REP: Just the Blue Cross PA thing came up again with the office manager",
                        "AI : What does the doctor do after BCG?", "REP: cystectomy first"]
    _walk_to_close(eng.record, tree)
    eng.record.asked.remove("account_barrier_1")
    eng.record.said.pop("account_barrier_1", None)
    line = eng._next()
    assert "You mentioned" not in line and "You said" not in line, line
    assert "one item on the account's file: the Blue Cross prior authorization still pending" in line, line



@pytest.mark.parametrize("reply", ["oh I missed on that", "not sure, I'll have to check", "hmm, same as before I guess"])
def test_an_answer_with_no_readable_status_becomes_a_next_visit_topic_and_is_said(tree, inv, reply):
    """Domain review 7: 'oh I missed on that' was logged 'unread' and the bot moved on in silence."""
    eng = _engine_at_barrier(tree, inv, TurnReading(move="answers", outcome=""))
    line = eng.turn(reply)
    assert eng.record.outcomes["account_barrier_1"] == "no_update" and "account_barrier_1" in eng.record.defaulted
    assert line.startswith("Okay - I'll keep it as a topic for your next visit."), line
    assert "For your next visit: the Blue Cross prior authorization still pending" in line


@pytest.mark.parametrize("move", ["question", "stop", "off_topic"])
def test_a_reply_that_is_not_an_answer_is_never_defaulted_to_no_update(tree, inv, move):
    eng = _engine_at_barrier(tree, inv, TurnReading(move=move, outcome=""))
    eng.turn("which one?" if move == "question" else "gotta go" if move == "stop" else "traffic is bad")
    assert "account_barrier_1" not in eng.record.outcomes and not eng.record.defaulted



class _HearsSomethingElse(_Hears):
    same_item = False


def test_words_about_something_else_never_pass_over_a_barrier(tree, inv):
    """Live: 'they're good, no support needed' (the procedure day) was taken as the nursing-training barrier RESOLVED."""
    eng = DebriefEngine(tree, inv, _HearsSomethingElse(TurnReading()), rep_name="Carlos Jones", seed=1)
    eng.record = _identified(({"slot": 1, "id": "b1", "say": "the nursing team still needing insertion and removal training",
                               "mine": False, "about_doctor": False, "label": "the staff training"},))
    eng.record.memory = True
    eng.record.convo = ["AI : Any support needed?", "REP: In the office, and they're good, no support needed."]
    _walk_to_close(eng.record, tree)
    eng.record.asked.remove("account_barrier_1")
    eng.record.said.pop("account_barrier_1", None)
    line = eng._next()
    assert "account_barrier_1" not in eng.record.taken and "account_barrier_1" not in eng.record.outcomes
    assert eng._last[0] == "account_barrier_1" and "nursing team still needing" in line, line


def test_a_barrier_category_is_named_in_the_tree_and_read_from_the_data_never_coded(tree):
    """`barrier:<n>_category=` / `_open=` take the category from the accounts file: a new barrier or a new category
    changes the flow by editing the tree and the data only. `_open` stops holding once the rep says it is resolved."""
    from callbot.core.conditions import holds, problems
    r = _identified()
    r.account_barriers = [{"slot": 2, "category": "formulary"}]
    assert holds("barrier:2_category=formulary", r, set()) and holds("barrier:any_open=formulary,coverage", r, set())
    assert not holds("barrier:1_category=formulary", r, set()) and not holds("barrier:any_category=prior_auth", r, set())
    assert holds("barrier:any_open", r, set())
    r.outcomes["account_barrier_2"] = "partly_resolved"
    assert holds("barrier:any_open=formulary", r, set())
    r.outcomes["account_barrier_2"] = "resolved"
    assert not holds("barrier:any_open=formulary", r, set()) and holds("barrier:2_category=formulary", r, set())
    assert not problems("not:barrier:any_open=formulary", tree) and not problems("barrier:1_category=a,b_c", tree)
    assert problems("barrier:3_open", tree) and problems("barrier:1_category=", tree) and problems("barrier:1_formulary", tree)


def test_every_barrier_category_the_tree_names_exists_in_the_accounts_file(tree):
    """A misspelt category in the tree would silently never hold - caught here, offline."""
    import re
    from pathlib import Path
    from callbot.account_barriers import SEED
    known = {b.get("category") for b in json.loads(Path(SEED).read_text(encoding="utf-8")).get("barriers") or []}
    raw = Path("fixtures/jnj/postcall/inlexzo_os_tree.json").read_text(encoding="utf-8")
    named = {c for m in re.finditer(r"barrier:(?:[12]|any)_(?:category|open)=([a-z_,]+)", raw) for c in m.group(1).split(",")}
    assert named and named <= known, named - known
