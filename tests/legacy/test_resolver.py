"""Unit tests for RapidFuzzResolver (resolver.py).

Covers:
- Exact name match -> correct product_id / hcp_id
- Alias match -> correct id
- Misspelling match -> correct id (above threshold)
- Below-threshold mention -> goes to novel_entities
- Multiple mentions in one call
"""

from __future__ import annotations

import pytest

from callbot.models import HCP, Product
from callbot.legacy.resolver import RapidFuzzResolver


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

PRODUCTS = [
    Product(id="prod_alpha", name="Alphatab", aliases=["Alpha", "AlphaTab 10mg"]),
    Product(id="prod_beta", name="Betatrex", aliases=["Betax", "BTX"]),
]

HCPS = [
    HCP(id="hcp_sharma", name="Dr. Sharma", aliases=["Sharma", "Dr S"]),
    HCP(id="hcp_jones", name="Dr. Jones", aliases=["Jones"]),
]


# ---------------------------------------------------------------------------
# Tests: exact / alias matches
# ---------------------------------------------------------------------------

class TestExactMatch:
    def test_product_exact_name(self):
        resolver = RapidFuzzResolver(threshold=80.0)
        result = resolver.resolve_mentions(["Alphatab"], PRODUCTS, HCPS)
        assert "prod_alpha" in result.product_ids
        assert result.novel_entities == []

    def test_product_alias_match(self):
        resolver = RapidFuzzResolver(threshold=80.0)
        result = resolver.resolve_mentions(["Alpha"], PRODUCTS, HCPS)
        assert "prod_alpha" in result.product_ids

    def test_hcp_name_match(self):
        resolver = RapidFuzzResolver(threshold=80.0)
        result = resolver.resolve_mentions(["Dr. Sharma"], PRODUCTS, HCPS)
        assert "hcp_sharma" in result.hcp_ids
        assert result.novel_entities == []

    def test_hcp_alias_match(self):
        resolver = RapidFuzzResolver(threshold=80.0)
        result = resolver.resolve_mentions(["Sharma"], PRODUCTS, HCPS)
        assert "hcp_sharma" in result.hcp_ids


# ---------------------------------------------------------------------------
# Tests: misspelling (close match)
# ---------------------------------------------------------------------------

class TestMisspellingMatch:
    def test_product_misspelling(self):
        """'Alphatabb' is close enough to 'Alphatab' to match above 80."""
        resolver = RapidFuzzResolver(threshold=80.0)
        result = resolver.resolve_mentions(["Alphatabb"], PRODUCTS, HCPS)
        assert "prod_alpha" in result.product_ids
        assert result.novel_entities == []

    def test_hcp_misspelling(self):
        """'Dr Sharme' should still resolve to Dr. Sharma."""
        resolver = RapidFuzzResolver(threshold=70.0)  # slightly lower threshold
        result = resolver.resolve_mentions(["Dr Sharme"], PRODUCTS, HCPS)
        assert "hcp_sharma" in result.hcp_ids


# ---------------------------------------------------------------------------
# Tests: below-threshold -> novel
# ---------------------------------------------------------------------------

class TestBelowThreshold:
    def test_completely_unknown_entity(self):
        resolver = RapidFuzzResolver(threshold=80.0)
        result = resolver.resolve_mentions(["XyzzyWonder"], PRODUCTS, HCPS)
        assert result.product_ids == []
        assert result.hcp_ids == []
        assert "XyzzyWonder" in result.novel_entities

    def test_partial_match_below_threshold_at_100(self):
        """With threshold=100 even close matches should fail (novel)."""
        resolver = RapidFuzzResolver(threshold=100.0)
        result = resolver.resolve_mentions(["Alphatabb"], PRODUCTS, HCPS)
        # misspelling shouldn't be 100
        assert "Alphatabb" in result.novel_entities


# ---------------------------------------------------------------------------
# Tests: multiple mentions
# ---------------------------------------------------------------------------

class TestMultipleMentions:
    def test_mixed_results(self):
        resolver = RapidFuzzResolver(threshold=80.0)
        mentions = ["Alphatab", "XyzzyWonder", "Dr. Jones"]
        result = resolver.resolve_mentions(mentions, PRODUCTS, HCPS)
        assert "prod_alpha" in result.product_ids
        assert "hcp_jones" in result.hcp_ids
        assert "XyzzyWonder" in result.novel_entities

    def test_no_duplicates_in_product_ids(self):
        resolver = RapidFuzzResolver(threshold=80.0)
        mentions = ["Alphatab", "Alpha"]  # Both resolve to prod_alpha
        result = resolver.resolve_mentions(mentions, PRODUCTS, HCPS)
        assert result.product_ids.count("prod_alpha") == 1

    def test_empty_mentions(self):
        resolver = RapidFuzzResolver(threshold=80.0)
        result = resolver.resolve_mentions([], PRODUCTS, HCPS)
        assert result.product_ids == []
        assert result.hcp_ids == []
        assert result.novel_entities == []
