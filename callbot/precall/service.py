"""The pre-call prep service behind the `/precalls` HTTP API. Each prep is one `PrepCall`.

It owns what the engine does not: the roster lookup against the rep's own HCPs, loading what is on file for the HCP
(the debrief's visit state, else the mock history, plus the account's speakable barriers), routing a suspected adverse
event to the safety queue, the per-turn review notes, and saving the plan."""

from __future__ import annotations

import time
import uuid
from datetime import date
from pathlib import Path
from typing import Optional

from callbot.core.comprehend import FAILURES, Comprehender
from callbot.core.record import Identity, OnFile
from callbot.core.tree import DebriefTree
from callbot.precall.engine import PrepEngine
from callbot.precall.history import History

TREE = "fixtures/jnj/precall/inlexzo_os_precall_tree.json"
CONTEXT = ("You read ONE reply from a pharmaceutical sales rep who is PREPARING for an upcoming visit to a urologist about "
           "INLEXZO (a bladder-cancer therapy used after BCG failure); an assistant is briefing them and asking about their plan. ")


class PrepRuntime:
    """Process-wide resources for the prep: the tree, the mock history, the barrier repository and the models."""

    def __init__(self, settings, tree_path: str = TREE, compliance=None, barriers=None) -> None:
        from callbot.llm.factory import build_llm_from_settings
        self.tree_path = tree_path
        self.tree = DebriefTree.load(tree_path)
        import json
        raw = json.loads(Path(tree_path).read_text(encoding="utf-8"))
        self.product_id = raw.get("product_id", "brand_inlexzo")
        self.roles = [str(r) for r in (raw.get("roles") or [])]
        self.tree_label = f"{Path(tree_path).name} (the pre-call prep tree)"
        self.budget = int((raw.get("budget") or {}).get("max_questions", 3))
        self.history = History()
        self.compliance = compliance
        self.file_days = int(getattr(settings, "debrief_file_days", 120) or 0)
        self.barrier_days = int(getattr(settings, "debrief_barrier_days", 180) or 0)
        self.min_confidence = float(getattr(settings, "debrief_detection_min_confidence", 0.8) or 0.8)
        self.barriers = barriers                     # the debrief's repository if given; else a read-only one
        if self.barriers is None:
            from callbot.account_barriers import BarrierRepository
            self.barriers = BarrierRepository(state_path=getattr(settings, "debrief_barrier_state", None))
        self.comprehender = Comprehender(build_llm_from_settings(settings, "classifier"), self.tree, cache_path=None,
                                         speaker=build_llm_from_settings(settings, "small"),
                                         guard=compliance.guard_output if compliance is not None else None,
                                         memory=build_llm_from_settings(settings, "memory"), context=CONTEXT)
        self.warmed: dict = {}

    def warm_up(self, timeout_s: float = 45.0) -> dict:
        from callbot.core.safety import warm_up
        self.warmed = warm_up(self.comprehender, timeout_s)
        return self.warmed


class PrepCall:
    """One pre-call prep session: wraps a `PrepEngine` with the store lookups, AE routing, notes and the plan write."""

    def __init__(self, rt: PrepRuntime, sid: str, rep_id: str, store, ae_sink=None, rep_name: str = "") -> None:
        self.rt, self.sid, self.rep_id, self.store, self.ae_sink = rt, sid, rep_id, store, ae_sink
        name = rep_name or (store.rep_name() if hasattr(store, "rep_name") else "")
        self.engine = PrepEngine(rt.tree, rt.comprehender, rep_name=name, rep_id=rep_id, budget=rt.budget,
                                 lookup=self._match, load=self._load, file_days=rt.file_days)
        self.transcript: list[tuple[str, str]] = []
        self.ae_flag = False
        self.source = ""                              # where the brief came from: visit file | mock history | none

    # ---- who, and what is on file ----
    def _account(self, hcp_id: str) -> tuple[str, str, str]:
        try:
            acct_id = self.store.account_for_hcp(hcp_id) or ""
            acct = getattr(self.store, "_accounts", {}).get(acct_id)
            if acct is not None:
                return acct_id, acct.name, ", ".join(x for x in (acct.city, acct.state) if x)
        except Exception:
            pass
        return "", "", ""

    def _match(self, identity: Identity) -> Optional[dict]:
        """Return the rep's own HCP that the name matches (fuzzy on name and aliases, score 80 or better), else None."""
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
        _acct, account, location = self._account(best.id)
        return {"hcp_id": best.id, "name": best.name, "account": account, "location": location}

    def _load(self, hcp_id: str) -> tuple[Optional[OnFile], list[dict]]:
        """Return the HCP's visit file (debrief state, else mock history) and the account's speakable barriers."""
        file = None
        try:
            doc = self.store.get_visit_state(hcp_id, self.rt.product_id) or {}
        except Exception:
            doc = {}
        if doc and (doc.get("visits") or doc.get("cases") or doc.get("open_items")):
            try:
                file, self.source = OnFile(**doc), "visit file"
            except Exception:
                file = None
        if file is None:
            file = self.rt.history.for_hcp(hcp_id)
            self.source = "mock history" if file is not None else "none"
        return file, self._barriers(hcp_id)

    def _barriers(self, hcp_id: str) -> list[dict]:
        from callbot.account_barriers import DETECTION, spoken_when
        from callbot.core.safety import _names_a_patient
        acct_id, _n, _l = self._account(hcp_id)
        if not acct_id or self.rt.barriers is None:
            return []
        # the brief says where things stand even if this rep answered on a barrier recently (no cooldown); the other
        # filters (open, speakable, fresh, reviewed) follow the debrief's rules
        found = self.rt.barriers.for_visit(acct_id, self.rt.product_id, hcp_id, self.rep_id,
                                           max_age_days=self.rt.barrier_days, cooldown_days=0,
                                           min_confidence=self.rt.min_confidence)
        return [{"id": b.id, "say": b.say, "detected": b.source == DETECTION, "when": spoken_when(b.as_of),
                 "mine": bool(b.logged_by) and b.logged_by == self.rep_id and b.source == "rep call note"}
                for b in found if not _names_a_patient(b.say)]

    # ---- the call ----
    def open(self) -> str:
        line = self.engine.open()
        self.transcript.append(("bot", line))
        return line

    def turn(self, text: str) -> dict:
        t0 = time.perf_counter()
        failed_before = FAILURES["n"]
        rec = self.engine.record
        asked = self.engine._last[0]
        plan_before, taken_before = len(rec.plan), list(rec.taken)
        self.transcript.append(("rep", text))
        line = self.engine.turn(text)
        r = self.engine.last_reading
        if line:
            self.transcript.append(("bot", line))
        ae_routed = self._route_ae(text, r, asked)
        node_id = self.engine._last[0] if line and not rec.closed else ""
        notes = self._notes(asked, r, plan_before, taken_before, node_id)
        failures = FAILURES["n"] - failed_before
        if failures:
            notes.insert(0, f"WARNING: {failures} model call(s) FAILED on this turn - the reply was not fully read")
        node = self.rt.tree.node(node_id) if node_id else None
        return {"reply": line or "", "core": "precall", "kind": "CLOSED" if rec.closed else ("WRAP_UP" if node_id == "close" else "ASK"),
                "closed": rec.closed, "ae_routed": ae_routed, "wall_ms": int((time.perf_counter() - t0) * 1000),
                "read_ms": r.ms if r is not None else 0, "read_failures": failures,
                # `debrief` is the key the review log and the CLI read (notes, node); same shape as the debrief's reply
                "debrief": {"node": node_id, "topic": node.topic if node is not None else "",
                            "move": r.move if r is not None else "", "events": list(r.events) if r is not None else [],
                            "notes": notes, "tree": self.rt.tree_label},
                "precall": self.state()}

    def _route_ae(self, text: str, r, asked: str) -> bool:
        heard = r is not None and "adverse_event" in r.events
        if not heard and self.rt.compliance is not None and asked != "ae_reported":
            try:
                heard = bool(self.rt.compliance.detect_adverse_event(text))     # fail-open backstop, as in the debrief
            except Exception:
                heard = False
        self.ae_flag = self.ae_flag or heard
        if heard and self.ae_sink is not None:
            from callbot.models import AEEvent
            self.ae_sink.route(AEEvent(id=str(uuid.uuid4()), hcp_id=self.engine.record.hcp.get("hcp_id") or "unmatched",
                                       rep_id=self.rep_id, session_id=self.sid, text=text, source="precall_reading"))
            return True
        return False

    def _notes(self, asked: str, r, plan_before: int, taken_before: list[str], node_id: str) -> list[str]:
        rec, tree = self.engine.record, self.rt.tree
        out = []
        if asked == "id_confirm_match" and rec.identity.confirmed:
            out.append(f"brief read from: {self.source}" + (f" ({len(rec.brief)} items on file)" if rec.brief else ""))
        if r is not None and r.move not in ("answers", ""):
            out.append(f"the rep's reply: {r.move}")
        for e in (r.events if r is not None else []):
            out.append(f"event: {e.replace('_', ' ')}")
        for q in rec.taken:
            if q not in taken_before:
                out.append(f"NOT ASKED - the rep had already answered \"{tree.node(q).topic}\"")
        for p in rec.plan[plan_before:]:
            out.append(f"on the plan ({p.kind}): {p.text}")
        if node_id:
            out.append(f"now asking: \"{tree.node(node_id).topic}\"" if tree.node(node_id) else f"now: {node_id}")
        return out

    def state(self) -> dict:
        rec = self.engine.record
        return {"hcp": rec.hcp, "identity": rec.identity.model_dump(), "unmatched": rec.unmatched,
                "brief_source": self.source, "brief": [i.model_dump() for i in rec.brief], "spoken": list(rec.spoken),
                "plan": [p.model_dump() for p in rec.plan], "asked": list(rec.asked), "taken": list(rec.taken),
                "covered": list(rec.covered),
                "closed": rec.closed}

    def end(self) -> dict:
        """End the prep and save the plan on the HCP's visit file (`OnFile.plan`).

        The plan is saved only for a confirmed, roster-matched HCP, and is merged onto the existing document."""
        rec = self.engine.record
        hcp_id = rec.hcp.get("hcp_id", "") if rec.identity.confirmed else ""
        written = False
        if hcp_id and rec.plan:
            plan = {"as_of": date.today().isoformat(), "rep_id": self.rep_id, "call": self.sid,
                    "items": [p.model_dump() for p in rec.plan]}
            try:
                doc = dict(self.store.get_visit_state(hcp_id, self.rt.product_id) or {})
                doc["plan"] = plan                        # merged: the debrief's file is never replaced
                self.store.set_visit_state(hcp_id, self.rt.product_id, doc)
                written = True
            except Exception:
                written = False
        return {"session_id": self.sid, "core": "precall", "hcp_id": hcp_id or None, "written": written,
                "interaction": {"key_points": "; ".join(p.text for p in rec.plan), "commitments": [p.text for p in rec.plan],
                                "products_discussed": [self.rt.product_id] if hcp_id else [], "objections": [],
                                "notes": [f"plan ({p.kind}): {p.text}" for p in rec.plan] + [f"brief read from: {self.source}"],
                                "adverse_event_flag": self.ae_flag},
                "plan": [p.model_dump() for p in rec.plan], "brief": [i.model_dump() for i in rec.brief]}
