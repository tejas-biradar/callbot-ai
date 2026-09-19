"""The debrief core behind the HTTP API: one call = one `DebriefCall`.

Owns what the engine deliberately does not: the roster lookup against the rep's own HCPs, routing a
suspected adverse event to the safety queue, the explanation of each turn in the domain team's
words (for the nbq review tool), and the write-back - the visit record IS the call log, and the
Flow NBQ stage persisted for the next visit is derived from it.
"""

from __future__ import annotations

import json
import time
import uuid
from datetime import date
from pathlib import Path
from typing import Optional

from callbot.debrief.comprehend import FAILURES, Comprehender
from callbot.debrief.engine import DebriefEngine
from callbot.debrief.inventory import Inventory
from callbot.debrief.policy import RE_ASKS_PENDING, Env
from callbot.debrief.record import Identity
from callbot.debrief.tree import DEFAULT_PATH, DebriefTree

FLOW_NBQ = "fixtures/jnj/query_graphs/inlexzo_os.json"
_MOVES = {"more_info": "the rep said something the question did not ask for", "correction": "the rep corrected something said earlier",
          "question": "the rep asked the bot something", "off_topic": "not about the visit", "stop": "the rep wants to stop"}
_PHASE = {"U": "being evaluated", "B": "eligible, decision open", "C": "decided / in execution", "M": "on treatment", "D": "discontinued"}


class DebriefRuntime:
    """Loaded once per process: the tree, its wordings, the models."""

    def __init__(self, settings, tree_path: str = DEFAULT_PATH, cache: bool = False, compliance=None) -> None:
        from callbot.llm.factory import build_llm_from_settings
        self.compliance = compliance      # safety backstops only: the output guard + the fail-open AE detector
        self.tree = DebriefTree.load(tree_path)
        self.tree_label = f"{Path(tree_path).name} (the debrief tree - DIALOGUE_CORE=debrief)"
        self.inv = Inventory.load(tree_path)
        raw = json.loads(Path(tree_path).read_text(encoding="utf-8"))
        self.product_id = raw.get("product_id", "")
        flow = json.loads(Path(FLOW_NBQ).read_text(encoding="utf-8"))
        self.flow_label = {k: (v.get("source_text") or v.get("topic") or k) for k, v in flow["nodes"].items()}
        self.stage_label = {k: v.get("label", k) for k, v in flow["stages"].items()}
        # live calls read every reply fresh; the on-disk cache is for replaying the domain scripts
        self.comprehender = Comprehender(build_llm_from_settings(settings, "classifier"), self.tree,
                                         cache_path=".debrief_cache/readings.jsonl" if cache else None,
                                         speaker=build_llm_from_settings(settings, "small"),
                                         guard=compliance.guard_output if compliance is not None else None)


class DebriefCall:
    def __init__(self, runtime: DebriefRuntime, sid: str, rep_id: str, hcp_id: str, store, ae_sink=None,
                 richness: Optional[int] = None) -> None:
        self.rt, self.sid, self.rep_id, self.hcp_id, self.store, self.ae_sink = runtime, sid, rep_id, hcp_id, store, ae_sink
        rep_name = ""
        try:
            rep_name = store.rep_name() or ""
        except Exception:
            pass
        self.engine = DebriefEngine(runtime.tree, runtime.inv, runtime.comprehender, rep_name=rep_name,
                                    env=Env(lookup=self._lookup, lookup_name=self._lookup_name), richness=richness)
        self.transcript: list[tuple[str, str]] = []
        self.turn_ms: list[int] = []
        self.read_ms: list[int] = []
        self._cases_seen: list = []

    # ---- the roster: the rep's own HCPs ----
    def _account(self, hcp_id: str) -> tuple[str, str]:
        try:
            acct = getattr(self.store, "_accounts", {}).get(self.store.account_for_hcp(hcp_id))
            if acct is not None:
                return acct.name, ", ".join(x for x in (acct.city, acct.state) if x)
        except Exception:
            pass
        return "", ""

    def _lookup(self, identity: Identity) -> Optional[dict]:
        from rapidfuzz import fuzz
        said = identity.hcp_name.lower().replace("dr.", " ").replace("doctor", " ").strip()
        if not said:
            return None
        best, best_score = None, 0.0
        for hcp in self.store.hcps_for_rep(self.rep_id):
            names = [hcp.name] + list(getattr(hcp, "aliases", []) or [])
            score = max(fuzz.token_set_ratio(said, n.lower().replace("dr.", " ").strip()) for n in names)
            if score > best_score:
                best, best_score = hcp, score
        if best is None or best_score < 80:
            return None
        account, location = self._account(best.id)
        return {"hcp_id": best.id, "name": best.name, "account": account, "location": location}

    def _lookup_name(self, name: str) -> bool:
        """Is another physician the rep named among the rep's own HCPs?"""
        from callbot.debrief.record import Identity
        return self._lookup(Identity(hcp_name=name)) is not None

    # ---- the call ----
    def open(self) -> str:
        line = self.engine.open() or ""
        self.transcript.append(("bot", line))
        return line

    def turn(self, text: str) -> dict:
        t0 = time.perf_counter()
        failed_before = FAILURES["n"]
        rec = self.engine.record
        asked_node = self.engine._last[0]
        before_said = {k: len(v) for k, v in rec.said.items()}
        before_unscripted, before_reasked = len(rec.unscripted), list(rec.reasked)
        self.transcript.append(("rep", text))
        line = self.engine.turn(text)
        reading = getattr(self.engine, "last_reading", None)
        wall = int((time.perf_counter() - t0) * 1000)
        self.turn_ms.append(wall)
        self.read_ms.append(reading.ms if reading is not None else 0)
        if line:
            self.transcript.append(("bot", line))

        ae_routed = False
        heard_ae = reading is not None and "adverse_event" in reading.acted
        if not heard_ae and self.rt.compliance is not None and asked_node != self.rt.tree.events["adverse_event"].node:
            # FAIL-OPEN backstop, exactly as the legacy core: words that look like an adverse event go to the
            # safety queue for a human to triage even when the reading did not call it one. It never changes
            # the conversation. (The reply to "has it been reported?" repeats the event; it is not a second one.)
            try:
                heard_ae = bool(self.rt.compliance.detect_adverse_event(text))
            except Exception:
                heard_ae = False
        self.ae_flag = getattr(self, "ae_flag", False) or heard_ae
        if heard_ae and self.ae_sink is not None:
            from callbot.models import AEEvent
            self.ae_sink.route(AEEvent(id=str(uuid.uuid4()), hcp_id=self._hcp_id() or "unmatched", rep_id=self.rep_id,
                                       session_id=self.sid, text=text, source="debrief_reading"))
            ae_routed = True

        node_id = self.engine._last[0] if line else ""
        node = self.rt.tree.node(node_id) if node_id else None
        notes = self._notes(asked_node, reading, before_said, before_unscripted, before_reasked, node_id, line)
        read_failures = FAILURES["n"] - failed_before      # process-wide counter: an upper bound under concurrency
        if read_failures:
            notes.insert(0, f"WARNING: {read_failures} model call(s) FAILED on this turn - the reply was not fully read ({FAILURES['first'][:120]})")
        return {
            "reply": line if line is not None else self.engine.signoff(), "core": "debrief",
            "kind": "CLOSED" if line is None else ("WRAP_UP" if node_id == "close" else "ASK"),
            "closed": line is None, "ae_routed": ae_routed,
            "wall_ms": wall, "read_ms": reading.ms if reading is not None else 0,
            "read_wave1_ms": reading.ms_wave1 if reading is not None else 0,
            "read_failures": read_failures,
            "debrief": {
                "node": node_id, "topic": node.topic if node else "", "informs": list(node.informs) if node else [],
                "move": reading.move if reading is not None else "", "events": list(reading.acted) if reading is not None else [],
                "filed": [f.model_dump() for f in (reading.filed if reading is not None else [])],
                "asking_again": bool(node_id and rec.asked.count(node_id) > 0 and node_id == rec.reask),
                "cases": [c.model_dump() for c in rec.cases], "flags": list(rec.flags),
                "stage": rec.stage(self.rt.tree.persist), "notes": notes, "flow_nbq": self.flow_nbq(),
                "tree": self.rt.tree_label,
            },
        }

    def _hcp_id(self) -> str:
        """Whose record this visit belongs to - "" when the doctor is not one the roster has. It used to fall back to the
        call's default HCP: a visit with 'Dr. Shah' would have been written into Dr. Fulton's history and moved HIS stage."""
        hit, ident = self.engine.roster_hit, self.engine.record.identity
        if hit and not ident.doctor_changed:
            return hit.get("hcp_id") or ""
        return ""

    def _notes(self, asked, reading, before_said, before_unscripted, before_reasked, node_id, line) -> list[str]:
        """What happened on this turn, in the domain team's words (shown by the nbq tool)."""
        rec, tree, out = self.engine.record, self.rt.tree, []
        if reading is None:
            return out
        if reading.move in _MOVES:
            out.append(f"heard: {_MOVES[reading.move]}")
        for e in reading.acted:
            out.append(f"event: {e.replace('_', ' ')} -> {tree.node(tree.events[e].node).topic}")
        for nid, words in rec.said.items():
            if len(words) > before_said.get(nid, 0):
                n = tree.node(nid)
                flow = "; ".join(self.rt.flow_label.get(i, i) for i in (n.informs if n else []))
                how = ("corrected" if reading.move == "correction" else "filed unasked") if any(f.node == nid for f in reading.filed) else "recorded"
                out.append(f"{how} under \"{n.topic if n else nid}\"" + (f"   [Flow NBQ: {flow}]" if flow else ""))
        if len(rec.unscripted) > before_unscripted:
            out.append("kept word for word as UNSCRIPTED - the tree has no place for it")
        if reading.placement is not None and [c.model_dump() for c in rec.cases] != self._cases_seen:
            self._cases_seen = [c.model_dump() for c in rec.cases]
            placed = ", ".join(f"{c.who}" + (f" x{c.count}" if c.count else "") + f" = {_PHASE.get(c.phase, c.phase)}" for c in rec.cases)
            out.append(f"patients placed on the tree: {placed}" + (f"   (flags: {', '.join(rec.flags)})" if rec.flags else ""))
        if reading.changed_record and reading.move == "correction":
            out.append("the record was corrected")
        if line is None:
            out.append("the call is closed")
        elif node_id:
            n = tree.node(node_id)
            again = "asking AGAIN (it was not answered)" if node_id in RE_ASKS_PENDING or (asked == node_id or node_id in rec.reasked and node_id not in before_reasked) else "now asking"
            out.append(f"{again}: \"{n.topic if n else node_id}\"")
        stage = rec.stage(tree.persist)
        if stage:
            out.append(f"stage to persist: {self.rt.stage_label.get(stage, stage)}")
        return out

    def flow_nbq(self) -> dict[str, list[str]]:
        """The record projected onto the domain team's original tree: Flow NBQ node -> the rep's words."""
        rec, tree, out = self.engine.record, self.rt.tree, {}
        for nid, words in rec.said.items():
            n = tree.node(nid)
            for flow_id in (n.informs if n else []):
                label = self.rt.flow_label.get(flow_id, flow_id)
                out.setdefault(label, [])
                out[label] += [w for w in words if w not in out[label]]
        return out

    def state(self) -> dict:
        rec = self.engine.record
        return {"core": "debrief", "record": rec.model_dump(), "stage": rec.stage(self.rt.tree.persist),
                "flow_nbq": self.flow_nbq(), "transcript": [{"speaker": s, "text": t} for s, t in self.transcript]}

    def end(self) -> dict:
        """The visit record IS the call log; the persisted stage is derived from it."""
        from callbot.models import Interaction
        rec, tree = self.engine.record, self.rt.tree
        hcp_id, ident = self._hcp_id(), rec.identity
        identity_notes = []
        if not hcp_id:
            identity_notes.append(f"NOT IN THE ROSTER - captured as the rep gave it: {ident.who()} at {ident.where() or '?'}. "
                                  "Not attached to any HCP record and no stage was changed; needs review.")
        elif ident.match_rejected:
            identity_notes.append(f"ACCOUNT AS THE REP GAVE IT: {ident.where() or '?'} (the roster has {ident.roster}). "
                                  "The rep's word was kept; the roster may be out of date.")
        stated = [w for nid in ("access_blocker", "pipeline_barriers", "addl_patient_barrier", "future_barrier",
                                "no_candidate_barrier", "challenge_sweep") for w in rec.said.get(nid, [])]
        # after the call, with no latency budget: "No other challenges." answers a barrier question, it is not one
        check = getattr(self.rt.comprehender, "states_barrier", None)
        if callable(check) and stated:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=8) as pool:
                barriers = [w for w, keep in zip(stated, pool.map(check, stated)) if keep]
        else:
            barriers = stated
        notes = []
        for nid, ws in rec.said.items():
            if nid in tree.frame and nid != "opener_broad":
                continue
            topic = tree.node(nid).topic if tree.node(nid) else nid
            for i, w in enumerate(ws):
                fixed = nid in rec.corrected and i == len(ws) - 1 and len(ws) > 1
                notes.append(f"{topic}{' (CORRECTED to)' if fixed else ''}: {w}")
        notes = identity_notes + notes
        notes += [f"unscripted: {u}" for u in rec.unscripted] + [f"correction: {c}" for c in rec.corrections]
        notes += [f"not answered: {tree.node(n).topic}" for n in rec.unanswered if tree.node(n) is not None]
        notes += [f"NOT ASKED (no wording of it could be said): {tree.node(n).topic}" for n in rec.not_asked if tree.node(n) is not None]
        inter = Interaction(id=f"int_{self.sid}", hcp_id=hcp_id or f"unmatched:{ident.who()}", rep_id=self.rep_id, date=date.today().isoformat(),
                            products_discussed=[self.rt.product_id] if self.rt.product_id else [],
                            key_points=rec.recap(tree.recap, self.engine.summaries()), objections=barriers, notes=notes,
                            adverse_event_flag="adverse_event" in rec.events_seen or getattr(self, "ae_flag", False),
                            raw_transcript="\n".join(f"{s}: {t}" for s, t in self.transcript))
        stage = rec.stage(tree.persist)
        written = {"interaction": False, "stage": False, "unmatched": not hcp_id}
        if rec.identity.confirmed or self.engine.roster_hit:
            try:
                self.store.add_interaction(inter)
                written["interaction"] = True
                if stage and self.rt.product_id and hcp_id:      # a stage belongs to a doctor the roster knows
                    self.store.set_product_stage(hcp_id, self.rt.product_id, stage)
                    written["stage"] = True
            except Exception:
                pass
        p50 = lambda xs: sorted(xs)[len(xs) // 2] if xs else None        # noqa: E731
        return {"session_id": self.sid, "core": "debrief", "hcp_id": hcp_id, "written": written,
                "stage": stage, "stage_label": self.rt.stage_label.get(stage, stage),
                "interaction": {"products_discussed": inter.products_discussed, "key_points": inter.key_points,
                                "objections": inter.objections, "notes": inter.notes,
                                "adverse_event_flag": inter.adverse_event_flag},
                "record": rec.model_dump(), "flow_nbq": self.flow_nbq(),
                "latency_ms": {"turn_p50": p50(self.turn_ms), "turn_max": max(self.turn_ms) if self.turn_ms else None,
                               "reading_p50": p50(self.read_ms), "turns": len(self.turn_ms)}}
