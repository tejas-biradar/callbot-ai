"""The VIRELYN demo pack (callbot/demo/, fixtures/demo/virelyn/): one .env line switches the product, nothing else moves.

Offline. Each test switches the pack on through the environment (conftest pins it off for every other test)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from callbot import demo
from callbot.demo.build import convert, leftovers

PACK = Path("fixtures/demo/virelyn")


@pytest.fixture
def pack_on(monkeypatch):
    monkeypatch.setenv("DEMO_PACK", "virelyn")
    demo.reset()
    yield
    monkeypatch.setenv("DEMO_PACK", "")
    demo.reset()


def _ids(tree: dict) -> set[str]:
    out = set()

    def walk(nodes):
        for n in nodes:
            out.add(n["id"])
            walk(n.get("children") or [])
    for b in tree["branches"]:
        walk(b["nodes"])
    out.update(f["id"] for f in tree["frame"])
    return out


def test_no_pack_changes_nothing():
    assert demo.name() == ""
    assert demo.resolve("fixtures/jnj/precall/visit_history.json") == "fixtures/jnj/precall/visit_history.json"
    assert demo.words("INLEXZO after BCG failure") == "INLEXZO after BCG failure"
    sentinel = object()
    assert demo.wrap(sentinel) is sentinel


def test_one_env_line_points_every_setting_at_the_pack(pack_on):
    from callbot.config import Settings
    s = Settings()
    assert s.dialogue_core == "debrief"
    assert s.debrief_tree_path.replace("\\", "/").endswith("fixtures/demo/virelyn/postcall_tree.json")
    assert s.precall_tree_path.replace("\\", "/").endswith("fixtures/demo/virelyn/precall_tree.json")
    assert "virelyn" in s.debrief_barrier_state                       # rehearsals never touch the real barrier state
    for name in ("visit_history.json", "team_context.json", "accounts.json", "flow_nbq.json"):
        assert Path(demo.resolve({"visit_history.json": "fixtures/jnj/precall/visit_history.json",
                                  "team_context.json": "fixtures/jnj/precall/team_context.json",
                                  "accounts.json": "fixtures/jnj/accounts/inlexzo_os_accounts.json",
                                  "flow_nbq.json": "fixtures/jnj/query_graphs/inlexzo_os.json"}[name])).name == name


def test_the_built_trees_keep_every_node_and_say_no_real_product_word():
    for src, dst in (("fixtures/jnj/postcall/inlexzo_os_tree.json", "postcall_tree.json"),
                     ("fixtures/jnj/precall/inlexzo_os_precall_tree.json", "precall_tree.json")):
        real, built = (json.loads(Path(p).read_text(encoding="utf-8")) for p in (src, PACK / dst))
        assert _ids(real) == _ids(built)                                  # the walk is the same walk
        assert built["product_id"] == "brand_virelyn"
        assert [p for p in leftovers(built) if not p.startswith("/_demo")] == []


def test_the_built_files_are_up_to_date_with_their_sources():
    """A tree edited after the pack was built would demo an old tree: rebuild with `python -m callbot.demo.build virelyn`."""
    raw = json.loads((PACK / "pack.json").read_text(encoding="utf-8"))
    for src, dst in raw["build"].items():
        fresh = convert(json.loads(Path(src).read_text(encoding="utf-8")), raw["glossary"], raw["tokens"])
        built = json.loads((PACK / dst).read_text(encoding="utf-8"))
        built.pop("_demo", None)
        if isinstance(fresh, dict) and isinstance(fresh.get("id"), str):
            fresh["id"] = fresh["id"].replace("inlexzo", "virelyn")
        assert built == fresh, f"{dst} is stale"


def test_the_dataset_carries_the_fictional_brand_doctors_and_rep(pack_on):
    from callbot.apps import review
    from callbot.data.jnj import build_jnj_dataset
    ds = build_jnj_dataset()
    names = {b.name for b in ds.brands}
    assert "VIRELYN" in names and "INLEXZO" not in names
    assert next(r for r in ds.reps if r.id == "os_001").name == "Priya Sharma"
    targets = review.targets(ds, "brand_virelyn", "VIRELYN", ["OS"])
    assert {t["hcp_name"] for t in targets} == {"Dr. Kavita Rao", "Dr. Arjun Menon", "Dr. Farah Siddiqui", "Dr. Vikram Iyer"}
    rao = next(h for h in ds.hcps if h.id == "hcp_dl_01")
    assert rao.specialty == "Retina specialist"


def test_history_context_and_barriers_come_from_the_pack(pack_on):
    from callbot.account_barriers import BarrierRepository
    from callbot.precall.context import TeamContext
    from callbot.precall.history import History
    rao = History().for_hcp("hcp_dl_01")
    assert (rao.identified, rao.started) == (4, 1)
    assert any("insurance pre-approval" in i.restated for i in rao.open_items)
    assert TeamContext().for_hcp("hcp_dl_03")["team_notes"]
    assert [b.id for b in BarrierRepository().for_account("acct_dl_01")] == ["bar_v01"]


def test_the_reading_prompts_speak_of_the_demo_product_but_the_reps_words_are_untouched(pack_on):
    seen = {}

    class Fake:
        model_id = "fake"

        def complete(self, system, messages, response_model=None):
            seen["system"], seen["user"] = system, messages[0]["content"]
            return "{}"

    llm = demo.wrap(Fake())
    llm.complete(system="a visit to a urologist about INLEXZO (a bladder-cancer therapy used after BCG failure)",
                 messages=[{"role": "user", "content": "he had an insertion"}])
    assert "VIRELYN" in seen["system"] and "BCG" not in seen["system"] and "urologist" not in seen["system"]
    assert seen["user"] == "he had an insertion"                         # proof checks compare quotes with these words
    assert llm.model_id == "fake"


def test_the_runtimes_load_the_pack_offline(pack_on):
    from callbot.config import Settings
    from callbot.postcall.service import DebriefRuntime
    from callbot.precall.service import PrepRuntime
    s = Settings(large_provider="mock", small_provider="mock", classifier_provider="mock", memory_provider="mock")
    rt = DebriefRuntime(s, tree_path=s.debrief_tree_path)
    assert rt.brand == "VIRELYN" and "VIRELYN" in " ".join(rt.flow_label.values())
    pre = PrepRuntime(s, tree_path=s.precall_tree_path)
    assert pre.product_id == "brand_virelyn"
