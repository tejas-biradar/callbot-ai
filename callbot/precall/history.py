"""Load the mock last-visit history per HCP (fixtures/jnj/precall/visit_history.json) as the debrief's `OnFile`.

The history is a fallback only. A visit state written by a debrief (`store.get_visit_state`) always takes precedence."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Optional

from callbot.core.record import Case, FileEntry, OnFile, OpenItem

HISTORY = "fixtures/jnj/precall/visit_history.json"


def _day(days_ago) -> str:
    try:
        return (date.today() - timedelta(days=int(days_ago))).isoformat()
    except (TypeError, ValueError):
        return ""


def to_onfile(raw: dict, hcp_id: str) -> OnFile:
    """Convert one HCP's raw history entry into an `OnFile`, with dates computed from `days_ago`."""
    as_of = _day(raw.get("days_ago"))
    rep = raw.get("rep_id", "")
    call = f"seed:{hcp_id}"
    said = {}
    if raw.get("patients"):
        said["patients"] = FileEntry(words=raw["patients"], restated=raw["patients"], as_of=as_of, rep_id=rep, call=call)
    items = [OpenItem(kind=i.get("kind", ""), restated=i.get("restated", ""), words=i.get("words", ""),
                      contact=i.get("contact", ""), as_of=_day(i.get("days_ago", raw.get("days_ago"))) or as_of,
                      rep_id=i.get("rep_id", rep), call=call, node=i.get("node", ""))
             for i in raw.get("open_items") or []]
    items += [OpenItem(kind="question", restated=q, words=q, as_of=as_of, rep_id=rep, call=call)
              for q in raw.get("questions") or []]
    return OnFile(as_of=as_of, from_call=call, rep_id=rep, visits=int(raw.get("visits") or 1), stage=raw.get("stage", ""),
                  identified=raw.get("identified"), started=raw.get("started"), counts_as_of=as_of, counts_rep=rep,
                  cases=[Case(**c) for c in raw.get("cases") or []], said=said, open_items=items)


class History:
    """The mock visit history, keyed by HCP id. A missing file means an empty history."""

    def __init__(self, path: str | Path = HISTORY) -> None:
        from callbot.demo import resolve
        p = Path(resolve(path))
        self._raw = (json.loads(p.read_text(encoding="utf-8")).get("hcps") or {}) if p.exists() else {}

    def for_hcp(self, hcp_id: str) -> Optional[OnFile]:
        raw = self._raw.get(hcp_id)
        return to_onfile(raw, hcp_id) if raw else None

    def hcp_ids(self) -> list[str]:
        return list(self._raw)
