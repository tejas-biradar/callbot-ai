"""QueryGraph traversal + the INLEXZO/OS tree's own invariants (offline, no models).

The graph is CONFIG written by the domain team, so the file itself is under test: every
edge must resolve, every branch must be reachable, and - the one that bites in production -
any gate answer that moves the HCP to a different stage must PERSIST that stage, or a call
ending on that answer resumes at the wrong question next visit.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from callbot.legacy.query_graph import QueryGraph

GRAPH_PATH = Path("fixtures/jnj/query_graphs/inlexzo_os.json")


@pytest.fixture(scope="module")
def qg() -> QueryGraph:
    g = QueryGraph.load(GRAPH_PATH)
    assert g is not None and g, f"could not load {GRAPH_PATH}"
    return g


# ---- loading / degradation -------------------------------------------------------

def test_missing_file_returns_none():
    assert QueryGraph.load("fixtures/does/not/exist.json") is None


def test_empty_graph_is_falsy():
    assert not QueryGraph({})


def test_unknown_ids_degrade_quietly():
    g = QueryGraph({})
    assert g.node("nope") is None
    assert g.entry("nope") is None
    assert g.outcomes("nope") == []
    assert g.advance("nope", "yes") is None
    assert g.branch_topics("nope") == []


# ---- traversal -------------------------------------------------------------------

def test_entry_per_stage(qg: QueryGraph):
    assert qg.entry("unknown") == "g_patient_identified"
    assert qg.entry("exec_access") == "g_access_complete"
    assert qg.entry("monitoring") == "g_treatment_ongoing"


def test_unknown_stage_falls_back_to_first_contact(qg: QueryGraph):
    assert qg.entry("not_a_stage") == qg.entry("unknown")


def test_gate_advance_sets_stage(qg: QueryGraph):
    assert qg.advance("g_access_complete", "no") == ("c_access_barrier", "")
    nxt, stage = qg.advance("g_access_complete", "yes")
    assert (nxt, stage) == ("g_insertion_scheduled", "exec_scheduling")


def test_advance_is_case_insensitive_and_rejects_unknown(qg: QueryGraph):
    assert qg.advance("g_patient_barrier", "NO")[0] == "g_workflow_barrier"
    assert qg.advance("g_patient_barrier", "maybe") is None
    assert qg.advance("g_patient_barrier", "") is None


def test_outcomes_put_the_likely_answer_first(qg: QueryGraph):
    # the pre-phrase order matters: the most probable answer is rendered first
    for nid, node in qg._d["nodes"].items():
        if node.get("kind") != "gate":
            continue
        assert qg.outcomes(nid)[0][0] == node["likely"], nid


def test_three_way_gate(qg: QueryGraph):
    answers = {a for a, _to, _st in qg.outcomes("g_treatment_ongoing")}
    assert answers == {"ongoing", "modified", "discontinued"}


def test_branch_is_capped_and_starts_where_asked(qg: QueryGraph):
    topics = qg.branch("g_workflow_barrier")
    assert 0 < len(topics) <= qg.pool_cap
    assert topics[0][0] == "g_workflow_barrier"


def test_branch_spans_upcoming_stages_so_one_missed_answer_cannot_empty_it(qg: QueryGraph):
    """Most gates are their own stage; a stage-local pool would be a single node, and popping
    it leaves the checklist empty (which handed whole calls to the generic detours)."""
    ids = [nid for nid, _t in qg.branch("g_workflow_barrier")]
    assert len(ids) > 1
    assert len({qg.stage_of(n) for n in ids}) > 1
    # stage-local is still available, and is the degenerate single-node case
    local = qg.branch("g_workflow_barrier", cross_stage=False)
    assert [n for n, _t in local] == ["g_workflow_barrier"]


def test_branch_never_walks_past_a_terminal(qg: QueryGraph):
    ids = [nid for nid, _t in qg.branch("g_anything_notable", cap=99)]
    assert "end_routine_monitoring" not in ids


def test_walk_terminates_on_a_cycle():
    g = QueryGraph({"nodes": {
        "a": {"kind": "topic", "stage": "s", "topic": "A", "next": "b"},
        "b": {"kind": "topic", "stage": "s", "topic": "B", "next": "a"},
    }, "stages": {"s": {"entry": "a"}}})
    assert list(g.walk("a")) == ["a", "b"]


def test_node_for_topic_round_trips(qg: QueryGraph):
    assert qg.node_for_topic(qg.topic("g_rx_completed")) == "g_rx_completed"
    assert qg.node_for_topic("something nobody asked") is None
    assert qg.node_for_topic("") is None


def test_categories_resolve_to_the_closed_set(qg: QueryGraph):
    cats = qg.categories("c_workflow_barrier")
    assert {c["id"] for c in cats} >= {"staff_readiness", "procedure_room", "other"}
    assert qg.categories("g_rx_completed") == []


def test_tolerability_category_is_marked_for_safety_routing(qg: QueryGraph):
    cats = {c["id"]: c for c in qg.categories("c_notable_issue")}
    assert cats["tolerability_safety"].get("safety_route") is True


# ---- the tree file's own invariants ----------------------------------------------

def _raw() -> dict:
    return json.loads(GRAPH_PATH.read_text(encoding="utf-8"))


def test_every_edge_resolves():
    g = _raw()
    nodes, stages, cats = g["nodes"], g["stages"], g["categories"]
    for sid, st in stages.items():
        assert st["entry"] in nodes, f"stage {sid} entry"
    for nid, n in nodes.items():
        for ans, e in (n.get("on") or {}).items():
            assert e["to"] in nodes, f"{nid}.on.{ans}"
            assert e.get("set_stage", "") in ("", *stages), f"{nid}.on.{ans} stage"
        if "next" in n:
            assert n["next"] in nodes, f"{nid}.next"
        for t in n.get("transitions", []):
            assert t["to"] in nodes and t["when"] in g["signals"], nid
        if "categories" in n:
            assert n["categories"] in cats, nid
        if n["kind"] != "terminal":
            assert n["stage"] in stages, nid
            assert n["expects"] in ("closed_answer", "free_text"), nid


def test_every_node_is_reachable_from_some_stage_entry():
    g = _raw()
    nodes, seen = g["nodes"], set()
    stack = [st["entry"] for st in g["stages"].values()]
    while stack:
        nid = stack.pop()
        if nid in seen:
            continue
        seen.add(nid)
        n = nodes[nid]
        stack += [e["to"] for e in (n.get("on") or {}).values()]
        stack += [n["next"]] if "next" in n else []
        stack += [t["to"] for t in n.get("transitions", [])]
    assert set(nodes) == seen, f"unreachable: {sorted(set(nodes) - seen)}"


def test_a_stage_change_is_always_persisted():
    """The continuity invariant: if an answer lands the HCP in a node belonging to a
    DIFFERENT stage, that stage must be written, else the next visit re-asks what we know."""
    g = _raw()
    nodes = g["nodes"]
    for nid, n in nodes.items():
        if n["kind"] != "gate":
            continue
        for ans, e in n["on"].items():
            tgt = nodes[e["to"]]
            if tgt["kind"] == "terminal":
                continue
            declared, target_stage = e.get("set_stage"), tgt["stage"]
            if target_stage != n["stage"]:
                assert declared == target_stage, f"{nid}.on.{ans} loses the stage change"
            if declared:
                assert declared == target_stage, f"{nid}.on.{ans} stage/target disagree"


def test_gate_fanout_within_the_declared_speculation_budget():
    g = _raw()
    cap = g["speculation"]["max_outcomes"]
    for nid, n in g["nodes"].items():
        if n["kind"] == "gate":
            assert len(n["on"]) <= cap, nid


def test_topics_are_debrief_intents_not_verbatim_clinical_questions():
    """Topics are handed to the phraser as BotAction.topic and are prompt tokens on the
    latency path - they must stay short, and must never be the domain team's raw wording."""
    g = _raw()
    for nid, n in g["nodes"].items():
        topic = n.get("topic")
        if not topic:
            continue
        assert len(topic.split()) <= 16, f"{nid} topic too long for the on-path prompt"
        assert not topic.endswith("?"), f"{nid} topic should be an intent, not a question"
        assert topic == topic.strip()


def test_product_binding_matches_the_dataset():
    """The tree is bound per (brand, ROLE) — a file declares its own product and roles."""
    from callbot.data.jnj import build_jnj_dataset, load_query_graphs
    g = _raw()
    registry = load_query_graphs()
    assert registry[g["product_id"]]["OS"]["id"] == g["id"]
    ds = build_jnj_dataset()
    inlexzo = next(b for b in ds.brands if b.id == g["product_id"])
    assert inlexzo.graph_for_role("OS").get("id") == g["id"], "not attached for OS"
    # a role with no tree for this brand falls back to the flat checklist
    assert inlexzo.graph_for_role("MSL") == {}
    assert inlexzo.followups, "flat fallback must survive for other roles"
    # brands without any tree keep their flat checklist
    tremfya = next(b for b in ds.brands if b.id == "brand_tremfya")
    assert tremfya.query_graphs == {} and tremfya.followups


def test_registry_skips_malformed_files(tmp_path):
    from callbot.data.jnj import load_query_graphs
    (tmp_path / "broken.json").write_text("{not json", encoding="utf-8")
    (tmp_path / "no_product.json").write_text('{"nodes": {}}', encoding="utf-8")
    (tmp_path / "ok.json").write_text(
        '{"product_id": "brand_x", "roles": ["OS", "OCE"], "nodes": {"n": {"kind": "gate"}}}',
        encoding="utf-8")
    reg = load_query_graphs(str(tmp_path))
    assert set(reg) == {"brand_x"}
    assert set(reg["brand_x"]) == {"OS", "OCE"}      # one file, two roles


def test_missing_graph_dir_is_not_an_error():
    from callbot.data.jnj import load_query_graphs
    assert load_query_graphs("fixtures/nope/query_graphs") == {}
