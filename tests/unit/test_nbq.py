"""nbq — the domain team's flow checker. Offline parts only: tree validation, brand x role
selection, and the outline. (chat / run need a live backend and are exercised by hand.)"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from callbot.apps import nbq

TREE = nbq.DEFAULT_TREE


@pytest.fixture()
def tree_dict() -> dict:
    return json.loads(TREE.read_text(encoding="utf-8"))


def _write(tmp_path: Path, d: dict, name: str = "t.json") -> Path:
    p = tmp_path / name
    p.write_text(json.dumps(d), encoding="utf-8")
    return p


# ---- validate -------------------------------------------------------------------------

def test_the_shipped_tree_validates_cleanly():
    problems, warnings = nbq.validate_tree(TREE)
    assert problems == [], problems


@pytest.mark.parametrize("mutate, expect", [
    (lambda g: g["nodes"]["g_rx_completed"]["on"]["no"].update(to="c_rx_blockr"),
     "does not exist"),
    (lambda g: g["nodes"]["g_access_complete"]["on"]["yes"].pop("set_stage"),
     "does not record it"),
    (lambda g: g["nodes"]["g_insertion_scheduled"].update(likely="maybe"),
     "'likely' is 'maybe'"),
    (lambda g: g["stages"]["exec_access"].update(entry="nowhere"),
     "not a question in this tree"),
    (lambda g: g["nodes"]["c_access_barrier"].update(stage="no_such_stage"),
     "not defined under 'stages'"),
    (lambda g: g["nodes"]["g_rx_completed"]["on"].pop("no"),
     "fewer than two answers"),
])
def test_each_likely_hand_edit_mistake_is_a_problem(tmp_path, tree_dict, mutate, expect):
    g = copy.deepcopy(tree_dict)
    mutate(g)
    problems, _ = nbq.validate_tree(_write(tmp_path, g))
    assert any(expect in p for p in problems), problems


def test_softer_issues_are_warnings_not_problems(tmp_path, tree_dict):
    g = copy.deepcopy(tree_dict)
    g["nodes"]["t_awareness"]["topic"] = "Is the HCP aware of INLEXZO?"
    g["nodes"]["g_anything_notable"]["answers"].pop("yes")
    problems, warnings = nbq.validate_tree(_write(tmp_path, g))
    assert problems == []
    assert any("reads as a question" in w for w in warnings)
    assert any("no plain-English meaning" in w for w in warnings)


def test_a_broken_link_also_reports_what_became_unreachable(tmp_path, tree_dict):
    g = copy.deepcopy(tree_dict)
    g["nodes"]["g_rx_completed"]["on"]["no"]["to"] = "c_rx_blockr"
    _, warnings = nbq.validate_tree(_write(tmp_path, g))
    assert any("c_rx_blocker" in w and "never be reached" in w for w in warnings)


def test_invalid_json_points_at_the_line(tmp_path):
    p = tmp_path / "bad.json"
    p.write_text('{"product_id": "x",\n "nodes": {\n  "a": {"kind": "gate",}\n }\n}',
                 encoding="utf-8")
    problems, _ = nbq.validate_tree(p)
    assert len(problems) == 1 and "line 3" in problems[0]


def test_missing_file_is_reported_not_raised(tmp_path):
    problems, _ = nbq.validate_tree(tmp_path / "nope.json")
    assert problems and "not found" in problems[0]


# ---- brand x role selection -------------------------------------------------------------

def test_lists_the_shipped_tree():
    rows = nbq.list_trees()
    assert ("INLEXZO", "OS") in {(r[2], r[3]) for r in rows}


@pytest.mark.parametrize("brand, role", [("INLEXZO", "OS"), ("inlexzo", "os"),
                                         ("brand_inlexzo", "OS"), ("", "")])
def test_resolves_brand_and_role_to_a_rep_and_hcp(brand, role):
    t, err = nbq.resolve_target(brand, role)
    assert t is not None, err
    assert t.brand == "INLEXZO" and t.role == "OS"
    assert t.rep_id == "os_001" and t.hcp_id == "hcp_uro_fulton"
    assert t.brand_names.get("brand_inlexzo") == "INLEXZO"   # write-back shows names, not ids


@pytest.mark.parametrize("brand, role", [("Tremfya", "OS"), ("INLEXZO", "MSL")])
def test_an_unknown_combination_explains_what_exists(brand, role):
    t, err = nbq.resolve_target(brand, role)
    assert t is None
    assert "INLEXZO / OS" in err


def test_ambiguous_choice_asks_for_brand_and_role_when_not_interactive(tmp_path, tree_dict,
                                                                        monkeypatch):
    g = copy.deepcopy(tree_dict)
    g["roles"] = ["OS", "OCE"]                              # one file serving two roles
    _write(tmp_path, g, "inlexzo_multi.json")
    monkeypatch.setattr(nbq, "TREE_DIR", tmp_path)
    t, err = nbq.resolve_target("INLEXZO", "", interactive=False)
    assert t is None and "pass --brand and --role" in err


# ---- the outline ------------------------------------------------------------------------

def test_outline_speaks_the_document_wording_and_marks_the_position():
    tree = nbq.Tree(TREE)
    lines = nbq.outline(tree, mark="g_access_complete", answered={"g_rx_completed": "yes"})
    text = "\n".join(lines)
    assert "Is access/order complete?" in text                   # source_text, not the id
    assert ">> Is access/order complete?" in text                # current position marked
    assert "[answered: YES]" in text
    # ids are shown ONLY as a bracketed reference for @expect authors — never in place of
    # the document's wording
    assert "[g_access_complete]" in text
    assert text.count("g_access_complete") == text.count("[g_access_complete]")


def test_derived_splits_show_what_the_bot_finds_out_not_a_structural_note():
    tree = nbq.Tree(TREE)
    assert not tree.said("g_patient_identified").startswith("Root split")


def test_answer_labels_carry_their_meaning():
    tree = nbq.Tree(TREE)
    label = tree.answer_label("g_workflow_barrier", "no")
    assert label.startswith("NO") and "ready" in label


def test_the_script_checks_read_the_debrief_cores_node_and_stage():
    """Since the debrief core shipped, a script's `stage=` check always failed and `never-asks=` always passed on it: its
    turns carry `debrief.node` / `debrief.stage`, and the checks read the legacy core's `qg_*` fields. Found on the
    domain team's review scripts (2026-09-22): the probe was asked on the transcript and 'never asked' in the verdict."""
    from pathlib import Path
    from types import SimpleNamespace

    from callbot.apps.nbq import Tree, evaluate

    tree = Tree(Path("fixtures/jnj/query_graphs/inlexzo_os.json"))

    def turn(node, stage=""):
        return {"type": "turn", "rep": "...", "bot": "...", "notes": [],
                "raw": {"core": "debrief", "kind": "ASK", "debrief": {"node": node, "stage": stage}}}

    sess = SimpleNamespace(tree=tree, events=[turn("id_who"), turn("id_spell_last"), turn("opener_broad"),
                                              turn("no_candidate_barrier", "no_patient"), turn("close", "no_patient"),
                                              {"type": "end", "logged": {}}])
    v = evaluate(sess, "", ["stage=no_patient", "asks=no_candidate_barrier", "never-asks=id_city_state", "never-asks=opener_broad"], set())
    stage, asks, never_city, never_opener = [r["ok"] for r in v["results"][:4]]
    assert stage and asks and never_city and not never_opener, v["results"][:4]
