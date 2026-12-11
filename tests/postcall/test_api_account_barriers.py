"""Integration: a documented account barrier over the real HTTP surface (docs/ACCOUNT_BARRIERS.md). Offline: what each
reply is read as is scripted, so this tests the wiring - binding at the visited doctor's lookup, the question before the
close, the status said back, the write-back to the ONE shared repository, and the next-visit read."""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

import callbot.apps.api as api  # noqa: E402
from callbot.config import Settings  # noqa: E402
from callbot.core.record import Case, IdentityReading, PlacementReading, TurnReading  # noqa: E402


class Readings:
    def __init__(self, doctor: str, barrier_outcome: str) -> None:
        self.doctor, self.barrier_outcome = doctor, barrier_outcome
        self.questions: list[tuple[str, str]] = []

    def read(self, node_id, question, reply, record) -> TurnReading:
        self.questions.append((node_id, question))
        if node_id in ("greet_ready", "id_confirm_match", "close"):
            return TurnReading(outcome="yes")
        if node_id == "id_who":
            return TurnReading(identity=IdentityReading(hcp_name=self.doctor, has_first_and_last_name=True))
        if node_id == "opener_broad":
            return TurnReading(placement=PlacementReading(cases=[Case(who="on treatment", phase="M", count=1)], started=1))
        if node_id.startswith("account_barrier_"):
            return TurnReading(outcome=self.barrier_outcome)
        return TurnReading()


@pytest.fixture()
def make_client(tmp_path):
    clients = []

    def make(doctor: str, outcome: str):
        api.app.state.settings_override = Settings(
            large_provider="mock", small_provider="mock", extractor_provider="mock", classifier_provider="mock",
            incall_provider="mock", matcher_impl="lexical", incall_reasoning_enabled=False,
            rolling_extraction_enabled=False, working_set_loader="jnj", warm_on_startup=False,
            snapshot_path=str(tmp_path / "snap.json"), dialogue_core="debrief",
            debrief_account_barriers=True, debrief_barrier_state=str(tmp_path / "barriers.json"))
        c = TestClient(api.app)
        c.__enter__()
        c.fake = Readings(doctor, outcome)
        api.app.state.debrief.comprehender = c.fake
        clients.append(c)
        return c

    yield make
    for c in clients:
        c.__exit__(None, None, None)
    api.app.state.settings_override = None


def _call(c, rep: str, first: str) -> tuple[list[dict], dict]:
    sid = c.post("/calls", json={"rep_id": rep}).json()["session_id"]
    turns, queue = [], ["Yes, ready.", first]
    for _ in range(40):
        r = c.post(f"/calls/{sid}/turn", json={"utterance": queue.pop(0) if queue else "Nothing more on that."}).json()
        turns.append(r)
        if r["closed"]:
            break
    return turns, c.post(f"/calls/{sid}/end").json()


def test_the_reps_own_call_note_is_raised_up_front_right_after_the_identity_and_the_update_is_written(make_client):
    c = make_client("Dr. Elena Marsh", "still_open")
    turns, end = _call(c, "os_001", "I saw Dr. Elena Marsh at Lakeshore Urology")
    asked = [t["debrief"]["node"] for t in turns]
    at = asked.index("account_barrier_1")
    assert asked[at - 1] == "id_confirm_match" and asked[at + 1] == "opener_broad"   # up front: right after the identity
    line = turns[at]["reply"]
    # bar_01a is os_001's OWN call note (2026-09-08): 'you logged', dated
    assert "Before we start - in September you logged the Blue Cross prior authorization still pending" in line, line
    assert "Anything else from the" in turns[at + 1]["reply"], turns[at + 1]["reply"]
    assert line.rstrip().endswith("Any update?")                               # account-level: not "from the doctor"
    assert turns[at + 1]["reply"].startswith("Noted - still open."), turns[at + 1]["reply"]
    assert end["written"]["barriers"] is True
    assert end["barriers"][0]["id"] == "bar_01a" and end["barriers"][0]["outcome"] == "still_open"
    assert any(n.startswith("Account barrier on file") for n in end["interaction"]["notes"])
    rec = c.get("/accounts/acct_us_uro_01/barriers").json()
    b = next(x for x in rec["barriers"] if x["id"] == "bar_01a")
    assert b["status"] == "open" and b["history"][-1]["outcome"] == "still_open" and "documented" not in b


def test_another_teams_barrier_reads_the_same_and_a_resolved_from_this_rep_is_only_reported(make_client):
    c = make_client("Dr. Rachel Feldman", "resolved")               # Feldman is aligned to os_001 AND os_002
    turns, end = _call(c, "os_002", "Met with Dr. Rachel Feldman at Lakeshore")
    line = next(t["reply"] for t in turns if t["debrief"]["node"] == "account_barrier_1")
    # another rep's note is said as theirs (client demo feedback, 2026-10-08) - never as 'you logged'
    assert "another rep logged in September: the Blue Cross" in line and "you logged" not in line.lower(), line
    after = turns[[t["debrief"]["node"] for t in turns].index("account_barrier_1") + 1]["reply"]
    assert after.startswith("Good to hear - I'll update that on the account's file."), after
    rec = c.get("/accounts/acct_us_uro_01/barriers").json()
    assert next(x for x in rec["barriers"] if x["id"] == "bar_01a")["status"] == "reported_resolved"


def test_no_update_becomes_a_next_visit_topic_and_is_not_raised_again_on_the_next_call(make_client):
    c = make_client("Dr. Elena Marsh", "no_update")
    turns, end = _call(c, "os_001", "Dr. Elena Marsh at Lakeshore Urology")
    assert "For your next visit: the Blue Cross prior authorization" in next(t["reply"] for t in turns if t["debrief"]["node"] == "close")
    assert end["interaction"]["commitments"] == ["Next visit: follow up on the Blue Cross prior authorization still pending for the first two patients"]
    assert c.get("/accounts/acct_us_uro_01/barriers").json()["next_visit"]
    turns2, _ = _call(c, "os_001", "Dr. Elena Marsh at Lakeshore Urology")
    assert "account_barrier_1" not in [t["debrief"]["node"] for t in turns2]   # cooldown: not every call


def test_an_account_with_no_speakable_barrier_raises_nothing_and_regression_doctor_is_untouched(make_client):
    c = make_client("Dr. Matthew Fulton", "still_open")               # the domain regression scripts' doctor
    turns, end = _call(c, "os_001", "I saw Dr. Matthew Fulton")
    assert all(not t["debrief"]["node"].startswith("account_barrier") for t in turns)
    assert end["barriers"] == [] and end["written"]["barriers"] is False


def test_the_reimbursement_teams_record_is_never_spoken_nor_returned(make_client):
    c = make_client("Dr. Franklin Hayes", "still_open")               # acct_us_uro_12: only a reimbursement-manager record
    turns, _ = _call(c, "os_003", "Dr. Franklin Hayes at Magnolia Health")
    assert all(not t["debrief"]["node"].startswith("account_barrier") for t in turns)
    assert c.get("/accounts/acct_us_uro_12/barriers").json()["barriers"] == []


def test_looking_up_another_physician_does_not_replace_the_visited_doctors_file_or_barriers(make_client):
    c = make_client("Dr. Elena Marsh", "still_open")
    sid = c.post("/calls", json={"rep_id": "os_001"}).json()["session_id"]
    call = api.app.state.sessions[sid].debrief
    c.post(f"/calls/{sid}/turn", json={"utterance": "Yes, ready."})
    c.post(f"/calls/{sid}/turn", json={"utterance": "Dr. Elena Marsh at Lakeshore Urology"})
    state = c.get(f"/calls/{sid}").json()
    bound = state["record"]["account_barriers"]
    assert [b["id"] for b in bound] == ["bar_01a"]
    # another physician the rep names is only MATCHED: the visited doctor's barriers and file stay (Whitaker has her own)
    assert call._lookup_name("Dr. Grace Whitaker") is True
    assert [b["id"] for b in call.engine.record.account_barriers] == ["bar_01a"]


def test_a_barrier_this_rep_did_not_log_in_their_own_call_notes_is_the_accounts_file(make_client):
    c = make_client("Dr. Kevin Tran", "still_open")                    # acct_us_uro_04: an account manager's record
    turns, _ = _call(c, "os_002", "Dr. Kevin Tran at Bayview Medical Center")
    line = next(t["reply"] for t in turns if t["debrief"]["node"] == "account_barrier_1")
    assert "the account's file has INLEXZO not on the hospital formulary" in line and "you logged" not in line, line


class TwoVisits(Readings):
    """Call 1 logs a barrier under the pipeline question; call 2 must raise it up front as 'Last time you logged ...'."""

    def read(self, node_id, question, reply, record):
        if node_id == "opener_broad":
            return TurnReading(placement=PlacementReading(cases=[Case(who="started", phase="M", count=1),
                                                                 Case(who="identified", phase="B", count=3)],
                                                          identified=4, started=1))
        return super().read(node_id, question, reply, record)

    def states_barrier(self, text):
        return "buy-and-bill" in text

    def summarise(self, topic, words):
        return "the ASC has no buy-and-bill process yet"


def test_the_doctors_own_open_item_from_the_reps_last_call_is_raised_up_front_as_last_time(make_client):
    c = make_client("Dr. Matthew Fulton", "still_open")
    c.fake = TwoVisits("Dr. Matthew Fulton", "still_open")
    api.app.state.debrief.comprehender = c.fake
    sid = c.post("/calls", json={"rep_id": "os_001"}).json()["session_id"]
    node = ""
    for u in ["Yes, ready.", "I saw Dr. Matthew Fulton", "Yes.", "One started, three more identified."]:
        node = c.post(f"/calls/{sid}/turn", json={"utterance": u}).json()["debrief"]["node"]
    for _ in range(30):
        u = "The ASC has no buy-and-bill process yet." if node == "pipeline_barriers" else "Nothing more on that."
        r = c.post(f"/calls/{sid}/turn", json={"utterance": u}).json()
        node = r["debrief"]["node"]
        if r["closed"]:
            break
    end1 = c.post(f"/calls/{sid}/end").json()
    store, _r, _ = api.app.state.sys.warmer.get("os_001")
    doc = store.get_visit_state("hcp_uro_fulton", api.app.state.debrief.product_id)
    assert any(i.get("kind") == "barrier" and i.get("restated") for i in doc.get("open_items", [])), (end1["record"]["asked"], [(i.get("kind"), i.get("node")) for i in doc.get("open_items", [])], end1["record"]["cut"])
    turns, _ = _call(c, "os_001", "I saw Dr. Matthew Fulton")
    first = next((t for t in turns if t["debrief"]["node"] == "account_barrier_1"), None)
    assert first is not None, [t["debrief"]["node"] for t in turns]
    assert "Last time you logged that the ASC has no buy-and-bill process yet" in first["reply"], first["reply"]
    after = [t["debrief"]["node"] for t in turns]
    assert after[after.index("account_barrier_1") + 1] == "opener_broad"


_STATUSES = {"queued", "current", "answered", "no_answer", "skipped", "left_out", "dropped"}


def test_every_response_carries_the_question_flow_for_a_ui(make_client):
    """The `flow` block: a queue at the start, one current question per line, the account's
    barrier added as NEW with who logged it, a card on the turn it is spoken, and nothing left queued once closed."""
    c = make_client("Dr. Elena Marsh", "still_open")
    start = c.post("/calls", json={"rep_id": "os_001"}).json()
    sid, flow = start["session_id"], start["flow"]
    assert flow["turn"] == 0 and [q["status"] for q in flow["questions"]].count("queued") >= 3
    assert {"opener_broad", "close"} <= {q["id"] for q in flow["questions"]}
    assert not any(q["new"] for q in flow["questions"])
    seen_card = False
    for u in ["Yes, ready.", "I saw Dr. Elena Marsh at Lakeshore Urology"] + ["Nothing more on that."] * 30:
        r = c.post(f"/calls/{sid}/turn", json={"utterance": u}).json()
        f = r["flow"]
        assert {q["status"] for q in f["questions"]} <= _STATUSES
        assert all(q["sentence"] and "{" not in q["sentence"] + q["label"] for q in f["questions"]), f["questions"]
        cur = [q["id"] for q in f["questions"] if q["status"] == "current"]
        assert cur == ([f["current"]] if f["current"] else []), (cur, f["current"])
        if r["debrief"]["node"] == "account_barrier_1":
            q = next(q for q in f["questions"] if q["id"] == "account_barrier_1")
            assert q["new"] and "logged by you" in q["because"] and q["section"] == "account_file", q
            card = next(a for a in f["account_file"] if a["id"] == "bar_01a")
            assert card["label"] and card["label"] in q["sentence"] and card["label"] in q["label"], (q, card)
            assert card["this_turn"] and card["who"] == "you" and card["how"] == "asked", card
            seen_card = True
        if r["closed"]:
            break
    assert seen_card and r["closed"]
    assert not [q for q in f["questions"] if q["status"] in ("queued", "current")]
    assert c.get(f"/calls/{sid}").json()["flow"]["turn"] == f["turn"]


def test_every_question_a_ui_can_show_has_a_label_and_a_sentence():
    """`flow_labels` in both trees: each question the panel can show has a short label and a one-line sentence."""
    from callbot.core.tree import DebriefTree
    from callbot.postcall.service import _NOT_SHOWN as POST_HIDDEN
    from callbot.precall.service import TREE as PRE_TREE, _NOT_SHOWN as PRE_HIDDEN
    from callbot.core.tree import DEFAULT_PATH
    for path, hidden in ((DEFAULT_PATH, POST_HIDDEN), (PRE_TREE, PRE_HIDDEN)):
        tree = DebriefTree.load(path)
        ids = {n.id for n in tree.nodes()} - set(hidden)
        missing = sorted(i for i in ids if not (tree.flow_labels.get(i) or {}).get("sentence")
                         or not tree.flow_labels[i].get("label"))
        assert not missing, (path, missing)
        assert set(tree.flow_labels) <= {n.id for n in tree.nodes()}, (path, set(tree.flow_labels) - ids)
        assert all(len(e["sentence"]) <= 60 for e in tree.flow_labels.values()), path


def test_the_demo_reset_forgets_the_barrier_answers_and_the_visit_memory_without_a_restart(tmp_path):
    """The demo complaint (2026-10-31): after the barrier reset the bot still remembered the earlier call until the
    server was restarted - the barriers were cleared, the visit memory (in the warmed store) was not. Both are now."""
    api.app.state.settings_override = Settings(
        large_provider="mock", small_provider="mock", extractor_provider="mock", classifier_provider="mock",
        incall_provider="mock", matcher_impl="lexical", incall_reasoning_enabled=False, rolling_extraction_enabled=False,
        working_set_loader="jnj", warm_on_startup=False, snapshot_path=str(tmp_path / "snap.json"),
        dialogue_core="legacy", precall_enabled=True, debrief_warm_up=False, test_endpoints_enabled=True,
        debrief_barrier_state=str(tmp_path / "barriers.json"))
    try:
        with TestClient(api.app) as c:
            repo = api.app.state.precall.barriers
            repo.record("bar_01a", {"date": "2026-10-30", "rep_id": "os_001", "call": "c1", "outcome": "resolved"})
            assert (tmp_path / "barriers.json").exists()
            store, _r, _ = api.app.state.sys.warmer.get("os_001")
            store.set_visit_state("hcp_us_01", "inlexzo", {"visits": 1, "identified": 2})
            r = c.post("/test/reset-demo").json()
            assert r["ok"] and r["barriers_cleared"] == 1 and "os_001" in r["reps_reloaded"]
            assert not (tmp_path / "barriers.json").exists()
            assert all(not b.history for b in repo._by_id.values())
            fresh, _r, _ = api.app.state.sys.warmer.get("os_001")
            assert fresh is not store and fresh.get_visit_state("hcp_us_01", "inlexzo") == {}
    finally:
        api.app.state.settings_override = None
