"""SeedLoader — WorkingSetLoader that reads from fixture JSON files (§19.8)."""

from __future__ import annotations

import json
from pathlib import Path

from callbot.data.seed import build_seed_working_set
from callbot.interfaces import WorkingSetLoader
from callbot.models import (
    AgendaItem,
    Commitment,
    HCP,
    Interaction,
    Objection,
    Product,
    Rep,
    WorkingSet,
)
from callbot.registry import register


@register("seed", WorkingSetLoader)
class SeedLoader(WorkingSetLoader):
    """Loads a WorkingSet for a rep from fixture JSON files.

    Falls back to the in-memory ``build_seed_working_set()`` if any fixture
    file is missing, so the system bootstraps cleanly even before
    ``write_fixtures()`` has been run.
    """

    def __init__(self, fixtures_dir: str = "fixtures") -> None:
        self._fixtures_dir = Path(fixtures_dir)

    # ------------------------------------------------------------------
    # WorkingSetLoader interface
    # ------------------------------------------------------------------

    def load_working_set(self, rep_id: str) -> WorkingSet:
        products_file = self._fixtures_dir / "products.json"
        hcps_file = self._fixtures_dir / "hcps.json"
        history_file = self._fixtures_dir / "history.json"

        if not (products_file.exists() and hcps_file.exists() and history_file.exists()):
            # Fixtures missing — fall back to in-memory seed.
            ws = build_seed_working_set()
            return self._filter_for_rep(ws, rep_id)

        products = [Product(**p) for p in json.loads(products_file.read_text(encoding="utf-8"))]
        hcps = [HCP(**h) for h in json.loads(hcps_file.read_text(encoding="utf-8"))]

        history_raw = json.loads(history_file.read_text(encoding="utf-8"))
        reps = [Rep(**r) for r in history_raw.get("reps", [])]
        interactions = [Interaction(**i) for i in history_raw.get("interactions", [])]
        commitments = [Commitment(**c) for c in history_raw.get("commitments", [])]
        objections = [Objection(**o) for o in history_raw.get("objections", [])]
        cached_agendas_raw: dict[str, list[dict]] = history_raw.get("cached_agendas", {})
        cached_agendas: dict[str, list[AgendaItem]] = {
            hcp_id: [AgendaItem(**item) for item in items]
            for hcp_id, items in cached_agendas_raw.items()
        }

        # Find the requested rep.
        rep = next((r for r in reps if r.id == rep_id), None)
        if rep is None:
            # Rep not in fixtures — fall back to seed.
            ws = build_seed_working_set()
            return self._filter_for_rep(ws, rep_id)

        # Filter to this rep's panel.
        rep_hcp_ids = set(rep.hcp_ids)
        panel_hcps = [h for h in hcps if h.id in rep_hcp_ids]
        panel_hcp_ids = {h.id for h in panel_hcps}

        panel_interactions = [i for i in interactions if i.hcp_id in panel_hcp_ids]
        panel_commitments = [c for c in commitments if c.hcp_id in panel_hcp_ids]
        panel_objections = [o for o in objections if o.hcp_id in panel_hcp_ids]
        panel_agendas = {
            hcp_id: items
            for hcp_id, items in cached_agendas.items()
            if hcp_id in panel_hcp_ids
        }

        rep_product_ids = set(rep.product_ids)
        panel_products = [p for p in products if p.id in rep_product_ids]

        return WorkingSet(
            rep=rep,
            hcps=panel_hcps,
            products=panel_products,
            interactions=panel_interactions,
            commitments=panel_commitments,
            objections=panel_objections,
            cached_agendas=panel_agendas,
        )

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _filter_for_rep(ws: WorkingSet, rep_id: str) -> WorkingSet:
        """Return a copy of *ws* filtered to the rep with *rep_id*."""
        if ws.rep.id != rep_id:
            # Never serve another rep's panel under this id (see UnknownRepError).
            from callbot.interfaces import UnknownRepError
            raise UnknownRepError(rep_id)

        rep = ws.rep
        rep_hcp_ids = set(rep.hcp_ids)
        panel_hcps = [h for h in ws.hcps if h.id in rep_hcp_ids]
        panel_hcp_ids = {h.id for h in panel_hcps}

        return WorkingSet(
            rep=rep,
            hcps=panel_hcps,
            products=[p for p in ws.products if p.id in set(rep.product_ids)],
            interactions=[i for i in ws.interactions if i.hcp_id in panel_hcp_ids],
            commitments=[c for c in ws.commitments if c.hcp_id in panel_hcp_ids],
            objections=[o for o in ws.objections if o.hcp_id in panel_hcp_ids],
            cached_agendas={
                hcp_id: items
                for hcp_id, items in ws.cached_agendas.items()
                if hcp_id in panel_hcp_ids
            },
        )
