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
from callbot.core.flow_view import ANSWERED, LEFT_OUT, SKIPPED, FlowView, tree_labels, who_logged
from callbot.core.slm_guard import COMPLIANT, PRE_APPROVED
from callbot.core.record import Identity, OnFile
from callbot.core.tree import DebriefTree
from callbot.precall.brief import REMINDABLE, spoken_day
from callbot.precall.engine import QUESTIONS, PrepEngine, contact_to_ask, next_node, remindable, support_relevant
from callbot.precall.context import TeamContext
from callbot.precall.history import History

TREE = "fixtures/jnj/precall/inlexzo_os_precall_tree.json"
# never shown in the question flow: the ready check, pauses and repeats, the identifier refusal
_NOT_SHOWN = ("greet_ready", "pause", "presence_repeat", "no_identifiers")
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
        self.team_context = TeamContext()
        self.compliance = compliance
        self.file_days = int(getattr(settings, "debrief_file_days", 120) or 0)
        self.barrier_days = int(getattr(settings, "debrief_barrier_days", 180) or 0)
        self.min_confidence = float(getattr(settings, "debrief_detection_min_confidence", 0.8) or 0.8)
        self.barriers = barriers                     # the debrief's repository if given; else a read-only one
        if self.barriers is None:
            from callbot.account_barriers import BarrierRepository
            self.barriers = BarrierRepository(state_path=getattr(settings, "debrief_barrier_state", None))
        from callbot import demo           # a demo pack swaps the real product's words in the fixed reading prompts
        self.comprehender = Comprehender(demo.wrap(build_llm_from_settings(settings, "classifier")), self.tree, cache_path=None,
                                         speaker=demo.wrap(build_llm_from_settings(settings, "small")),
                                         guard=compliance.guard_output if compliance is not None else None,
                                         memory=demo.wrap(build_llm_from_settings(settings, "memory")), context=CONTEXT)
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
                                 lookup=self._match, load=self._load, file_days=rt.file_days,
                                 context=self._context)
        self.transcript: list[tuple[str, str]] = []
        self.ae_flag = False
        self.source = ""                              # where the brief came from: visit file | mock history | none
        self.flow = FlowView("precall")
        self.last_flow: dict = {}
        self.context_id = str(uuid.uuid4())             # same field the post-call flow reports, one per prep
        self._lines: dict[str, str] = {}
        self._plan_seen: set[str] = set()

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
        if file is not None and file.open_items:
            file.open_items = self._not_on_the_account(hcp_id, file)
        return file, self._barriers(hcp_id)

    def _not_on_the_account(self, hcp_id: str, file: OnFile) -> list:
        """The file's open barrier items, minus those whose words the SAME debrief already filed as an update on an account
        barrier: the rep's 'the OT nurses still need training' was briefed twice - once as the doctor's open item, once as
        the account's barrier - and both went on the plan (demo run, 2026-12-14). Compares the rep's own words, as filed."""
        acct_id, _n, _l = self._account(hcp_id)
        if not acct_id or self.rt.barriers is None or not file.from_call:
            return list(file.open_items)
        filed = [(h.get("words") or "").strip().lower()
                 for b in self.rt.barriers.for_account(acct_id, self.rt.product_id)
                 for h in b.history if h.get("call") == file.from_call and (h.get("words") or "").strip()]

        def already(item) -> bool:
            w = (item.words or "").strip().lower().rstrip(".")
            return bool(w) and any(w in f or f.rstrip(".") in w for f in filed)
        return [i for i in file.open_items if not (i.kind == "barrier" and already(i))]

    def _context(self, hcp_id: str) -> dict:
        """Return the HCP's DEP priority and the notes other reps logged about them (this rep's own are left out)."""
        try:
            return self.rt.team_context.for_hcp(hcp_id, self.rep_id)
        except Exception:
            return {"dep": {}, "team_notes": []}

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
                 "mine": bool(b.logged_by) and b.logged_by == self.rep_id and b.source == "rep call note",
                 "source": b.source, "as_of": b.as_of}
                for b in found if not _names_a_patient(b.say)]

    # ---- the call ----
    def open(self) -> str:
        line = self.engine.open()
        self.transcript.append(("bot", line))
        self.view(self.engine._last[0] if line else "", line)
        return line

    # ---- the question flow, for a UI ----
    def _upcoming(self, current: str) -> list[str]:
        """The prep's next questions, in order, if each were answered plainly - on a COPY of the record."""
        rec = self.engine.record
        if rec.closed:
            return []
        sim = rec.model_copy(deep=True)
        sim.waiting, sim.events_open = False, []
        if current and current not in sim.asked:
            sim.asked.append(current)
        out: list[str] = []
        for _ in range(30):
            nid = next_node(sim, self.rt.tree, self.rt.budget)
            if nid is None:
                break
            sim.asked.append(nid)
            if nid == "id_who" and not sim.hcp:
                sim.hcp = {"hcp_id": ""}                  # as if the roster found the doctor named
            elif nid in ("id_confirm_match", "id_not_found"):
                sim.identity.confirmed = True
            elif nid == "followup_items":
                sim.covered += [i.id for i in remindable(sim)]
            if nid in _NOT_SHOWN or nid == current or nid in out:
                continue
            out.append(nid)
            if nid == "close":
                break
        return out

    def _resolved(self, current: str, upcoming: list[str]) -> dict[str, tuple[str, str, str]]:
        rec = self.engine.record
        out: dict[str, tuple[str, str, str]] = {}
        goal = next((p.words or p.text for p in rec.plan if p.kind == "goal"), "")
        for nid in dict.fromkeys(rec.asked):
            if nid in _NOT_SHOWN or nid == current:
                continue
            out[nid] = (ANSWERED, "", (rec.said.get(nid) or [""])[-1])
        for nid in rec.taken:
            if nid not in rec.asked:
                out[nid] = (SKIPPED, "already_answered", (rec.said.get(nid) or [""])[-1] or goal)
        if "id_who" not in rec.asked and current != "id_who" and (rec.hcp or rec.identity.hcp_name):
            first = next((t for sp, t in self.transcript if sp == "rep"), "")     # named with the 'ready?' answer
            out["id_who"] = (SKIPPED, "already_answered", first)
        if not rec.settled() or "brief" not in rec.asked:
            return out
        # the budget counts what is asked, being asked, and what the walk will still ask
        spent = sum(1 for q in QUESTIONS if q in rec.asked or q == current or q in upcoming) >= self.rt.budget
        has_basis = {"followup_items": bool(remindable(rec)), "meeting_who": bool(contact_to_ask(rec)),
                     "support_needed": support_relevant(rec)}
        for q in QUESTIONS:
            if q in out or q == current or q in rec.asked or q in upcoming:
                continue
            if q == "followup_items" and not has_basis[q] and any(i.kind in REMINDABLE for i in rec.brief):
                out[q] = (SKIPPED, "already_answered", goal)          # every open item is on the plan already
            elif has_basis.get(q) and spent:
                out[q] = (LEFT_OUT, "budget", "")
        return out

    def _info(self, nid: str) -> tuple[str, str, str, str]:
        n = self.rt.tree.node(nid)
        section = ("identity" if nid.startswith("id_") else "brief" if nid == "brief" else "close" if nid == "close"
                   else "event" if any(e.node == nid for e in self.rt.tree.events.values()) else "prep")
        label, sentence = tree_labels(self.rt.tree, nid, {"contact": contact_to_ask(self.engine.record) or "the account contact"})
        return label, sentence, (n.topic if n else nid), section

    def _because(self, nid: str) -> str:
        rec = self.engine.record
        if nid == "followup_items":
            names = [i.text for i in remindable(rec)]
            return "open items on file: " + "; ".join(names) if names else "open items on file"
        if nid == "meeting_who":
            c = contact_to_ask(rec)
            return f"a plan item goes through {c}" if c else "a plan item goes through an account contact"
        if nid == "support_needed":
            return "something on file needs support (scheduling, an insertion, an AE follow-up)"
        if any(e.node == nid for e in self.rt.tree.events.values()):
            return "an event the rep just mentioned"
        said = next((t for s, t in reversed(self.transcript) if s == "rep"), "")
        return f"opened by what the rep said: \"{said[:140]}\"" if said else "opened by what the rep said"

    def _account_file(self) -> list[dict]:
        """The brief's items: the last visit's file and the account's barriers, with who logged them and whether they
        were said. The reimbursement team's records never reach the brief."""
        rec, out = self.engine.record, []
        f = rec.on_file
        bars = {f"barrier:{b.get('id')}": b for b in getattr(self.engine, "_barriers", [])}
        for it in rec.brief:
            b = bars.get(it.id)
            if b is not None:
                who, when, as_of, source = who_logged(b), b.get("when", ""), b.get("as_of", ""), b.get("source", "")
            elif it.kind == "team_note":
                who, when, as_of, source = (f"another rep ({it.who})" if it.who else "another rep"), spoken_day(it.as_of), it.as_of, "team note"
            else:
                mine = it.mine or (f is not None and it.kind == "patients" and bool(self.rep_id) and f.rep_id == self.rep_id)
                who, when = ("you" if mine else "another rep"), (f"last visit, {spoken_day(f.as_of)}" if f is not None else "")
                as_of, source = (f.as_of if f is not None else ""), self.source
            out.append({"id": it.id, "node": "brief", "kind": it.kind, "text": it.text, "label": "", "who": who,
                        "mine": who == "you", "when": when, "as_of": as_of, "source": source, "contact": it.contact,
                        "how": "in_brief", "outcome": "", "spoken": it.id in rec.spoken, "on_plan": it.id in rec.covered})
        return out

    def _plan_view(self) -> tuple[list[dict], list[dict]]:
        plan, added = [], []
        for p in self.engine.record.plan:
            key = p.item or ("goal" if p.kind == "goal" else f"{p.kind}:{p.text}")
            row = {**p.model_dump(), "new": key not in self._plan_seen}
            if row["new"]:
                self._plan_seen.add(key)
                added.append(row)
            plan.append(row)
        return plan, added

    def view(self, current: str, line: str) -> dict:
        """The `flow` block of a response (also kept for `GET /precalls/{id}`)."""
        rec = self.engine.record
        current = "" if current in _NOT_SHOWN else current
        if current and line:
            self._lines[current] = line
        asks = {n: rec.asked.count(n) for n in set(rec.asked)}
        if current:
            asks[current] = asks.get(current, 0) + 1          # the prep records a question as asked once it is answered
        upcoming = self._upcoming(current)
        flow = self.flow.update(
            resolved=self._resolved(current, upcoming), current=current, upcoming=upcoming, info=self._info,
            because=self._because, asks=asks, lines=self._lines,
            account_file=self._account_file())
        flow["plan"], flow["plan_added"] = self._plan_view()
        # Same `compliance` fields the post-call flow carries, so the UI shows the same badge on a pre-call question.
        # The pre-call prep has no SLM check wired (nothing is sent, nothing is gated): a question added during the
        # call shows `compliant`, the standard ones `pre_approved` - exactly what post-call shows with the check off.
        flow["questions"] = [dict(q, compliance=self._compliance(q)) for q in flow["questions"]]
        flow["compliance"] = {"enabled": False, "context_id": self.context_id}
        self.last_flow = flow
        return flow

    def _compliance(self, q: dict) -> dict:
        if not q.get("new"):
            return {"status": PRE_APPROVED, "reason": "standard question of the pre-call prep", "ms": 0, "question": ""}
        return {"status": COMPLIANT, "reason": "compliance check not enabled", "ms": 0, "question": ""}

    def turn(self, text: str) -> dict:
        t0 = time.perf_counter()
        rec = self.engine.record

        # POST-CLOSE guard: if the session was already closed BEFORE this turn, return a
        # graceful terminal reply. Never return reply:"" on a turn meant to produce speech.
        if rec.closed:
            self.transcript.append(("rep", text))
            reply = self.engine._bridge("post_close") or "The prep is closed."
            self.transcript.append(("bot", reply))
            return {"reply": reply, "core": "precall", "kind": "CLOSED", "terminal": True,
                    "closed": True, "ae_routed": False, "wall_ms": int((time.perf_counter() - t0) * 1000),
                    "read_ms": 0, "read_failures": 0,
                    "debrief": {"node": "", "topic": "", "move": "", "events": [], "notes": ["session was already closed"], "tree": self.rt.tree_label},
                    "precall": self.state(), "flow": self.view("", reply)}

        failed_before = FAILURES["n"]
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
                "precall": self.state(), "flow": self.view(node_id, line or "")}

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
                "brief_source": self.source, "dep": dict(getattr(self.engine, "_dep", {}) or {}), "brief": [i.model_dump() for i in rec.brief], "spoken": list(rec.spoken),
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