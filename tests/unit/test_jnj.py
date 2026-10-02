"""Tests for the synthetic J&J dataset + graph push."""

from __future__ import annotations

from callbot.data.jnj import (
    build_jnj_dataset,
    build_org_graph,
    working_set_for,
)
from callbot.store import NetworkxGraphStore


def test_dataset_has_focus_brands_and_roles():
    ds = build_jnj_dataset()
    names = {b.name for b in ds.brands}
    assert {"Darzalex", "Tremfya"} <= names
    roles = {r.role for r in ds.reps}
    assert {"OS", "DM", "RBD", "NSD", "MSL", "FRM", "OCE", "KAM", "ABS"} <= roles
    assert ds.accounts and ds.hcps and ds.reps


def test_deterministic():
    a = build_jnj_dataset(seed=7)
    b = build_jnj_dataset(seed=7)
    assert [r.id for r in a.reps] == [r.id for r in b.reps]
    assert [x.id for x in a.accounts] == [x.id for x in b.accounts]


def test_hierarchy_reaches_nsd():
    ds = build_jnj_dataset()
    by_id = {r.id: r for r in ds.reps}
    for rep in ds.reps:
        if rep.role in ("OS", "IS"):
            # walk reports_to up to an NSD
            seen, cur = set(), rep
            while cur.manager_id:
                assert cur.manager_id not in seen, "cycle in hierarchy"
                seen.add(cur.manager_id)
                cur = by_id[cur.manager_id]
            assert cur.role == "NSD"


def test_promoting_vs_support_roles():
    ds = build_jnj_dataset()
    for r in ds.reps:
        if r.role in ("OS", "IS"):
            assert r.can_promote and r.product_ids
        if r.role in ("MSL", "FRM", "OCE", "KAM", "ABS"):
            assert r.can_promote is False


def test_some_accounts_have_barriers_and_insights():
    ds = build_jnj_dataset()
    assert any(a.barriers for a in ds.accounts)
    assert any(a.insights for a in ds.accounts)


def test_graph_push_node_and_edge_kinds():
    ds = build_jnj_dataset()
    g = build_org_graph(ds)
    kinds = {d["kind"] for _, d in g.nodes(data=True)}
    rels = {d["rel"] for _, _, d in g.edges(data=True)}
    assert {"division", "region", "brand", "disease_group", "account",
            "hcp", "rep", "barrier", "insight"} <= kinds
    assert {"reports_to", "covers", "calls_on", "promotes", "supports",
            "affiliated_with", "has_barrier", "has_insight", "treats"} <= rels


def test_barrier_node_is_shared_and_queryable():
    ds = build_jnj_dataset()
    # force two accounts to share an identical barrier
    onc = [a for a in ds.accounts if "Oncology" in a.division_focus]
    shared = "Prior authorization required for all bispecifics (Tecvayli/Talvey)"
    onc[0].barriers = [shared]
    onc[1].barriers = [shared]
    g = build_org_graph(ds)
    bnode = next(n for n, d in g.nodes(data=True)
                 if d["kind"] == "barrier" and d["text"] == shared)
    affected = [u for u, _, d in g.in_edges(bnode, data=True) if d["rel"] == "has_barrier"]
    assert len(affected) >= 2  # shared node links multiple accounts


def _os_rep_at_barrier_account(ds):
    barrier_accts = {a.id for a in ds.accounts if a.barriers}
    for r in ds.reps:
        if r.role == "OS":
            for aid in r.account_ids:
                if aid in barrier_accts:
                    h = next((x for x in ds.hcps
                              if aid in x.account_ids and x.id in r.hcp_ids), None)
                    if h:
                        return r, h
    return None, None


def test_account_barriers_pulled_into_context_via_graph():
    from callbot.store import NetworkxGraphStore

    ds = build_jnj_dataset()
    rep, hcp = _os_rep_at_barrier_account(ds)
    assert rep and hcp
    store = NetworkxGraphStore()
    store.hydrate(working_set_for(ds, rep.id))
    ctx = store.get_hcp_context(hcp.id)
    # associated nodes pulled in via HCP -> account -> barrier/insight traversal
    assert ctx.accounts
    assert ctx.account_barriers


def test_barriers_make_agenda_grounded_even_without_history():
    from callbot.legacy.agenda_generator import TemplateAgendaGenerator
    from callbot.store import NetworkxGraphStore

    ds = build_jnj_dataset()
    rep, hcp = _os_rep_at_barrier_account(ds)
    store = NetworkxGraphStore()
    store.hydrate(working_set_for(ds, rep.id))
    ctx = store.get_hcp_context(hcp.id)
    assert not ctx.interactions  # no call history at all

    agenda = TemplateAgendaGenerator().generate(ctx)
    grounded = [a for a in agenda if not a.cold_start and a.source_facts]
    assert grounded, "expected account-grounded agenda items"
    facts = {f for a in grounded for f in a.source_facts}
    assert facts & set(ctx.account_barriers)  # an item cites a real barrier


def test_snapshot_roundtrip_includes_accounts(tmp_path):
    from callbot.store import NetworkxGraphStore

    ds = build_jnj_dataset()
    rep, hcp = _os_rep_at_barrier_account(ds)
    store = NetworkxGraphStore()
    store.hydrate(working_set_for(ds, rep.id))
    path = str(tmp_path / "snap.json")
    store.snapshot(path)

    store2 = NetworkxGraphStore()
    store2.load(path)
    ctx2 = store2.get_hcp_context(hcp.id)
    assert ctx2.account_barriers == store.get_hcp_context(hcp.id).account_barriers


def test_working_set_bridge_hydrates_call_store():
    ds = build_jnj_dataset()
    os_rep = next(r for r in ds.reps if r.role == "OS" and r.hcp_ids)
    ws = working_set_for(ds, os_rep.id)
    assert ws.rep.id == os_rep.id and ws.hcps and ws.products
    store = NetworkxGraphStore()
    store.hydrate(ws)
    ctx = store.get_hcp_context(ws.hcps[0].id)
    assert ctx.hcp.id == ws.hcps[0].id


def test_unknown_rep_is_an_error_not_the_first_os_rep():
    """The loader used to substitute the first OS rep, so a mistyped id started — and would
    log — a call as a different real rep."""
    import pytest

    from callbot.data.jnj import JnjWorkingSetLoader
    from callbot.interfaces import UnknownRepError
    with pytest.raises(UnknownRepError):
        JnjWorkingSetLoader().load_working_set("os_0O1")        # letter O, not zero
    assert JnjWorkingSetLoader().load_working_set("os_001").rep.id == "os_001"
