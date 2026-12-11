"""RapidFuzzResolver — deterministic entity resolution via fuzzy matching (§8.2).

Matches raw string mentions against known product names+aliases and HCP
names+aliases using rapidfuzz.  No LLM, no network.
"""

from __future__ import annotations

from rapidfuzz import fuzz

from callbot.interfaces import Resolver
from callbot.models import HCP, Product, ResolvedEntities
from callbot.registry import register


@register("rapidfuzz", Resolver)
class RapidFuzzResolver(Resolver):
    """Fuzzy entity resolver backed by rapidfuzz token_set_ratio (0-100 scale)."""

    def __init__(self, threshold: float = 80.0) -> None:
        """
        Args:
            threshold: rapidfuzz score threshold (0–100). Scores >= threshold
                       are considered matches.
        """
        self._threshold = threshold

    def resolve_mentions(
        self,
        raw_mentions: list[str],
        products: list[Product],
        people: list[HCP],
    ) -> ResolvedEntities:
        """Fuzzy-match each raw mention against product and HCP names+aliases.

        Returns a ResolvedEntities with matched product_ids, hcp_ids, and
        any mention that fell below threshold in novel_entities.
        """
        product_ids: list[str] = []
        hcp_ids: list[str] = []
        novel_entities: list[str] = []

        for mention in raw_mentions:
            mention_lower = mention.strip().lower()
            if not mention_lower:
                continue

            best_score = 0.0
            best_product_id: str | None = None
            best_hcp_id: str | None = None

            # --- match against products ---
            for product in products:
                candidates = [product.name] + list(product.aliases)
                for candidate in candidates:
                    score = fuzz.token_set_ratio(mention_lower, candidate.lower())
                    if score > best_score:
                        best_score = score
                        best_product_id = product.id
                        best_hcp_id = None  # reset hcp candidate

            # --- match against HCPs ---
            for hcp in people:
                candidates = [hcp.name] + list(hcp.aliases)
                for candidate in candidates:
                    score = fuzz.token_set_ratio(mention_lower, candidate.lower())
                    if score > best_score:
                        best_score = score
                        best_hcp_id = hcp.id
                        best_product_id = None  # reset product candidate

            # --- decision ---
            if best_score >= self._threshold:
                if best_product_id is not None and best_product_id not in product_ids:
                    product_ids.append(best_product_id)
                elif best_hcp_id is not None and best_hcp_id not in hcp_ids:
                    hcp_ids.append(best_hcp_id)
            else:
                novel_entities.append(mention)

        return ResolvedEntities(
            product_ids=product_ids,
            hcp_ids=hcp_ids,
            novel_entities=novel_entities,
        )
