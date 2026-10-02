"""The pre-call brief: built from data only, in priority order, under the debrief's speak rules. Offline."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from callbot.core.record import Case, FileEntry, OnFile, OpenItem
from callbot.core.tree import DebriefTree
from callbot.precall import brief
from callbot.precall.engine import PlanItem, PrepRecord, next_node
from callbot.precall.history import History

TREE = "fixtures/jnj/precall/inlexzo_os_precall_tree.json"


@pytest.fixture(scope="module")
def tree() -> DebriefTree:
    return DebriefTree.load(TREE)


def _bridge(tree):
    def render(name, **slots):
        return tree.bridges[name]["say"][0].format(**slots)
    return render


def _day(n):
    return (date.today() - timedelta(days=n)).isoformat()


def test_order_patients_then_coming_up_then_promises_then_barriers():
    f = OnFile(as_of=_day(5), rep_id="os_001", said={"patients": FileEntry(restated="2 patients on INLEXZO")},
               open_items=[OpenItem(kind="support", restated="in-room support"),
                           OpenItem(kind="commitment", restated="meet Maureen"),
                           OpenItem(kind="scheduling", restated="the insertion on the 14th")])
    its = brief.items(f, [{"id": "b1", "say": "the PA pending"}], "os_001")
    assert [i.kind for i in its] == ["patients", "scheduling", "commitment", "account_barrier", "support"]


def test_a_stale_file_says_nothing_but_the_account_barriers_still_count():
    f = OnFile(as_of=_day(400), said={"patients": FileEntry(restated="2 patients on INLEXZO")})
    its = brief.items(f, [{"id": "b1", "say": "the PA pending"}], "os_001", file_days=120)
    assert [i.kind for i in its] == ["account_barrier"]


def test_patients_are_said_from_counts_when_no_spoken_line_was_written():
    f = OnFile(as_of=_day(5), cases=[Case(who="x", phase="M", count=2), Case(who="y", phase="B", count=1)])
    assert brief.items(f, [], "os_001")[0].text == "2 patients on INLEXZO and 1 patient eligible with the decision open"


def test_you_planned_only_for_the_reps_own_note_and_a_detection_is_a_question(tree):
    b = _bridge(tree)
    mine = brief.BriefItem(id="file:0", kind="commitment", text="meet Maureen", mine=True)
    other = brief.BriefItem(id="file:0", kind="commitment", text="meet Maureen", mine=False)
    assert brief.sentence(mine, b, []).startswith("You planned to")
    assert "you" not in brief.sentence(other, b, []).lower()
    det = brief.BriefItem(id="barrier:d1", kind="account_barrier", text="PAs pending")
    assert "possible issue" in brief.sentence(det, b, [{"id": "d1", "detected": True}])
    file_b = brief.BriefItem(id="barrier:b2", kind="account_barrier", text="the formulary review")
    assert brief.sentence(file_b, b, [{"id": "b2", "mine": False}]).startswith("The account's file has")


def test_the_mock_history_never_ages_out_and_names_no_patient():
    from callbot.postcall.service import _names_a_patient
    h = History()
    assert len(h.hcp_ids()) >= 10
    for hid in h.hcp_ids():
        f = h.for_hcp(hid)
        assert (date.today() - date.fromisoformat(f.as_of)).days < 60
        for it in f.open_items:
            assert not _names_a_patient(it.restated), it.restated


def test_the_budget_and_the_skips(tree):
    rec = PrepRecord(rep_name="Carlos Jones", rep_id="os_001", asked=["greet_ready", "id_confirm_match", "brief"])
    rec.identity.confirmed = True
    rec.brief = [brief.BriefItem(id="file:0", kind="scheduling", text="the insertion on the 14th", contact="the navigator, Angela"),
                 brief.BriefItem(id="file:1", kind="commitment", text="meet Maureen", contact="the office manager, Maureen")]
    assert next_node(rec, tree, 3) == "visit_goal"
    rec.asked.append("visit_goal")
    assert next_node(rec, tree, 3) == "followup_items"
    rec.covered = ["file:0", "file:1"]
    # a to-do that already names its contact ('meet Maureen') raises no 'will you see Maureen?' (export 0279c5)
    rec.plan = [PlanItem(kind="followup", text="meet Maureen", item="file:1")]
    assert next_node(rec, tree, 3) == "support_needed"
    # an item that goes through someone the to-do does not name (the navigator, for the insertion): asked once
    rec.plan.append(PlanItem(kind="followup", text="confirm the insertion on the 14th", item="file:0"))
    assert next_node(rec, tree, 3) == "meeting_who"
    rec.convo.append("REP: I'll see Angela too")
    assert next_node(rec, tree, 3) == "support_needed"           # named: not asked
    rec.taken.append("support_needed")                            # already said: not asked
    assert next_node(rec, tree, 3) == "close"
    rec2 = rec.model_copy(deep=True)
    rec2.taken, rec2.convo = [], []
    rec2.asked += ["meeting_who"]
    assert next_node(rec2, tree, 2) == "close"                    # budget of 2: goal + one more
