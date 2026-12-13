"""Demo packs: run the SAME engine on a fictional product, switched on by ONE .env line (`DEMO_PACK=virelyn`).

A pack is a folder `fixtures/demo/<name>/` with a `pack.json` and the product's data files. When a pack is active:

- Settings point at the pack's trees and its own barrier-state file (`settings`, applied in `config.Settings`).
- Every fixture path the code knows by its default name is read from the pack instead (`files`, via `resolve`).
- The fixed text inside the reading prompts (written for the real product) is swapped word for word before it is sent
  to a model (`glossary`, via `words` / `GlossaryLLM`). Only the SYSTEM prompt is swapped: the user part carries the rep's
  own words, and a reading's proof check compares its quote against them.
- The dataset gets the pack's brand, doctors, accounts and rep names (`brand`, `reps`, `callbot/data/jnj.py`).

Node ids never change, so the engine logic is untouched. With `DEMO_PACK` unset, nothing here does anything.
Build the pack's tree files from the real ones with `python -m callbot.demo.build <name>`.
"""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Optional

PACKS_DIR = Path("fixtures/demo")


def _norm(path) -> str:
    return str(path).replace("\\", "/").lstrip("./")


def name() -> str:
    """The active pack's name, '' when none. The OS environment wins over .env (tests pin it to '')."""
    if "DEMO_PACK" in os.environ:
        return os.environ["DEMO_PACK"].strip().lower()
    return _from_dotenv()


@lru_cache(maxsize=1)
def _from_dotenv() -> str:
    try:
        from callbot.config import Settings
        return (Settings().demo_pack or "").strip().lower()
    except Exception:
        return ""


@lru_cache(maxsize=8)
def load(pack: str) -> dict:
    p = PACKS_DIR / pack / "pack.json"
    if not p.exists():
        raise FileNotFoundError(f"DEMO_PACK={pack}: no {p}")
    raw = json.loads(p.read_text(encoding="utf-8"))
    raw["_dir"] = str(PACKS_DIR / pack)
    return raw


def active() -> Optional[dict]:
    """The active pack's definition, or None."""
    n = name()
    return load(n) if n else None


def reset() -> None:
    """Forget cached state (tests switch packs on and off)."""
    _from_dotenv.cache_clear()
    load.cache_clear()


def settings_for(pack: str) -> dict:
    """The Settings fields the pack sets (tree paths, its own barrier-state file, the debrief core)."""
    raw = load(pack)
    out = dict(raw.get("settings") or {})
    for key in ("debrief_tree_path", "precall_tree_path", "debrief_barrier_state"):
        if key in out and not str(out[key]).startswith(("fixtures/", ".")):
            out[key] = f"{raw['_dir']}/{out[key]}"
    return out


def resolve(path) -> str:
    """The pack's file for a fixture the code knows by its default path; the path itself when no pack is active."""
    pack = active()
    if not pack:
        return str(path)
    mapped = (pack.get("files") or {}).get(_norm(path))
    return f"{pack['_dir']}/{mapped}" if mapped else str(path)


def words(text: str) -> str:
    """Swap the real product's words for the pack's, in the order the glossary lists them (longest phrases first)."""
    pack = active()
    if not pack or not text:
        return text
    for old, new in pack.get("glossary") or []:
        text = text.replace(old, new)
    return text


def brand() -> dict:
    pack = active()
    return dict((pack or {}).get("brand") or {})


class GlossaryLLM:
    """Wraps a model client: the SYSTEM prompt is swapped through the glossary, everything else passes through."""

    def __init__(self, inner) -> None:
        self._inner = inner

    def complete(self, system: str, messages, response_model=None, **kw):
        return self._inner.complete(system=words(system), messages=messages, response_model=response_model, **kw)

    def stream(self, system: str, messages, **kw):
        return self._inner.stream(system=words(system), messages=messages, **kw)

    def __getattr__(self, item):
        return getattr(self._inner, item)


def wrap(llm):
    """The client as is when no pack is active; else a `GlossaryLLM` around it."""
    return GlossaryLLM(llm) if active() and llm is not None and not isinstance(llm, GlossaryLLM) else llm
