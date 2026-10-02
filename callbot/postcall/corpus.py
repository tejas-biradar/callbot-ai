"""The domain team's scripted calls - the ground truth the debrief core is measured against.

Reads the workbook they provided (one transcript per row, "AI:/User:" turns) with the standard
library only: an .xlsx is zipped XML, and the project should not need a spreadsheet package to
run its own gate.
"""

from __future__ import annotations

import re
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PATH = "../feedbacks/generated_os_training_transcripts_14k.xlsx"

_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
       "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
       "pr": "http://schemas.openxmlformats.org/package/2006/relationships"}


@dataclass
class Turn:
    ai: str
    user: str


@dataclass
class Script:
    id: str
    brand: str
    role: str
    rep: str
    turns: list[Turn]

    @property
    def split(self) -> str:
        """dev (1 in 5) is what the policy may be built on; held-out is what gets reported."""
        return "dev" if int(self.id) % 5 == 0 else "heldout"


def _col(ref: str) -> int:
    n = 0
    for ch in re.match(r"[A-Z]+", ref).group():
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def read_xlsx(path: str | Path) -> dict[str, list[list]]:
    """{sheet name: rows}; each row a list of cell strings (None for an empty cell)."""
    z = zipfile.ZipFile(path)
    shared: list[str] = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", _NS):
            shared.append("".join(t.text or "" for t in si.iter("{%s}t" % _NS["m"])))
    wb = ET.fromstring(z.read("xl/workbook.xml"))
    rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
    target = {r.get("Id"): r.get("Target") for r in rels.findall("pr:Relationship", _NS)}
    out: dict[str, list[list]] = {}
    for s in wb.find("m:sheets", _NS).findall("m:sheet", _NS):
        p = target[s.get("{%s}id" % _NS["r"])]
        p = p.lstrip("/") if p.startswith("/") else "xl/" + p
        rows: list[list] = []
        for row in ET.fromstring(z.read(p)).iter("{%s}row" % _NS["m"]):
            cells: dict[int, object] = {}
            for c in row.findall("m:c", _NS):
                t, v = c.get("t"), c.find("m:v", _NS)
                if t == "s" and v is not None:
                    val = shared[int(v.text)]
                elif t == "inlineStr":
                    val = "".join(x.text or "" for x in c.iter("{%s}t" % _NS["m"]))
                else:
                    val = v.text if v is not None else None
                cells[_col(c.get("r"))] = val
            if cells:
                rows.append([cells.get(i) for i in range(max(cells) + 1)])
        out[s.get("name")] = rows
    return out


def parse_turns(transcript: str) -> list[Turn]:
    turns: list[Turn] = []
    for block in re.split(r"\n\s*\n", (transcript or "").strip()):
        m = re.match(r"AI:\s*(.*?)\nUser:\s*(.*)", block.strip(), re.S)
        if m:
            turns.append(Turn(m.group(1).strip(), m.group(2).strip()))
        elif block.strip().startswith("AI:"):
            turns.append(Turn(block.strip()[3:].strip(), ""))
    return turns


def load_corpus(path: str | Path = DEFAULT_PATH) -> list[Script]:
    sheets = read_xlsx(path)
    rows = next(iter(sheets.values()))
    head = [str(c or "").strip().lower() for c in rows[0]]
    col = {name: head.index(name) for name in ("s.no", "brand", "persona role", "persona name", "transcript")}
    out: list[Script] = []
    for r in rows[1:]:
        r = r + [None] * (len(head) - len(r))
        out.append(Script(id=str(r[col["s.no"]]), brand=str(r[col["brand"]] or ""),
                          role=str(r[col["persona role"]] or ""), rep=str(r[col["persona name"]] or ""),
                          turns=parse_turns(r[col["transcript"]] or "")))
    return out
