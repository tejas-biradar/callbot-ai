"""Load the pre-call business and team context per HCP (fixtures/jnj/precall/team_context.json).

Two kinds of context sit beside the visit history:
  * `dep`: the HCP's DEP priority and monthly call goal. It is said before the history.
  * `hide_barriers`: account barrier ids left out of this HCP's pre-call brief (the debrief is unaffected).
  * `team_notes`: notes another rep logged about the HCP or the account. They are brief items (kind `team_note`), so
    they are said, offered for the visit plan and carried into the recap like any other item on file.

A note logged by the rep who is preparing is not a team note (that rep already knows it) and is dropped."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

CONTEXT = "fixtures/jnj/precall/team_context.json"


def _day(days_ago) -> str:
    try:
        return (date.today() - timedelta(days=int(days_ago))).isoformat()
    except (TypeError, ValueError):
        return ""


class TeamContext:
    """The mock DEP and team-note context, keyed by HCP id. A missing file means no context."""

    def __init__(self, path: str | Path = CONTEXT) -> None:
        from callbot.demo import resolve
        p = Path(resolve(path))
        self._raw = (json.loads(p.read_text(encoding="utf-8")).get("hcps") or {}) if p.exists() else {}

    def for_hcp(self, hcp_id: str, rep_id: str = "") -> dict:
        """Return {"dep": {...} | {}, "team_notes": [...]} for the HCP; notes by `rep_id` itself are left out."""
        raw = self._raw.get(hcp_id) or {}
        dep = raw.get("dep") or {}
        notes = [{**n, "as_of": _day(n.get("days_ago"))} for n in raw.get("team_notes") or []
                 if n.get("text") and n.get("rep_id") != rep_id]
        return {"dep": dict(dep), "team_notes": notes, "hide_barriers": list(raw.get("hide_barriers") or [])}