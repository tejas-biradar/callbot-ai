"""Unit tests for NetworkxGraphStore (store.py).

Covers:
- hydrate + CRUD operations
- get_hcp_context (interactions, open commitments/objections, products)
- snapshot / load round-trip (loss-free)
"""

from __future__ import annotations

import json
import os
import tempfile

import pytest

from callbot.models import (
    AgendaItem,
    Commitment,
    HCP,
    Interaction,
    Objection,
    Product,
    Rep,
    Sentiment,
    WorkingSet,
)
from callbot.store import NetworkxGraphStore


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _make_working_set() -> WorkingSet:
    rep = Rep(
        id="rep1",
        name="Alice Rep",
        territory_id="t1",
        hcp_ids=["hcp1", "hcp2"],
        product_ids=["prod1", "prod2"],
    )
    hcps = [
        HCP(id="hcp1", name="Dr. Smith", specialty="cardiology", segment="A"),
        HCP(id="hcp2", name="Dr. Jones", specialty="oncology", segment="B"),
    ]
    products = [
        Product(id="prod1", name="Alphatab", aliases=["Alpha"]),
        Product(id="prod2", name="Betatab", aliases=["Beta"]),
    ]
    interactions = [
        Interaction(
            id="ix1",
            hcp_id="hcp1",
            rep_id="rep1",
            date="2025-01-10",
            products_discussed=["prod1"],
            key_points="Good discussion",
            sentiment=Sentiment.positive,
        ),
    ]
    commitments = [
        Commitment(id="c1", hcp_id="hcp1", text="Send comparison data", status="open"),
        Commitment(id="c2", hcp_id="hcp1", text="Old closed one", status="closed"),
    ]
    objections = [
        Objection(id="o1", hcp_id="hcp1", text="Too expensive", status="open"),
    ]
    cached_agendas = {
        "hcp1": [
            AgendaItem(
                id="ai1",
                hcp_id="hcp1",
                target_slot="products_discussed",
                phrased_question="Which products did we discuss?",
            )
        ]
    }
    return WorkingSet(
        rep=rep,
        hcps=hcps,
        products=products,
        interactions=interactions,
        commitments=commitments,
        objections=objections,
        cached_agendas=cached_agendas,
    )


# ---------------------------------------------------------------------------
# Tests: hydrate + basic queries
# ---------------------------------------------------------------------------

class TestHydrate:
    def test_products_loaded(self):
        store = NetworkxGraphStore()
        ws = _make_working_set()
        store.hydrate(ws)
        prods = store.products()
        ids = {p.id for p in prods}
        assert "prod1" in ids
        assert "prod2" in ids

    def test_hcps_for_rep(self):
        store = NetworkxGraphStore()
        ws = _make_working_set()
        store.hydrate(ws)
        hcps = store.hcps_for_rep("rep1")
        ids = {h.id for h in hcps}
        assert ids == {"hcp1", "hcp2"}

    def test_cached_agenda_loaded(self):
        store = NetworkxGraphStore()
        ws = _make_working_set()
        store.hydrate(ws)
        agenda = store.get_cached_agenda("hcp1")
        assert len(agenda) == 1
        assert agenda[0].id == "ai1"

    def test_hcps_for_rep_empty_for_unknown(self):
        store = NetworkxGraphStore()
        ws = _make_working_set()
        store.hydrate(ws)
        assert store.hcps_for_rep("unknown_rep") == []


# ---------------------------------------------------------------------------
# Tests: get_hcp_context
# ---------------------------------------------------------------------------

class TestGetHcpContext:
    def test_context_interactions(self):
        store = NetworkxGraphStore()
        store.hydrate(_make_working_set())
        ctx = store.get_hcp_context("hcp1")
        assert len(ctx.interactions) == 1
        assert ctx.interactions[0].id == "ix1"

    def test_context_open_commitments_only(self):
        store = NetworkxGraphStore()
        store.hydrate(_make_working_set())
        ctx = store.get_hcp_context("hcp1")
        # Only open commitment c1; closed c2 should be excluded
        assert len(ctx.open_commitments) == 1
        assert ctx.open_commitments[0].id == "c1"

    def test_context_open_objections(self):
        store = NetworkxGraphStore()
        store.hydrate(_make_working_set())
        ctx = store.get_hcp_context("hcp1")
        assert len(ctx.open_objections) == 1
        assert ctx.open_objections[0].text == "Too expensive"

    def test_context_products_discussed(self):
        store = NetworkxGraphStore()
        store.hydrate(_make_working_set())
        ctx = store.get_hcp_context("hcp1")
        assert "Alphatab" in ctx.products_discussed

    def test_context_products_carried(self):
        store = NetworkxGraphStore()
        store.hydrate(_make_working_set())
        ctx = store.get_hcp_context("hcp1")
        assert set(ctx.products_carried) == {"Alphatab", "Betatab"}

    def test_context_segment(self):
        store = NetworkxGraphStore()
        store.hydrate(_make_working_set())
        ctx = store.get_hcp_context("hcp1")
        assert ctx.segment == "A"

    def test_no_interactions_for_hcp2(self):
        store = NetworkxGraphStore()
        store.hydrate(_make_working_set())
        ctx = store.get_hcp_context("hcp2")
        assert ctx.interactions == []
        assert ctx.open_commitments == []

    def test_unknown_hcp_raises(self):
        store = NetworkxGraphStore()
        store.hydrate(_make_working_set())
        with pytest.raises(KeyError):
            store.get_hcp_context("no_such_hcp")


# ---------------------------------------------------------------------------
# Tests: CRUD mutations
# ---------------------------------------------------------------------------

class TestCRUD:
    def test_add_interaction(self):
        store = NetworkxGraphStore()
        store.hydrate(_make_working_set())
        new_ix = Interaction(
            id="ix2",
            hcp_id="hcp1",
            rep_id="rep1",
            date="2025-03-01",
            products_discussed=["prod2"],
            sentiment=Sentiment.neutral,
        )
        store.add_interaction(new_ix)
        ctx = store.get_hcp_context("hcp1")
        ids = {ix.id for ix in ctx.interactions}
        assert "ix2" in ids

    def test_open_and_close_commitment(self):
        store = NetworkxGraphStore()
        store.hydrate(_make_working_set())
        new_c = Commitment(id="c99", hcp_id="hcp2", text="Follow up on trial", status="open")
        store.open_commitment(new_c)
        ctx = store.get_hcp_context("hcp2")
        open_ids = {c.id for c in ctx.open_commitments}
        assert "c99" in open_ids

        store.close_commitment("c99")
        ctx2 = store.get_hcp_context("hcp2")
        open_ids2 = {c.id for c in ctx2.open_commitments}
        assert "c99" not in open_ids2

    def test_add_and_address_objection(self):
        store = NetworkxGraphStore()
        store.hydrate(_make_working_set())
        new_o = Objection(id="o99", hcp_id="hcp2", text="Needs more evidence", status="open")
        store.add_objection(new_o)
        ctx = store.get_hcp_context("hcp2")
        open_ids = {o.id for o in ctx.open_objections}
        assert "o99" in open_ids

        store.address_objection("o99")
        ctx2 = store.get_hcp_context("hcp2")
        open_ids2 = {o.id for o in ctx2.open_objections}
        assert "o99" not in open_ids2

    def test_set_and_get_cached_agenda(self):
        store = NetworkxGraphStore()
        store.hydrate(_make_working_set())
        items = [
            AgendaItem(
                id="ai99",
                hcp_id="hcp2",
                target_slot="samples",
                phrased_question="Did you leave samples?",
            )
        ]
        store.set_cached_agenda("hcp2", items)
        loaded = store.get_cached_agenda("hcp2")
        assert len(loaded) == 1
        assert loaded[0].id == "ai99"


# ---------------------------------------------------------------------------
# Tests: snapshot / load round-trip (loss-free)
# ---------------------------------------------------------------------------

class TestSnapshot:
    def _roundtrip(self, ws: WorkingSet) -> NetworkxGraphStore:
        original = NetworkxGraphStore()
        original.hydrate(ws)
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False, mode="w") as f:
            snap_path = f.name
        try:
            original.snapshot(snap_path)
            restored = NetworkxGraphStore()
            restored.load(snap_path)
        finally:
            os.unlink(snap_path)
        return restored

    def test_products_roundtrip(self):
        ws = _make_working_set()
        store = self._roundtrip(ws)
        ids = {p.id for p in store.products()}
        assert ids == {"prod1", "prod2"}

    def test_hcps_roundtrip(self):
        ws = _make_working_set()
        store = self._roundtrip(ws)
        hcps = store.hcps_for_rep("rep1")
        assert {h.id for h in hcps} == {"hcp1", "hcp2"}

    def test_interactions_roundtrip(self):
        ws = _make_working_set()
        store = self._roundtrip(ws)
        ctx = store.get_hcp_context("hcp1")
        assert len(ctx.interactions) == 1
        assert ctx.interactions[0].id == "ix1"

    def test_commitments_roundtrip(self):
        ws = _make_working_set()
        store = self._roundtrip(ws)
        ctx = store.get_hcp_context("hcp1")
        # Only open commitment preserved correctly
        assert len(ctx.open_commitments) == 1
        assert ctx.open_commitments[0].text == "Send comparison data"

    def test_objections_roundtrip(self):
        ws = _make_working_set()
        store = self._roundtrip(ws)
        ctx = store.get_hcp_context("hcp1")
        assert len(ctx.open_objections) == 1

    def test_cached_agenda_roundtrip(self):
        ws = _make_working_set()
        store = self._roundtrip(ws)
        agenda = store.get_cached_agenda("hcp1")
        assert len(agenda) == 1
        assert agenda[0].id == "ai1"

    def test_mutation_then_roundtrip(self):
        """Mutations made before snapshot are preserved after load."""
        ws = _make_working_set()
        store = NetworkxGraphStore()
        store.hydrate(ws)

        # Add interaction after hydrate
        new_ix = Interaction(
            id="ix_new",
            hcp_id="hcp2",
            rep_id="rep1",
            date="2025-06-01",
            products_discussed=["prod1", "prod2"],
            sentiment=Sentiment.mixed,
        )
        store.add_interaction(new_ix)
        store.close_commitment("c1")

        with tempfile.NamedTemporaryFile(suffix=".json", delete=False, mode="w") as f:
            snap_path = f.name
        try:
            store.snapshot(snap_path)
            restored = NetworkxGraphStore()
            restored.load(snap_path)
        finally:
            os.unlink(snap_path)

        ctx2 = restored.get_hcp_context("hcp2")
        assert any(ix.id == "ix_new" for ix in ctx2.interactions)

        ctx1 = restored.get_hcp_context("hcp1")
        assert not any(c.id == "c1" for c in ctx1.open_commitments)

    def test_snapshot_is_valid_json(self):
        ws = _make_working_set()
        store = NetworkxGraphStore()
        store.hydrate(ws)
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False, mode="w") as f:
            snap_path = f.name
        try:
            store.snapshot(snap_path)
            with open(snap_path, encoding="utf-8") as fh:
                data = json.load(fh)
            assert "hcps" in data
            assert "products" in data
            assert "interactions" in data
        finally:
            os.unlink(snap_path)


class TestNearDuplicateFacts:
    """Dedup was exact-text only, so the rolling extractor re-phrasing one promise each pass
    piled up variants — each resurfacing as its own continuity follow-up next visit."""

    def _store(self):
        from callbot.store import NetworkxGraphStore
        return NetworkxGraphStore()

    def _open(self, store, text, cid):
        from callbot.models import Commitment
        store.open_commitment(Commitment(id=cid, hcp_id="h1", text=text))

    def _texts(self, store):
        return sorted(c.text for c in store._commitments.values() if c.hcp_id == "h1")

    def test_rephrasing_of_an_open_promise_is_rejected(self):
        s = self._store()
        self._open(s, "follow up on the post-BCG patient", "c1")
        self._open(s, "follow up on that post-BCG patient case", "c2")
        self._open(s, "Follow up on the post-BCG patient.", "c3")
        assert len(self._texts(s)) == 1

    def test_genuinely_different_promises_are_kept(self):
        s = self._store()
        self._open(s, "send the comparison dossier", "c1")
        self._open(s, "book the OCE anatomical model demo", "c2")
        assert len(self._texts(s)) == 2

    def test_same_promise_for_a_different_hcp_is_kept(self):
        from callbot.models import Commitment
        s = self._store()
        s.open_commitment(Commitment(id="c1", hcp_id="h1", text="send the dossier"))
        s.open_commitment(Commitment(id="c2", hcp_id="h2", text="send the dossier"))
        assert len(s._commitments) == 2

    def test_a_closed_promise_does_not_block_reopening(self):
        from callbot.models import Commitment
        s = self._store()
        s.open_commitment(Commitment(id="c1", hcp_id="h1", text="send the dossier"))
        s.close_commitment("c1")                    # the promise was kept
        s.open_commitment(Commitment(id="c2", hcp_id="h1", text="send the dossier again"))
        assert "c2" in s._commitments

    def test_objections_are_deduplicated_the_same_way(self):
        from callbot.models import Objection
        s = self._store()
        s.add_objection(Objection(id="o1", hcp_id="h1", text="worried about the procedure"))
        s.add_objection(Objection(id="o2", hcp_id="h1", text="worried about the whole procedure"))
        assert len(s._objections) == 1
