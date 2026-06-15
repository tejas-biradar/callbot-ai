"""Unit tests for callbot.data.seed and callbot.data.loader."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from callbot.data.seed import build_seed_working_set, write_fixtures
from callbot.data.loader import SeedLoader
from callbot.models import WorkingSet


# ---------------------------------------------------------------------------
# build_seed_working_set tests
# ---------------------------------------------------------------------------


class TestBuildSeedWorkingSet:
    def test_returns_working_set(self) -> None:
        ws = build_seed_working_set()
        assert isinstance(ws, WorkingSet)

    def test_rep1_exists(self) -> None:
        ws = build_seed_working_set()
        assert ws.rep.id == "rep1"
        assert ws.rep.name == "Alex Morgan"

    def test_rep1_carries_products(self) -> None:
        ws = build_seed_working_set()
        assert len(ws.rep.product_ids) == 3
        product_ids = {p.id for p in ws.products}
        assert all(pid in product_ids for pid in ws.rep.product_ids)

    def test_has_six_hcps(self) -> None:
        ws = build_seed_working_set()
        assert len(ws.hcps) == 6

    def test_dr_sharma_present(self) -> None:
        ws = build_seed_working_set()
        sharma = next((h for h in ws.hcps if h.id == "hcp_sharma"), None)
        assert sharma is not None, "hcp_sharma must be in the working set"
        assert sharma.name == "Dr. Sharma"
        assert sharma.specialty == "Cardiology"
        assert sharma.tier == "A"
        assert sharma.segment == "High Potential"

    def test_sharma_has_no_prior_history(self) -> None:
        """Cold-start scenario: Dr. Sharma has no interactions/commitments/objections."""
        ws = build_seed_working_set()
        assert not any(i.hcp_id == "hcp_sharma" for i in ws.interactions), (
            "Dr. Sharma must have NO prior interactions"
        )
        assert not any(c.hcp_id == "hcp_sharma" for c in ws.commitments), (
            "Dr. Sharma must have NO prior commitments"
        )
        assert not any(o.hcp_id == "hcp_sharma" for o in ws.objections), (
            "Dr. Sharma must have NO prior objections"
        )

    def test_sharma_has_no_cached_agenda(self) -> None:
        ws = build_seed_working_set()
        assert "hcp_sharma" not in ws.cached_agendas, (
            "Dr. Sharma must have no cached agenda (cold-start)"
        )

    def test_other_hcps_have_interactions(self) -> None:
        ws = build_seed_working_set()
        hcp_ids_with_history = {i.hcp_id for i in ws.interactions}
        assert len(hcp_ids_with_history) >= 4, (
            "At least 4 non-Sharma HCPs must have prior interactions"
        )
        assert "hcp_sharma" not in hcp_ids_with_history

    def test_products_have_aliases(self) -> None:
        ws = build_seed_working_set()
        cardiox = next((p for p in ws.products if p.id == "prod_cardiox"), None)
        assert cardiox is not None
        assert len(cardiox.aliases) >= 1

    def test_three_products(self) -> None:
        ws = build_seed_working_set()
        assert len(ws.products) == 3
        names = {p.name for p in ws.products}
        assert "Cardiox" in names
        assert "Neuroline" in names
        assert "Pulmoease" in names

    def test_rep1_hcp_ids_match_hcps(self) -> None:
        ws = build_seed_working_set()
        hcp_id_set = {h.id for h in ws.hcps}
        for hid in ws.rep.hcp_ids:
            assert hid in hcp_id_set, f"rep.hcp_ids contains {hid!r} but no matching HCP"

    def test_commitments_reference_valid_hcps(self) -> None:
        ws = build_seed_working_set()
        hcp_id_set = {h.id for h in ws.hcps}
        for c in ws.commitments:
            assert c.hcp_id in hcp_id_set

    def test_objections_reference_valid_hcps(self) -> None:
        ws = build_seed_working_set()
        hcp_id_set = {h.id for h in ws.hcps}
        for o in ws.objections:
            assert o.hcp_id in hcp_id_set


# ---------------------------------------------------------------------------
# write_fixtures + SeedLoader round-trip tests
# ---------------------------------------------------------------------------


class TestWriteFixturesAndLoader:
    def test_write_creates_all_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write_fixtures(fixtures_dir=tmp)
            assert (Path(tmp) / "products.json").exists()
            assert (Path(tmp) / "hcps.json").exists()
            assert (Path(tmp) / "history.json").exists()

    def test_products_json_valid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write_fixtures(fixtures_dir=tmp)
            data = json.loads((Path(tmp) / "products.json").read_text(encoding="utf-8"))
            assert isinstance(data, list)
            assert len(data) == 3
            # Each entry must have required fields.
            for p in data:
                assert "id" in p
                assert "name" in p
                assert "aliases" in p

    def test_hcps_json_valid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write_fixtures(fixtures_dir=tmp)
            data = json.loads((Path(tmp) / "hcps.json").read_text(encoding="utf-8"))
            assert isinstance(data, list)
            assert len(data) == 6
            sharma = next((h for h in data if h["id"] == "hcp_sharma"), None)
            assert sharma is not None
            assert sharma["name"] == "Dr. Sharma"

    def test_history_json_structure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write_fixtures(fixtures_dir=tmp)
            history = json.loads((Path(tmp) / "history.json").read_text(encoding="utf-8"))
            assert "reps" in history
            assert "interactions" in history
            assert "commitments" in history
            assert "objections" in history
            assert "cached_agendas" in history
            assert len(history["reps"]) == 1
            assert history["reps"][0]["id"] == "rep1"

    def test_write_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write_fixtures(fixtures_dir=tmp)
            products_first = (Path(tmp) / "products.json").read_text(encoding="utf-8")
            write_fixtures(fixtures_dir=tmp)
            products_second = (Path(tmp) / "products.json").read_text(encoding="utf-8")
            assert products_first == products_second

    def test_seed_loader_loads_rep1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write_fixtures(fixtures_dir=tmp)
            loader = SeedLoader(fixtures_dir=tmp)
            ws = loader.load_working_set("rep1")
            assert isinstance(ws, WorkingSet)
            assert ws.rep.id == "rep1"

    def test_seed_loader_panel_has_six_hcps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write_fixtures(fixtures_dir=tmp)
            loader = SeedLoader(fixtures_dir=tmp)
            ws = loader.load_working_set("rep1")
            assert len(ws.hcps) == 6

    def test_seed_loader_panel_includes_sharma(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write_fixtures(fixtures_dir=tmp)
            loader = SeedLoader(fixtures_dir=tmp)
            ws = loader.load_working_set("rep1")
            hcp_ids = {h.id for h in ws.hcps}
            assert "hcp_sharma" in hcp_ids

    def test_seed_loader_sharma_no_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write_fixtures(fixtures_dir=tmp)
            loader = SeedLoader(fixtures_dir=tmp)
            ws = loader.load_working_set("rep1")
            assert not any(i.hcp_id == "hcp_sharma" for i in ws.interactions)
            assert "hcp_sharma" not in ws.cached_agendas

    def test_seed_loader_has_products(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write_fixtures(fixtures_dir=tmp)
            loader = SeedLoader(fixtures_dir=tmp)
            ws = loader.load_working_set("rep1")
            assert len(ws.products) == 3

    def test_seed_loader_fallback_when_fixtures_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # Don't write fixtures — loader should fall back to in-memory seed.
            loader = SeedLoader(fixtures_dir=tmp)
            ws = loader.load_working_set("rep1")
            assert isinstance(ws, WorkingSet)
            assert ws.rep.id == "rep1"
            # Sharma still present via fallback
            assert any(h.id == "hcp_sharma" for h in ws.hcps)

    def test_seed_loader_products_match_rep_product_ids(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write_fixtures(fixtures_dir=tmp)
            loader = SeedLoader(fixtures_dir=tmp)
            ws = loader.load_working_set("rep1")
            product_ids = {p.id for p in ws.products}
            for pid in ws.rep.product_ids:
                assert pid in product_ids
