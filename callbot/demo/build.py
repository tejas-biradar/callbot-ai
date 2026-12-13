"""Build a demo pack's tree files from the real ones: `python -m callbot.demo.build virelyn`.

Only PROSE is changed: a string (or a dict key) is swapped through the pack's glossary when it contains a space, so ids
('insertion_scheduled'), conditions ('outcome:decision_status=delaying') and node references never change and the engine
walks the copy exactly as it walks the original. Single-word strings are swapped only when listed in the pack's `tokens`
('INLEXZO', 'brand_inlexzo'). The files the pack keeps by hand (accounts, visit history, team context) are not touched.
Prints every leftover real-product word, so a wording the glossary missed is seen before it is said.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from callbot.demo import PACKS_DIR

LEFTOVER = re.compile(r"INLEXZO|Inlexzo|BCG|bladder|urolog|cystectomy|cystoscopy|TURBT|NMIBC|J&J|insertion", re.I)


def _swap(text: str, glossary: list, tokens: dict) -> str:
    if text in tokens:
        return tokens[text]
    if " " not in text:
        return text
    for old, new in glossary:
        text = text.replace(old, new)
    return text


def convert(obj, glossary: list, tokens: dict):
    if isinstance(obj, dict):
        return {_swap(k, glossary, tokens): convert(v, glossary, tokens) for k, v in obj.items()}
    if isinstance(obj, list):
        return [convert(v, glossary, tokens) for v in obj]
    if isinstance(obj, str):
        return _swap(obj, glossary, tokens)
    return obj


def leftovers(obj, path: str = "") -> list[str]:
    """Prose that still names the real product (ids are allowed to: they are never said)."""
    out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if " " in k and LEFTOVER.search(k):
                out.append(f"{path}/<key> {k[:90]}")
            out += leftovers(v, f"{path}/{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            out += leftovers(v, f"{path}[{i}]")
    elif isinstance(obj, str) and " " in obj and LEFTOVER.search(obj):
        out.append(f"{path}: {obj[:110]}")
    return out


def build(pack: str) -> list[str]:
    raw = json.loads((PACKS_DIR / pack / "pack.json").read_text(encoding="utf-8"))
    glossary, tokens = raw.get("glossary") or [], raw.get("tokens") or {}
    problems = []
    for src, dst in (raw.get("build") or {}).items():
        data = json.loads(Path(src).read_text(encoding="utf-8"))
        out = convert(data, glossary, tokens)
        if isinstance(out, dict):
            if isinstance(out.get("id"), str):
                out["id"] = out["id"].replace("inlexzo", pack)
            out["_demo"] = f"BUILT by `python -m callbot.demo.build {pack}` from {src} - FICTIONAL demo product; edit the source or the glossary, not this file"
        (PACKS_DIR / pack / dst).write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        problems += [f"{dst}{p}" for p in leftovers(out)]
    return problems


def main() -> None:
    pack = (sys.argv[1] if len(sys.argv) > 1 else "virelyn").lower()
    problems = build(pack)
    print(f"built demo pack '{pack}'; {len(problems)} leftover real-product words in prose")
    for p in problems:
        print("  ", p)


if __name__ == "__main__":
    main()
