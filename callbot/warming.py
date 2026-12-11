"""Proactive hot-load / pre-warmed in-memory graphs (§19.8).

Speed rule: the hot path reads in-process RAM only. The `GraphWarmer` keeps each
active rep's working subgraph resident *before* a call (eager / scheduled), with
LRU + TTL eviction to bound memory. `get()` falls back to lazy on-demand warming
— the resiliency floor — so a cold rep never breaks a call, it's just slower once.

`AffinityRouter` partitions reps across nodes by stable consistent hashing, so a
rep's calls land on the node that holds their hot subgraph (keeps traversals
in-process while the whole field force is large).

This module depends only on interfaces + injected factories (no concrete graph
backend), so it stays pluggable per §18.
"""

from __future__ import annotations

import hashlib
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Callable, Iterable

from callbot.interfaces import GraphRetriever, GraphStore, WorkingSetLoader


def _stable_hash(s: str) -> int:
    """Process-stable hash (Python's built-in hash() is salted per run)."""
    return int(hashlib.blake2b(s.encode("utf-8"), digest_size=8).hexdigest(), 16)


class AffinityRouter:
    """Maps rep_id -> node via consistent hashing; serves rep affinity (§19.4)."""

    def __init__(self, num_nodes: int = 1) -> None:
        self.num_nodes = max(1, num_nodes)

    def node_for(self, rep_id: str) -> int:
        return _stable_hash(rep_id) % self.num_nodes

    def owns(self, rep_id: str, node_id: int) -> bool:
        return self.node_for(rep_id) == (node_id % self.num_nodes)

    def assigned_reps(self, rep_ids: Iterable[str], node_id: int) -> list[str]:
        return [r for r in rep_ids if self.owns(r, node_id)]


@dataclass
class _Entry:
    store: GraphStore
    retriever: GraphRetriever
    warmed_at: float
    last_access: float
    warm_ms: float


class GraphWarmer:
    """Per-rep in-memory graph cache, served hot (§19.8)."""

    def __init__(
        self,
        loader: WorkingSetLoader,
        store_factory: Callable[[], GraphStore],
        retriever_factory: Callable[[GraphStore], GraphRetriever],
        max_hot_reps: int = 64,
        ttl_seconds: float = 0.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._loader = loader
        self._store_factory = store_factory
        self._retriever_factory = retriever_factory
        self._max = max(1, max_hot_reps)
        self._ttl = ttl_seconds
        self._clock = clock
        self._hot: "OrderedDict[str, _Entry]" = OrderedDict()
        # stats
        self.hits = 0
        self.misses = 0  # lazy (cold/stale) warms via get()
        self.evictions = 0
        self.warms = 0
        self.skipped: list[str] = []   # unknown rep ids passed to warm_all

    # ---- freshness / eviction ------------------------------------------------

    def _fresh(self, e: _Entry) -> bool:
        return self._ttl <= 0 or (self._clock() - e.warmed_at) <= self._ttl

    def _evict_over_capacity(self) -> None:
        while len(self._hot) > self._max:
            self._hot.popitem(last=False)  # drop least-recently-used
            self.evictions += 1

    def evict_stale(self) -> int:
        """Drop entries past TTL (scheduled sweep). Returns count evicted."""
        if self._ttl <= 0:
            return 0
        now = self._clock()
        stale = [r for r, e in self._hot.items() if (now - e.warmed_at) > self._ttl]
        for r in stale:
            del self._hot[r]
            self.evictions += 1
        return len(stale)

    # ---- warming -------------------------------------------------------------

    def warm(self, rep_id: str) -> GraphStore:
        """(Re)load a rep's working set into a fresh in-memory graph and cache it."""
        t0 = time.perf_counter()
        ws = self._loader.load_working_set(rep_id)
        store = self._store_factory()
        store.hydrate(ws)
        retriever = self._retriever_factory(store)
        warm_ms = (time.perf_counter() - t0) * 1000.0

        now = self._clock()
        self._hot[rep_id] = _Entry(store, retriever, now, now, warm_ms)
        self._hot.move_to_end(rep_id)
        self.warms += 1
        self._evict_over_capacity()
        return store

    def warm_all(self, rep_ids: Iterable[str]) -> dict[str, float]:
        """Bulk pre-warm (node/shard startup). Returns per-rep warm latency (ms).

        A rep id the source of record does not know (a stale WARM_REPS entry) is SKIPPED and
        recorded in `skipped`. Startup must not crash on config drift — and must not quietly
        warm some other rep in its place, which is what the loaders used to do."""
        from callbot.interfaces import UnknownRepError
        out: dict[str, float] = {}
        for r in rep_ids:
            try:
                self.warm(r)
            except UnknownRepError:
                self.skipped.append(r)
                continue
            out[r] = self._hot[r].warm_ms
        return out

    def refresh(self, rep_id: str) -> None:
        """Scheduled refresh / CDC hook: re-warm a rep from the source of record."""
        self.warm(rep_id)

    def forget_all(self) -> list[str]:
        """Drop every warmed rep: the next `get` re-loads each one from the source of record, as after a restart.
        A call already open keeps the store it holds."""
        reps = list(self._hot)
        self._hot.clear()
        return reps

    # ---- serving -------------------------------------------------------------

    def get(self, rep_id: str) -> tuple[GraphStore, GraphRetriever, bool]:
        """Return (store, retriever, was_hot). Lazily warms on miss (the floor)."""
        e = self._hot.get(rep_id)
        if e is not None and self._fresh(e):
            e.last_access = self._clock()
            self._hot.move_to_end(rep_id)
            self.hits += 1
            return e.store, e.retriever, True
        # cold or stale -> lazy warm (resiliency floor)
        self.misses += 1
        self.warm(rep_id)
        e = self._hot[rep_id]
        return e.store, e.retriever, False

    def is_hot(self, rep_id: str) -> bool:
        e = self._hot.get(rep_id)
        return e is not None and self._fresh(e)

    @property
    def hot_count(self) -> int:
        return len(self._hot)

    def stats(self) -> dict:
        total = self.hits + self.misses
        return {
            "hot_count": self.hot_count,
            "max_hot_reps": self._max,
            "ttl_seconds": self._ttl,
            "hits": self.hits,
            "misses": self.misses,
            "evictions": self.evictions,
            "warms": self.warms,
            "hit_rate": (self.hits / total) if total else 0.0,
            "warm_ms": {r: round(e.warm_ms, 3) for r, e in self._hot.items()},
        }
