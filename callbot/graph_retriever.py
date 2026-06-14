"""DeterministicTraversalRetriever — builds RetrievedContext from the GraphStore
using fixed, non-LLM traversal logic (§19.2, §8.3).

No LLM, no network.  The graph store is the only data source.
"""

from __future__ import annotations

from typing import Optional

from callbot.interfaces import GraphRetriever, GraphStore
from callbot.models import RetrievedContext
from callbot.registry import register


@register("deterministic", GraphRetriever)
class DeterministicTraversalRetriever(GraphRetriever):
    """v1 retriever: wraps store.get_hcp_context and derives plain-text summaries."""

    def __init__(self, store: GraphStore) -> None:
        self._store = store

    def retrieve(self, hcp_id: str, intent: Optional[str] = None) -> RetrievedContext:  # noqa: D102
        ctx = self._store.get_hcp_context(hcp_id)
        summaries: list[str] = []

        # Open commitments
        for c in ctx.open_commitments:
            summaries.append(f"Open commitment: {c.text}")

        # Open objections
        for o in ctx.open_objections:
            summaries.append(f"Recurring objection: {o.text}")

        # Account barriers & insights — associated nodes pulled in via the graph
        for b in ctx.account_barriers:
            summaries.append(f"Account barrier: {b}")
        for ins in ctx.account_insights:
            summaries.append(f"Account insight: {ins}")

        # Products not yet discussed (carried but never discussed)
        discussed_set = set(ctx.products_discussed)
        products_not_discussed = [
            pid for pid in ctx.products_carried if pid not in discussed_set
        ]
        if products_not_discussed:
            summaries.append(
                "Products not yet discussed: " + ", ".join(products_not_discussed)
            )

        # Interaction count summary
        if ctx.interactions:
            summaries.append(
                f"Total recorded visits: {len(ctx.interactions)}"
            )
        else:
            summaries.append("No prior visit history — cold start.")

        # Intent hint (informational, not used for traversal in v1)
        if intent:
            summaries.append(f"Current intent hint: {intent}")

        return RetrievedContext(hcp_context=ctx, summaries=summaries)
