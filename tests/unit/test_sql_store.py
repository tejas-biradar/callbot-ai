"""Unit tests for the SQL-backed durable store (sql_store.py).

Runs fully offline against SQLite (stdlib) — the same code path used for Postgres
in production, differing only by the dialect shim. Covers:
- loss-free snapshot/load round-trip (parity with the file backend)
- the normalized nodes/edges JSONB projection is queryable in plain SQL
- per-rep snapshot-key isolation
- it is a drop-in GraphStore (hot in-memory reads still work)
"""

from __future__ import annotations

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
from callbot.sql_store import SqliteGraphStore, SqlGraphStore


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
            id="ix1", hcp_id="hcp1", rep_id="rep1", date="2025-01-10",
            products_discussed=["prod1"], key_points="Good discussion",
            sentiment=Sentiment.positive,
        ),
    ]
    commitments = [
        Commitment(id="c1", hcp_id="hcp1", text="Send comparison data", status="open"),
        Commitment(id="c2", hcp_id="hcp1", text="Old closed one", status="closed"),
    ]
    objections = [Objection(id="o1", hcp_id="hcp1", text="Too expensive", status="open")]
    cached_agendas = {
        "hcp1": [AgendaItem(id="ai1", hcp_id="hcp1", target_slot="products_discussed",
                            phrased_question="Which products did we discuss?")]
    }
    return WorkingSet(
        rep=rep, hcps=hcps, products=products, interactions=interactions,
        commitments=commitments, objections=objections, cached_agendas=cached_agendas,
    )


@pytest.fixture
def db_path():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    yield path
    try:
        os.unlink(path)
    except OSError:
        pass


class TestRoundTrip:
    def test_snapshot_load_is_loss_free(self, db_path):
        src = SqliteGraphStore(db_path)
        src.hydrate(_make_working_set())
        src.snapshot()
        src.close()

        restored = SqliteGraphStore(db_path)
        restored.load("rep1")

        assert {p.id for p in restored.products()} == {"prod1", "prod2"}
        assert {h.id for h in restored.hcps_for_rep("rep1")} == {"hcp1", "hcp2"}
        ctx = restored.get_hcp_context("hcp1")
        assert len(ctx.interactions) == 1 and ctx.interactions[0].id == "ix1"
        assert len(ctx.open_commitments) == 1
        assert ctx.open_commitments[0].text == "Send comparison data"
        assert len(ctx.open_objections) == 1
        assert restored.get_cached_agenda("hcp1")[0].id == "ai1"
        restored.close()

    def test_mutation_then_roundtrip(self, db_path):
        store = SqliteGraphStore(db_path)
        store.hydrate(_make_working_set())
        store.add_interaction(Interaction(
            id="ix_new", hcp_id="hcp2", rep_id="rep1", date="2025-06-01",
            products_discussed=["prod1", "prod2"], sentiment=Sentiment.mixed,
        ))
        store.close_commitment("c1")
        store.snapshot()
        store.close()

        restored = SqliteGraphStore(db_path)
        restored.load("rep1")
        assert any(ix.id == "ix_new" for ix in restored.get_hcp_context("hcp2").interactions)
        assert not any(c.id == "c1" for c in restored.get_hcp_context("hcp1").open_commitments)
        restored.close()


class TestSqlProjection:
    def test_nodes_and_edges_are_queryable(self, db_path):
        store = SqliteGraphStore(db_path)
        store.hydrate(_make_working_set())
        store.snapshot()
        conn = store._connection()
        cur = conn.cursor()

        cur.execute("SELECT COUNT(*) FROM callbot_nodes WHERE snapshot_key='rep1'")
        assert cur.fetchone()[0] > 0
        # rep covers exactly its two HCPs (one-hop traversal in plain SQL)
        cur.execute(
            "SELECT COUNT(*) FROM callbot_edges "
            "WHERE snapshot_key='rep1' AND src='rep:rep1' AND rel='covers'"
        )
        assert cur.fetchone()[0] == 2
        store.close()

    def test_neighbors_helper(self, db_path):
        store = SqliteGraphStore(db_path)
        store.hydrate(_make_working_set())
        store.snapshot()
        carried = store.neighbors("rep:rep1", rel="carries")
        assert set(carried) == {"product:prod1", "product:prod2"}
        store.close()


class TestKeyIsolation:
    def test_two_reps_do_not_collide(self, db_path):
        a = SqliteGraphStore(db_path)
        a.hydrate(_make_working_set())
        a.snapshot()  # key = "rep1"

        ws2 = _make_working_set()
        ws2 = ws2.model_copy(update={"rep": ws2.rep.model_copy(update={"id": "rep2"})})
        b = SqliteGraphStore(db_path)
        b.hydrate(ws2)
        b.snapshot()  # key = "rep2"

        cur = a._connection().cursor()
        cur.execute("SELECT COUNT(DISTINCT snapshot_key) FROM callbot_state")
        assert cur.fetchone()[0] == 2
        a.close()
        b.close()


class TestDialect:
    def test_unknown_dialect_rejected(self):
        with pytest.raises(ValueError):
            SqlGraphStore("", dialect="mysql")
