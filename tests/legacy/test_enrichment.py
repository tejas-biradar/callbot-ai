"""Unit: live graph enrichment (§E1/E3) — idempotent structured barrier upserts,
categorization (incl. a J-code billing example), and the no-repeat dedup guarantee."""

from __future__ import annotations

from callbot.data.jnj import JnjWorkingSetLoader, build_jnj_dataset, working_set_for
from callbot.models import Interaction
from callbot.legacy.session import enrich_store_from_interaction
from callbot.store import NetworkxGraphStore, categorize_barrier


def _store_with_account():
    ds = build_jnj_dataset()
    rep_id, hcp_id = JnjWorkingSetLoader.first_barrier_os(ds)
    store = NetworkxGraphStore()
    store.hydrate(working_set_for(ds, rep_id))
    return store, hcp_id


def test_categorize():
    assert categorize_barrier("Darzalex J9144 billing denial, NDC units mismatch") == "billing"
    assert categorize_barrier("prior authorization / step therapy required") == "prior_auth"
    assert categorize_barrier("P&T committee review pending") == "formulary"
    assert categorize_barrier("co-pay too high for patients") == "copay"
    assert categorize_barrier("she had general access questions") == "access"


def test_add_barrier_is_idempotent_and_structured():
    store, hcp_id = _store_with_account()
    acct = store.account_for_hcp(hcp_id)
    assert acct is not None

    text = "Darzalex J9144 billing denial — NDC-to-J-code units mismatch"
    nid = store.add_barrier(acct, text, source="in_call", turn=2)
    assert nid, "first add returns a new node id"
    assert store.add_barrier(acct, text) is None, "re-adding the same barrier is a no-op (no-repeat)"

    ctx = store.get_hcp_context(hcp_id)
    assert text in ctx.account_barriers
    node = next(n for n in ctx.account_barrier_nodes if n["id"] == nid)
    assert node["category"] == "billing"
    assert node["code"] == "J9144"
    assert node["source"] == "in_call"
    assert node["needs_followup"] is True

    # once the agent has raised it, it's cleared -> won't be re-probed
    store.mark_followups_done([nid])
    ctx2 = store.get_hcp_context(hcp_id)
    node2 = next(n for n in ctx2.account_barrier_nodes if n["id"] == nid)
    assert node2["needs_followup"] is False


def test_barrier_semantic_dedup():
    """Paraphrases of the same issue (from re-extraction) collapse to one node."""
    store, hcp_id = _store_with_account()
    acct = store.account_for_hcp(hcp_id)
    before = len(store.get_hcp_context(hcp_id).account_barriers)

    # 4 paraphrases of ONE issue + 2 of a second issue (verbatim from a real call)
    meds = [
        "Concern that medication may not reach hospital before procedure",
        "Concern that meds may not be reaching hospital before procedure",
        "Concern that medications may not reach hospital before procedure",
        "Concern that medications might not arrive at hospital before the procedure",
    ]
    office = ["Difficulty getting to the office", "Difficulty in reaching the office"]
    added = [store.add_barrier(acct, t, source="in_call") for t in meds + office]

    # only the FIRST of each cluster creates a node; the rest are semantic dupes -> None
    assert sum(1 for a in added if a) == 2, "two distinct issues, not six near-duplicates"
    in_call = [n for n in store.get_hcp_context(hcp_id).account_barrier_nodes
               if n["source"] == "in_call"]
    assert len(in_call) == 2
    # a genuinely different barrier still gets added
    assert store.add_barrier(acct, "Prior authorization required for the bispecific") is not None


def test_enrich_from_interaction_writes_live_facts():
    store, hcp_id = _store_with_account()
    before = len(store.get_hcp_context(hcp_id).account_barriers)

    it = Interaction(
        id="t1", hcp_id=hcp_id, rep_id="os_x",
        objections=["Pharmacy flagged a J3590 unclassified-drug billing issue"],
        commitments=["send the comparison dossier next week"],
    )
    new_ids = enrich_store_from_interaction(store, hcp_id, it, turn=3, session_id="s1")
    assert len(new_ids) == 1

    ctx = store.get_hcp_context(hcp_id)
    assert len(ctx.account_barriers) == before + 1
    new_node = next(n for n in ctx.account_barrier_nodes if n["id"] == new_ids[0])
    assert new_node["category"] == "billing" and new_node["source"] == "in_call"
    assert any(c.text.startswith("send the comparison dossier") for c in ctx.open_commitments)

    # re-running the same extraction (rolling fires every N turns) adds nothing new
    assert enrich_store_from_interaction(store, hcp_id, it, turn=6) == []
