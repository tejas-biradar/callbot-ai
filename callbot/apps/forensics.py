"""Call forensics — a per-turn flight recorder + post-mortem for every call.

Complements the live `trace.py` (which streams individual LLM calls): this captures one
structured `TurnRecord` per turn (the chosen strategy + its modifiers, lanes that fired,
latencies, slot/graph effects, coverage), aggregates a **post-mortem** for the whole call,
captures optional **rep feedback** (a reward signal for future RL), and persists each call
to JSONL so calls can be mined offline for:

  * **coverage gaps** — turns handled by the generic fallback (signal that a new `kind`
    might genuinely be warranted, rather than us guessing);
  * **bottlenecks** — which stage/model dominates latency (speed) and where lanes disagree
    (accuracy);
  * **RL datasets** — (turn state → action → reward) tuples once feedback is attached.

In-process registry keyed by session id; everything is best-effort and never on the hot path.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field

# The closed vocabulary of response strategies. A turn whose kind is NOT here was handled by
# the phraser's default catch-all (a coverage gap worth mining). ACKNOWLEDGE is the neutral
# in-vocabulary fallback — tracked separately as "generic" handling.
KNOWN_KINDS = {"ASK", "ACKNOWLEDGE", "ACK_CONCERN", "AE_ACK", "SURFACE", "DECLINE",
               "WRAP_UP", "RECAP"}


class TurnRecord(BaseModel):
    turn_index: int
    ts: float
    rep: str
    bot: str
    kind: str
    # modifiers (nuance without new kinds)
    followup: bool = False
    category: str = ""
    recall: bool = False
    # lanes / effects
    via_4a: bool = False
    rolling_applied: bool = False
    ae_routed: bool = False
    enriched: Optional[str] = None       # text of a barrier captured this turn, if any
    slots_filled: list[str] = Field(default_factory=list)
    # latency (phrasing path; per-LLM-call timings live in trace.py)
    first_token_ms: float = 0.0
    full_ms: float = 0.0
    # coverage signals (mining "is a new kind needed?")
    covered: bool = True                 # kind in the closed vocabulary
    generic: bool = False                # neutral ACKNOWLEDGE handling
    # reward signal (optional rep feedback)
    feedback: Optional[int] = None       # +1 / -1 / score
    feedback_note: str = ""


class CallForensics(BaseModel):
    session_id: str
    rep_id: str = ""
    hcp_id: str = ""
    started_at: float = Field(default_factory=time.time)
    turns: list[TurnRecord] = Field(default_factory=list)
    call_feedback: Optional[int] = None
    call_feedback_note: str = ""


_CALLS: dict[str, CallForensics] = {}


def start(session_id: str, *, rep_id: str = "", hcp_id: str = "") -> CallForensics:
    cf = CallForensics(session_id=session_id, rep_id=rep_id, hcp_id=hcp_id)
    _CALLS[session_id] = cf
    return cf


def record_turn(session_id: str, **fields) -> None:
    cf = _CALLS.get(session_id)
    if cf is None:
        cf = start(session_id, rep_id=fields.get("rep_id", ""), hcp_id=fields.get("hcp_id", ""))
    kind = fields.get("kind", "")
    fields.setdefault("turn_index", len(cf.turns) + 1)
    fields.setdefault("ts", time.time())
    fields["covered"] = kind in KNOWN_KINDS
    fields["generic"] = (kind == "ACKNOWLEDGE")
    fields.pop("rep_id", None)
    fields.pop("hcp_id", None)
    try:
        cf.turns.append(TurnRecord(**fields))
    except Exception:
        pass


def set_feedback(session_id: str, rating: int, *, turn_index: Optional[int] = None,
                 note: str = "") -> bool:
    cf = _CALLS.get(session_id)
    if cf is None:
        return False
    if turn_index is None:
        cf.call_feedback = rating
        cf.call_feedback_note = note
    else:
        for t in cf.turns:
            if t.turn_index == turn_index:
                t.feedback = rating
                t.feedback_note = note
                return True
        return False
    return True


def _pct(xs: list[float], q: float) -> float:
    if not xs:
        return 0.0
    s = sorted(xs)
    return round(s[min(len(s) - 1, int(q * len(s)))], 1)


def _latency_breakdown(session_id: str) -> dict:
    """Per-role latency from the live trace (bottleneck analysis), best-effort."""
    try:
        from callbot.apps import trace
        events, _ = trace.recorder.since(0, session_id=session_id)
    except Exception:
        return {}
    by_role: dict[str, list[float]] = {}
    for e in events:
        if e.get("kind") == "llm" and e.get("dur_ms"):
            by_role.setdefault(e.get("role") or e.get("lane") or "?", []).append(e["dur_ms"])
    out = {r: {"calls": len(v), "total_ms": round(sum(v)), "avg_ms": round(sum(v) / len(v))}
           for r, v in by_role.items()}
    return dict(sorted(out.items(), key=lambda kv: -kv[1]["total_ms"]))


def postmortem(session_id: str) -> Optional[dict]:
    cf = _CALLS.get(session_id)
    if cf is None:
        return None
    turns = cf.turns
    nonfirst = [t for t in turns if t.turn_index > 1]
    ft = [t.first_token_ms for t in turns if t.first_token_ms]
    fl = [t.full_ms for t in turns if t.full_ms]
    kinds: dict[str, int] = {}
    for t in turns:
        kinds[t.kind] = kinds.get(t.kind, 0) + 1
    coverage_gaps = [
        {"turn": t.turn_index, "kind": t.kind, "rep": t.rep}
        for t in turns if (not t.covered) or t.generic
    ]
    by_role = _latency_breakdown(session_id)
    bottleneck = next(iter(by_role), None)
    fb = [t.feedback for t in turns if t.feedback is not None]
    return {
        "session_id": session_id, "rep_id": cf.rep_id, "hcp_id": cf.hcp_id,
        "turns": len(turns),
        "latency_ms": {
            "first_token": {"p50": _pct(ft, .5), "p95": _pct(ft, .95), "max": round(max(ft)) if ft else 0},
            "full": {"p50": _pct(fl, .5), "p95": _pct(fl, .95), "max": round(max(fl)) if fl else 0},
            "slow_nonfirst_turns": sum(1 for t in nonfirst if t.full_ms > 2000),
        },
        "kinds": kinds,
        "lanes": {
            "via_4a": sum(1 for t in turns if t.via_4a),
            "rolling_applied": sum(1 for t in turns if t.rolling_applied),
            "ae_routed": sum(1 for t in turns if t.ae_routed),
            "enriched": sum(1 for t in turns if t.enriched),
            "followups": sum(1 for t in turns if t.followup),
            "recalls": sum(1 for t in turns if t.recall),
        },
        # mining signal: is a new `kind` genuinely warranted? these are the generic /
        # uncovered turns to review.
        "coverage": {
            "covered_pct": round(100 * sum(1 for t in turns if t.covered and not t.generic)
                                 / len(turns)) if turns else 100,
            "gaps": coverage_gaps,
        },
        "bottleneck_role": bottleneck,
        "latency_by_role": by_role,
        "feedback": {
            "call": cf.call_feedback,
            "turn_feedback_count": len(fb),
            "avg_turn_feedback": round(sum(fb) / len(fb), 2) if fb else None,
        },
    }


def to_records(session_id: str) -> list[dict]:
    """Flat per-turn records for offline mining / RL (state → action → reward)."""
    cf = _CALLS.get(session_id)
    if cf is None:
        return []
    return [dict(session_id=session_id, rep_id=cf.rep_id, hcp_id=cf.hcp_id, **t.model_dump())
            for t in cf.turns]


def persist(session_id: str, dirpath: str = "forensics") -> Optional[str]:
    cf = _CALLS.get(session_id)
    if cf is None:
        return None
    try:
        d = Path(dirpath)
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{session_id}.jsonl"
        with path.open("w", encoding="utf-8") as fh:
            fh.write(json.dumps({"call": cf.model_dump(exclude={"turns"})}) + "\n")
            for rec in to_records(session_id):
                fh.write(json.dumps(rec, default=str) + "\n")
        return str(path)
    except Exception:
        return None


def drop(session_id: str) -> None:
    _CALLS.pop(session_id, None)
