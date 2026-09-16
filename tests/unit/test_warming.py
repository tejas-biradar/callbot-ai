"""Tests for proactive hot-load / warming (§19.8)."""

from __future__ import annotations

import pytest

from callbot.models import Rep, WorkingSet
from callbot.warming import AffinityRouter, GraphWarmer


class FakeStore:
    def __init__(self) -> None:
        self.hydrated_with: WorkingSet | None = None

    def hydrate(self, ws: WorkingSet) -> None:
        self.hydrated_with = ws


class FakeRetriever:
    def __init__(self, store: FakeStore) -> None:
        self.store = store


class CountingLoader:
    """WorkingSetLoader stub that counts loads per rep."""

    def __init__(self) -> None:
        self.calls: dict[str, int] = {}

    def load_working_set(self, rep_id: str) -> WorkingSet:
        self.calls[rep_id] = self.calls.get(rep_id, 0) + 1
        return WorkingSet(rep=Rep(id=rep_id, name=rep_id.upper()))


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


def _warmer(loader=None, **kw) -> GraphWarmer:
    return GraphWarmer(
        loader=loader or CountingLoader(),
        store_factory=FakeStore,
        retriever_factory=FakeRetriever,
        **kw,
    )


def test_eager_warm_then_get_is_hot():
    loader = CountingLoader()
    w = _warmer(loader)
    w.warm("rep1")
    assert w.is_hot("rep1")
    store, retr, was_hot = w.get("rep1")
    assert was_hot is True
    assert isinstance(store, FakeStore) and store.hydrated_with is not None
    assert isinstance(retr, FakeRetriever)
    assert w.hits == 1 and w.misses == 0
    assert loader.calls["rep1"] == 1  # warmed once, served from cache


def test_get_lazy_warms_on_miss_then_hot():
    loader = CountingLoader()
    w = _warmer(loader)
    store, retr, was_hot = w.get("repX")  # cold
    assert was_hot is False
    assert w.misses == 1
    assert w.is_hot("repX")
    # subsequent get is a hit, no extra load
    _, _, was_hot2 = w.get("repX")
    assert was_hot2 is True
    assert loader.calls["repX"] == 1


def test_warm_returns_stable_store_identity():
    w = _warmer()
    s1 = w.warm("rep1")
    s2, _, _ = w.get("rep1")
    assert s1 is s2  # same hot object served


def test_lru_eviction_over_capacity():
    w = _warmer(max_hot_reps=2)
    w.warm("a")
    w.warm("b")
    w.get("a")  # touch a -> b is now LRU
    w.warm("c")  # exceeds capacity -> evict LRU (b)
    assert w.hot_count == 2
    assert w.is_hot("a") and w.is_hot("c")
    assert not w.is_hot("b")
    assert w.evictions == 1


def test_ttl_expiry_and_rewarm():
    clock = Clock()
    loader = CountingLoader()
    w = _warmer(loader, ttl_seconds=10.0, clock=clock)
    w.warm("rep1")
    assert w.is_hot("rep1")
    clock.advance(11.0)
    assert not w.is_hot("rep1")  # stale
    _, _, was_hot = w.get("rep1")  # triggers re-warm
    assert was_hot is False
    assert loader.calls["rep1"] == 2


def test_evict_stale_sweep():
    clock = Clock()
    w = _warmer(ttl_seconds=5.0, clock=clock)
    w.warm("a")
    w.warm("b")
    clock.advance(6.0)
    w.warm("c")  # fresh
    removed = w.evict_stale()
    assert removed == 2
    assert w.is_hot("c") and not w.is_hot("a") and not w.is_hot("b")


def test_refresh_rewarms():
    loader = CountingLoader()
    w = _warmer(loader)
    w.warm("rep1")
    w.refresh("rep1")
    assert loader.calls["rep1"] == 2
    assert w.is_hot("rep1")


def test_stats_hit_rate():
    w = _warmer()
    w.warm("rep1")
    w.get("rep1")  # hit
    w.get("rep2")  # miss (lazy)
    st = w.stats()
    assert st["hits"] == 1 and st["misses"] == 1
    assert st["hit_rate"] == 0.5
    assert "rep1" in st["warm_ms"]


# ---- affinity routing --------------------------------------------------------


def test_affinity_stable_and_partitions_all_reps():
    reps = [f"rep{i}" for i in range(50)]
    router = AffinityRouter(num_nodes=4)
    # deterministic
    assert router.node_for("rep1") == router.node_for("rep1")
    # every rep is owned by exactly one node; union == all reps
    seen: set[str] = set()
    for node in range(4):
        owned = router.assigned_reps(reps, node)
        for r in owned:
            assert r not in seen  # no double ownership
            seen.add(r)
    assert seen == set(reps)


def test_affinity_single_node_owns_all():
    reps = [f"rep{i}" for i in range(10)]
    router = AffinityRouter(num_nodes=1)
    assert set(router.assigned_reps(reps, 0)) == set(reps)


# ---- unknown reps are an error, never a substitution -----------------------------------

class _StrictLoader:
    """Loader that knows only rep1 — like the real ones now."""

    def load_working_set(self, rep_id):
        from callbot.interfaces import UnknownRepError
        if rep_id != "rep1":
            raise UnknownRepError(rep_id)
        return CountingLoader().load_working_set(rep_id)


def test_warm_all_skips_an_unknown_rep_instead_of_crashing_startup():
    w = _warmer(_StrictLoader())
    out = w.warm_all(["rep1", "stale_id_from_config"])
    assert set(out) == {"rep1"}
    assert w.skipped == ["stale_id_from_config"]
    assert not w.is_hot("stale_id_from_config")


def test_get_on_an_unknown_rep_raises_rather_than_serving_someone_else():
    from callbot.interfaces import UnknownRepError
    w = _warmer(_StrictLoader())
    with pytest.raises(UnknownRepError):
        w.get("no_such_rep")
