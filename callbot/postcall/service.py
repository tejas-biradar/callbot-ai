"""The debrief core behind the HTTP API: one call = one `DebriefCall`.

Owns what the engine deliberately does not: the roster lookup against the rep's own HCPs, routing a
suspected adverse event to the safety queue, the explanation of each turn in the domain team's
words (for the nbq review tool), and the write-back - the visit record IS the call log, and the
Flow NBQ stage persisted for the next visit is derived from it.
"""

from __future__ import annotations

import re
import json
import time
import uuid
from datetime import date
from pathlib import Path
from typing import Optional

from callbot import demo
from callbot.core.comprehend import FAILURES, Comprehender
from callbot.core.flow_view import ANSWERED, LEFT_OUT, NO_ANSWER, QUEUED, SKIPPED, FlowView, tree_labels, who_logged
from callbot.core.slm_guard import COMPLIANT, OFF, PRE_APPROVED, WAIT_S, SlmGuard
from callbot.postcall.engine import DebriefEngine
from callbot.postcall.inventory import Inventory
from callbot.postcall.policy import RE_ASKS_PENDING, Env
from callbot.core.record import Identity
from callbot.core.safety import _names_a_patient, _warm  # noqa: F401
from callbot.core.tree import DEFAULT_PATH, DebriefTree

FLOW_NBQ = "fixtures/jnj/query_graphs/inlexzo_os.json"
_MOVES = {"more_info": "the rep said something the question did not ask for", "correction": "the rep corrected something said earlier",
          "question": "the rep asked the bot something", "off_topic": "not about the visit", "stop": "the rep wants to stop"}
# never shown in the question flow: the ready check, pauses and repeats, the roster lookup, the clarifications
# who a hand-off card names, by the barrier's category (the cards are display only)
_TEAM = {c: "FRM" for c in ("buy_and_bill", "coverage", "prior_auth", "formulary", "patient_cost", "contracting", "site_of_care")}
_TEAM["clinical_preference"] = "MSL"

def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]

_NOT_SHOWN = ("greet_ready", "pause", "presence_repeat", "truncated_clarify", "no_identifiers", "id_lookup")
_ID_SHOWN = ("id_who", "id_confirm_match")     # identity steps projected ahead; the others are shown once asked
_PHASE = {"U": "being evaluated", "B": "eligible, decision open", "C": "decided / in execution", "M": "on treatment", "D": "discontinued"}


class DebriefRuntime:
    """Loaded once per process: the tree, its wordings, the models."""

    def __init__(self, settings, tree_path: str = DEFAULT_PATH, cache: bool = False, compliance=None) -> None:
        from callbot.llm.factory import build_llm_from_settings
        self.compliance = compliance      # safety backstops only: the output guard + the fail-open AE detector
        self.hear_ahead = int(getattr(settings, "debrief_hear_ahead", 0) or 0)     # memory readings started while the reply is read
        self.file_days = int(getattr(settings, "debrief_file_days", 0) or 0)       # how old a fact may be and still be said
        # barriers DOCUMENTED at accounts: ONE repository per process (docs/ACCOUNT_BARRIERS.md), never per-rep copies
        self.barriers = None
        if bool(getattr(settings, "debrief_account_barriers", False)):
            from callbot.account_barriers import BarrierRepository
            self.barriers = BarrierRepository(state_path=getattr(settings, "debrief_barrier_state", "") or None)
        self.barrier_days = int(getattr(settings, "debrief_barrier_days", 180) or 0)
        self.barriers_per_call = max(0, min(2, int(getattr(settings, "debrief_barriers_per_call", 1) or 0)))
        self.barrier_cooldown = int(getattr(settings, "debrief_barrier_cooldown_days", 14) or 0)
        self.barrier_position = str(getattr(settings, "debrief_barrier_position", "start") or "start")
        self.detection_min_confidence = float(getattr(settings, "debrief_detection_min_confidence", 0.8) or 0.8)
        self.tree = DebriefTree.load(tree_path)
        # the follow-up budget: the tree's, unless DEBRIEF_MAX_FOLLOWUPS overrides it (0 = none)
        mf = getattr(settings, "debrief_max_followups", -1)
        self.max_followups = int((self.tree.budget or {}).get("max_followups", 0)) if mf is None or int(mf) < 0 else int(mf)
        self.tree_label = f"{Path(tree_path).name} (the debrief tree - DIALOGUE_CORE=debrief)"
        self.inv = Inventory.load(tree_path)
        raw = json.loads(Path(tree_path).read_text(encoding="utf-8"))
        self.product_id = raw.get("product_id", "")
        self.tree_path = str(tree_path)
        self.warmed: dict[str, str] = {}
        self.roles = [str(r) for r in (raw.get("roles") or [])]          # the reps this tree is for (e.g. OS)
        self.brand = str(raw.get("brand") or re.sub(r"^brand_", "", self.product_id or "")).upper()   # brand_inlexzo -> INLEXZO
        # the business's compliance classifier on questions added during a call (core/slm_guard.py); None = off
        url = str(getattr(settings, "slm_compliance_url", "") or "")
        self.guard = SlmGuard(url) if getattr(settings, "slm_compliance_enabled", False) and url else None
        # which question the domain's calls ask next, per question: the % next to a queued question (display only)
        odds = Path(tree_path).with_name("next_question_odds.json")
        self.next_odds = json.loads(odds.read_text(encoding="utf-8")).get("next", {}) if odds.exists() else {}
        flow = json.loads(Path(demo.resolve(FLOW_NBQ)).read_text(encoding="utf-8"))
        self.flow_label = {k: (v.get("source_text") or v.get("topic") or k) for k, v in flow["nodes"].items()}
        self.stage_label = {k: v.get("label", k) for k, v in flow["stages"].items()}
        # live calls read every reply fresh; the on-disk cache is for replaying the domain scripts
        # a demo pack (callbot/demo/) swaps the real product's words in the fixed reading prompts; no pack = the clients as built
        self.comprehender = Comprehender(demo.wrap(build_llm_from_settings(settings, "classifier")), self.tree,
                                         cache_path=(".debrief_cache/readings.jsonl" if not demo.name() else f".debrief_cache/{demo.name()}/readings.jsonl") if cache else None,
                                         speaker=demo.wrap(build_llm_from_settings(settings, "small")),
                                         guard=compliance.guard_output if compliance is not None else None,
                                         memory=demo.wrap(build_llm_from_settings(settings, "memory")))

    def warm_up(self, timeout_s: float = 45.0) -> dict[str, str]:
        """One tiny request through each model client a turn uses, in parallel, before the first call is taken. The first
        call of a process pays connection set-up - 9-15 s measured, once PER CLIENT - and a turn uses three (the reader,
        the speaker, the memory): the first turn after a start took 30 s. Nothing the bot says or decides changes."""
        from concurrent.futures import ThreadPoolExecutor, wait
        comp = self.comprehender
        clients: dict[str, object] = {}
        for role, llm in (("reader", comp._llm), ("speaker", comp._speaker), ("memory", comp._memory)):
            if not any(llm is c for c in clients.values()):
                clients[role] = llm
        pool = ThreadPoolExecutor(max_workers=len(clients))
        futures = {role: pool.submit(_warm, llm) for role, llm in clients.items()}
        wait(list(futures.values()), timeout=timeout_s)
        self.warmed = {role: (f.result() if f.done() else f"still warming after {timeout_s:.0f} s") for role, f in futures.items()}
        pool.shutdown(wait=False)
        return self.warmed


def _spoken(text: str) -> str:
    """The only form of an old fact the bot may SAY: one short clause, lower-case, no question mark. '' = stay silent
    rather than quote a whole previous answer back at the rep ('Last time you logged They asked for account support on
    procedure day, mainly around setup and workflow, and wanted a short workflow review.')."""
    out = (text or "").strip().strip('"').rstrip(".")
    if not out or "?" in out or len(out.split()) > 16:
        return ""
    first = out.split()[0]
    # a title or a name keeps its capital: 'Dr. Rao's team reported it' was said back as 'dr. Rao's team ...' (demo run)
    if first.rstrip(".,") in ("Dr", "Mr", "Mrs", "Ms", "Prof", "I") or (len(first) > 1 and first[:2].isupper()):
        return out
    return out[0].lower() + out[1:]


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
        self.engine.hear_ahead = runtime.hear_ahead
        self.engine.file_days = runtime.file_days
        self.engine.record.rep_id_key = rep_id
        self.transcript: list[tuple[str, str]] = []
        self.turn_ms: list[int] = []
        self.read_ms: list[int] = []
        self._cases_seen: list = []
        self.flow = FlowView("debrief")
        self.last_flow: dict = {}
        self._lines: dict[str, str] = {}
        self.context_id = str(uuid.uuid4())             # the compliance endpoint's context id: one per call
        self._checks: dict = {}                         # node id -> its compliance Check (questions added during the call)
        self._handoffs: dict[str, dict] = {}            # handoff id -> card, kept in the order they first appeared
        self.engine.gate = self._gate if runtime.guard is not None else None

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
        """The VISITED doctor's roster lookup: the match, and what is known about them from before this call."""
        hit = self._match(identity)
        if hit is not None:
            self._load_file(hit["hcp_id"])        # the doctor is known now: bring what the last call left
            self._bind_barriers(hit["hcp_id"])    # ... and what is documented at their account
        return hit

    def _bind_barriers(self, hcp_id: str) -> None:
        """Bind the documented barriers this visit may raise to the call's slots. Whether they are RAISED is decided later,
        by the walk, and only on an identity the rep confirmed (`policy._account_barrier`)."""
        from callbot.account_barriers import label_for, spoken_when
        from callbot.account_barriers import DETECTION
        repo, rec = self.rt.barriers, self.engine.record
        rec.account_barriers = []
        rec.barrier_position = self.rt.barrier_position
        if repo is None or not self.rt.barriers_per_call:
            return
        cands: list[dict] = []
        # 1. the DOCTOR'S OWN open barrier items from the last visit (the visit file): the domain's own example ("Last
        #    time you logged the Blue Cross prior authorization pending ...") is exactly one of these. 'Last time' has
        #    POSITIVE proof here: the item was logged by this rep in the file's latest call.
        f = rec.on_file
        if f is not None:
            for item in f.open_items:
                if item.kind != "barrier" or not item.restated or not item.fresh(self.rt.file_days) or _names_a_patient(item.restated):
                    continue
                mine = bool(item.rep_id) and item.rep_id == self.rep_id
                say = item.restated if item.restated.lower().startswith("that ") else f"that {item.restated}"
                cands.append({"id": f"visit:{item.node}:{item.call}", "account_id": "", "say": say, "mine": mine,
                              "last": mine and bool(item.call) and item.call == f.from_call, "about_doctor": True,
                              "detected": False, "when": spoken_when(item.as_of), "label": "", "documented": item.words,
                              "as_of": item.as_of, "source": "visit file", "file_node": item.node, "file_call": item.call})
        # 2. barriers documented at the ACCOUNT (any source). Never 'last time': the account's records do not say which
        #    call logged them; the rep's own note is dated, everything else is the account's file.
        try:
            account_id = self.store.account_for_hcp(hcp_id) or ""
        except Exception:
            account_id = ""
        if account_id:
            for b in repo.for_visit(account_id, self.rt.product_id, hcp_id, self.rep_id, max_age_days=self.rt.barrier_days,
                                    cooldown_days=self.rt.barrier_cooldown, min_confidence=self.rt.detection_min_confidence):
                if _names_a_patient(b.say):
                    continue                  # a machine- or person-written spoken form that names a patient is never said
                cands.append({"id": b.id, "account_id": account_id, "say": b.say,
                              "mine": bool(b.logged_by) and b.logged_by == self.rep_id and b.source == "rep call note",
                              "last": False, "about_doctor": b.hcp_id == hcp_id, "detected": b.source == DETECTION,
                              "when": spoken_when(b.as_of), "label": label_for(b.category), "documented": b.documented,
                              "category": b.category,
                              "as_of": b.as_of, "source": b.source})
        # Among the account's barriers, one logged by a COUNTERPART (an FRM, the account manager, another rep) comes before
        # the rep's own note: the rep already knows what they logged - what someone else at the account logged is the news
        # (client demo feedback, 2026-10-08). The doctor's own open items from the last visit keep their place first.
        cands.sort(key=lambda c: (c.get("source") != "visit file", bool(c.get("mine"))))
        rec.account_barriers = [{**c, "slot": i + 1} for i, c in enumerate(cands[: min(2, self.rt.barriers_per_call)])]
        rec.max_followups = self.rt.max_followups

    def _match(self, identity: Identity) -> Optional[dict]:
        """Who in the rep's roster this is. Pure: it loads nothing (another physician the rep names is looked up with it,
        and must never replace the visited doctor's file or barriers)."""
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

    def _load_file(self, hcp_id: str) -> None:
        """What the LAST call left for this HCP x product - expectations for this one (`record.on_file`)."""
        from callbot.core.record import OnFile
        try:
            doc = self.store.get_visit_state(hcp_id, self.rt.product_id)
        except Exception:
            doc = {}                              # a store without cross-visit state: first contact, every time
        if doc:
            try:
                self.engine.record.on_file = OnFile(**doc)
            except Exception:
                self.engine.record.on_file = None    # a document from another version is ignored, never guessed at

    def _lookup_name(self, name: str) -> bool:
        """Is another physician the rep named among the rep's own HCPs?"""
        from callbot.core.record import Identity
        return self._match(Identity(hcp_name=name)) is not None

    # ---- the call ----
    def open(self) -> str:
        line = self.engine.open() or ""
        self.transcript.append(("bot", line))
        self.view(self.engine._last[0] if line else "", line)
        return line

    # ---- the question flow, for a UI ----
    def _upcoming(self, current: str) -> list[str]:
        """The questions the walk would ask next, in order, if every one were answered plainly - on a COPY of the record.
        A projection, not a promise: what the rep says next changes it, and that change is what the UI shows."""
        from callbot.postcall.policy import next_node
        rec, tree = self.engine.record, self.rt.tree
        if rec.closed or getattr(self, "_closed", False):
            return []
        sim = rec.model_copy(deep=True)
        sim.reask, sim.events_open = "", []
        if current and current not in sim.asked:
            sim.asked.append(current)
        out: list[str] = []
        for _ in range(40):
            nid = next_node(sim, tree, self.engine.env, self.engine.richness)
            if nid is None:
                break
            sim.asked.append(nid)
            if nid in _NOT_SHOWN or (nid.startswith("id_") and nid not in _ID_SHOWN) or nid == current or nid in out:
                continue
            out.append(nid)
            if nid == "close":
                break
        return out

    def _resolved(self, current: str) -> dict[str, tuple[str, str, str]]:
        """Every question no longer open: answered, not answered, skipped (and why) or left out by the budget."""
        rec, out = self.engine.record, {}

        def last(nid: str) -> str:
            # every reply filed under it, oldest first (the opener collects the follow-up words too)
            return " / ".join(dict.fromkeys(w for w in rec.said.get(nid) or [] if w)) or (rec.heard.get(nid) or {}).get("words", "")
        for nid in rec.blocked:
            out[nid] = (SKIPPED, "blocked_by_compliance", "")
        for nid in dict.fromkeys(rec.asked):
            if nid in _NOT_SHOWN or nid == current or nid == rec.reask or nid in rec.blocked:
                continue
            out[nid] = (NO_ANSWER, "not_answered", "") if nid in rec.unanswered else (ANSWERED, "", last(nid))
        for nid in rec.taken:
            if nid not in rec.asked:
                out[nid] = (SKIPPED, "rep_raised_it" if nid in self.engine.barrier_matches else "already_answered", last(nid))
        for nid in rec.volunteered:
            if nid not in rec.asked and nid not in out:
                out[nid] = (SKIPPED, "already_answered", last(nid))
        for nid, why in rec.not_applicable.items():
            if nid not in rec.asked:
                out[nid] = (SKIPPED, "not_applicable", (why or {}).get("words", ""))
        for nid in rec.cut:
            if nid not in rec.asked and nid not in out:
                out[nid] = (LEFT_OUT, "budget", "")
        return {k: v for k, v in out.items() if self.rt.tree.node(k) is not None}

    def _info(self, nid: str) -> tuple[str, str, str, str]:
        tree = self.rt.tree
        n = tree.node(nid)
        topic = n.topic if n else nid
        b = self._bound(nid) if nid.startswith("account_barrier_") else {}
        label, sentence = tree_labels(tree, nid, {"barrier": b.get("label") or "the barrier on file"})
        if nid.startswith("account_barrier_"):
            section = "account_file"
        elif nid in tree.identity_nodes():
            section = "identity"
        elif nid == "close":
            section = "close"
        elif any(e.node == nid for e in tree.events.values()):
            section = "event"
        else:
            section = "debrief"
        return label, sentence, topic, section

    def _bound(self, nid: str) -> dict:
        return next((b for b in self.engine.record.account_barriers if f"account_barrier_{b.get('slot')}" == nid), {})

    def _because(self, nid: str) -> str:
        """Why a question joined the flow after the call began, in plain words."""
        rec, tree = self.engine.record, self.rt.tree
        if nid.startswith("account_barrier_"):
            b = self._bound(nid)
            return f"on the account's file, logged by {who_logged(b)}" + (f" {b['when']}" if b.get("when") else "")
        n = tree.node(nid)
        for b in rec.account_barriers:
            parent = tree.node(f"account_barrier_{b.get('slot')}")
            if parent is not None and n is not None and any(c.id == nid for c in parent.children):
                raised = f"account_barrier_{b.get('slot')}" in self.engine.barrier_matches
                what = b.get("label") or "the barrier on file"
                return f"the rep raised {what}, and it is still open" if raised else f"{what} is still open"
        if any(e.node == nid for e in tree.events.values()):
            return "an event the rep just mentioned"
        said = next((t for s, t in reversed(self.transcript) if s == "rep"), "")
        return f"opened by what the rep said: \"{said[:140]}\"" if said else "opened by what the rep said"

    def _account_file(self, current: str = "") -> list[dict]:
        """What came from earlier calls and the account's records: the barriers bound to this call and what of the last
        visit's file was said back. The reimbursement team's records are never bound, so never here."""
        rec, out = self.engine.record, []
        for b in rec.account_barriers:
            nid = f"account_barrier_{b.get('slot')}"
            matched = nid in self.engine.barrier_matches
            how = "matched" if matched else ("asked" if nid in rec.asked or nid == current else ("covered" if nid in rec.taken else "not_raised"))
            out.append({"id": b.get("id", nid), "node": nid, "kind": "barrier", "text": (b.get("say") or "").rstrip("."),
                        "label": b.get("label", ""), "who": who_logged(b), "mine": bool(b.get("mine")),
                        "when": b.get("when", ""), "as_of": b.get("as_of", ""), "source": b.get("source", ""),
                        "how": how, "outcome": rec.outcomes.get(nid, ""), "spoken": how in ("matched", "asked")})
        f = rec.on_file
        if f is not None:
            for key in rec.file_voiced:
                if key == "counts":
                    text, mine = f.counts(), f.mine(rec.rep_id_key, f.counts_rep or f.rep_id)
                else:
                    item = next((i for i in f.open_items if i.node == key and i.restated), None)
                    if item is None:
                        continue
                    text, mine = item.restated.rstrip("."), f.mine(rec.rep_id_key, item.rep_id or f.rep_id)
                if text:
                    out.append({"id": f"last_visit:{key}", "node": "" if key == "counts" else key, "kind": "last_visit",
                                "text": text, "label": "patient counts" if key == "counts" else "",
                                "who": "you" if mine else "another rep", "mine": mine, "when": "last visit",
                                "as_of": f.as_of, "source": "visit file", "how": "recalled", "outcome": "", "spoken": True})
        return out

    def view(self, current: str, line: str) -> dict:
        """The `flow` block of a response (also kept for `GET /calls/{id}`)."""
        rec = self.engine.record
        current = "" if current in _NOT_SHOWN else current
        if current and line:
            self._lines[current] = line
        asks = {n: rec.asked.count(n) for n in set(rec.asked)}
        if current:
            asks[current] = asks.get(current, 0) + 1          # a question is recorded as asked when its reply is folded
        self.last_flow = self.flow.update(
            resolved=self._resolved(current), current=current, upcoming=self._upcoming(current), info=self._info,
            because=self._because, asks=asks, lines=self._lines,
            account_file=self._account_file(current))
        if self.rt.guard is not None:                   # new questions queued this turn: their checks start now, in parallel
            for q in self.last_flow["questions"]:
                if q["status"] in (QUEUED, "current") and q["id"] not in self._checks and self._is_new(q["id"]):
                    self._start_check(q["id"])
        return self.flow_now()

    def flow_now(self) -> dict:
        """The last `flow` block with what changed SINCE it was built: compliance verdicts land between turns
        (`GET /calls/{id}/flow`), so they are read at the moment of asking, not frozen at the turn."""
        flow = dict(self.last_flow)
        if not flow:
            return flow
        flow["questions"] = [dict(q, compliance=self._compliance(q)) for q in flow["questions"]]
        self._odds(flow)
        flow["compliance"] = {"enabled": self.rt.guard is not None, "context_id": self.context_id}
        flow["handoffs"] = self._handoff_cards()
        # Sticky: an adverse event raised anywhere in the call (the reading's event, or the fail-open detector). The turn
        # response's top-level `ae_routed` is per turn and clients that keep only the flow (the voice UI) never saw it.
        rec = self.engine.record
        flow["ae_routed"] = bool(getattr(self, "ae_flag", False) or "adverse_event" in getattr(rec, "events_seen", ()))
        return flow

    # ---- the compliance check on questions ADDED during the call (core/slm_guard.py) ----
    def _is_new(self, nid: str) -> bool:
        """A question that joined the flow because of what the rep said: the opening flow's questions are pre-approved."""
        if nid in _NOT_SHOWN or nid.startswith("id_") or nid == "close":
            return False
        it = self.flow.items.get(nid)
        return bool(it["new"]) if it is not None else self.flow.turn > 0

    def _wording(self, nid: str) -> str:
        """The question as it would be said now: the first wording the record licenses, its slots filled."""
        rec, tree = self.engine.record, self.rt.tree
        slots = {k: v for k, v in self.engine._slots().items() if v}
        for w in tree.wordings(nid, rec.present(), rec):
            try:
                return w.format(**slots)
            except (KeyError, IndexError):
                continue
        return tree.canonical(nid)

    def _start_check(self, nid: str):
        role = self.rt.roles[0] if self.rt.roles else "OS"
        self._checks[nid] = self.rt.guard.start(self._wording(nid), list(self.transcript), role, self.rt.brand,
                                                 self.context_id, session_id=self.sid, user_id=self.rep_id)
        return self._checks[nid]

    def _gate(self, nid: str) -> bool:
        """May the walk ask this question? A new one only once the check cleared it - waiting a moment if it is still
        running (normally it finished while the question was queued); not cleared in time = passed over."""
        if not self._is_new(nid):
            return True
        check = self._checks.get(nid) or self._start_check(nid)
        return check.wait(WAIT_S) == COMPLIANT

    def _compliance(self, q: dict) -> dict:
        if q["id"] in self._checks:
            return self._checks[q["id"]].view()
        if not q.get("new"):
            return {"status": PRE_APPROVED, "reason": "standard question of the opening flow", "ms": 0, "question": ""}
        if self.rt.guard is None:
            # SLM compliance is off (SLM_COMPLIANCE_ENABLED=false). Until the compliance contract is settled with
            # that team, treat generated questions as cleared so the UI shows a Compliant badge (same shape the UI
            # already renders green); the walk is not gated either (engine.gate is None when the guard is off).
            return {"status": COMPLIANT, "reason": "compliance check not enabled", "ms": 0, "question": ""}
        return {"status": "not_needed", "reason": "settled before it was due to be asked", "ms": 0, "question": ""}

    # ---- the % next to each queued question (display only: the walk keeps the tree's order) ----
    def _odds(self, flow: dict) -> None:
        queued = [q for q in flow["questions"] if q["status"] == QUEUED]
        if not queued:
            return
        odds, rec = self.rt.next_odds, self.engine.record
        # the row of the question being asked; if the domain's calls never went from it to a queued one, the last asked
        anchors = [flow.get("current") or ""] + list(reversed(rec.asked))
        row = next((odds[a] for a in anchors if a in odds and any(odds[a].get(q["id"]) for q in queued)), None)
        if row is None:                                 # nothing to go on: how often each is asked at all
            row = {}
            for r in odds.values():
                for k, v in r.items():
                    row[k] = row.get(k, 0) + v
        # each question's share of the domain's next steps (0..1) on a base of 0.3, halved per place in the queue: the walk
        # keeps the tree's order, so the question it asks next normally shows the largest share, and the domain's calls
        # still move the numbers. A base, because several of the tree's questions are worded differently in the scripts
        # and have no count at all (the opener, the current patient): on counts alone the NEXT question showed 1%.
        seen = sum(row.values()) or 1
        weight = {q["id"]: (0.3 + row.get(q["id"], 0) / seen) * 0.5 ** i for i, q in enumerate(queued)}
        total = sum(weight.values())
        pct = {k: max(1, round(100 * v / total)) for k, v in weight.items()}
        top = max(pct, key=pct.get)
        pct[top] += 100 - sum(pct.values())             # rounded shares still add up to 100
        for q in flow["questions"]:
            if q["id"] in pct:
                q["next_pct"] = pct[q["id"]]

    # ---- hand-off cards (display only: nothing is sent anywhere) ----
    def _handoff_cards(self) -> list[dict]:
        rec, turn = self.engine.record, max(0, self.flow.turn - 1)

        def words(nid: str) -> str:
            return " / ".join(w for w in rec.said.get(nid) or [] if w)
        for b in rec.account_barriers:
            nid = f"account_barrier_{b.get('slot')}"
            raised = nid in self.engine.barrier_matches
            if rec.outcomes.get(nid) in ("still_open", "partly_resolved") or (raised and not rec.outcomes.get(nid)):
                team = _TEAM.get(b.get("category") or "", "Support team")
                self._handoffs.setdefault(f"handoff_{nid}", {
                    "id": f"handoff_{nid}", "to": team,
                    "label": f"Let the {team if team != 'Support team' else 'support team'} know about {b.get('label') or 'this item'}",
                    "need": _cap((b.get("say") or b.get("label") or "").rstrip(".")),
                    "quote": words(nid), "node": nid, "turn": turn, "display_only": True})
        for nid in ("insertion_support", "site_and_support"):
            if rec.outcomes.get(nid) == "support_wanted":
                self._handoffs.setdefault("handoff_support", {
                    "id": "handoff_support", "to": "Support team", "label": "Let the support team know about day-of support",
                    "need": demo.words("Support on the day of the insertion"),
                    "quote": words(nid), "node": nid, "turn": turn, "display_only": True})
        return list(self._handoffs.values())

    def turn(self, text: str) -> dict:
        t0 = time.perf_counter()
        rec = self.engine.record

        # POST-CLOSE guard (same as the pre-call): a turn after the call already closed is not read again - the sign-off
        # is said once more, with an explicit terminal signal for the voice client.
        if getattr(self, "_closed", False):
            self.transcript.append(("rep", text))
            reply = self.engine.signoff()
            self.transcript.append(("bot", reply))
            return {"reply": reply, "core": "debrief", "kind": "CLOSED", "terminal": True,
                    "closed": True, "ae_routed": False, "wall_ms": int((time.perf_counter() - t0) * 1000),
                    "read_ms": 0, "read_wave1_ms": 0, "read_failures": 0,
                    "debrief": {"node": "", "topic": "", "informs": [], "move": "", "events": [], "filed": [],
                                "asking_again": False, "cases": [c.model_dump() for c in rec.cases], "flags": list(rec.flags),
                                "stage": rec.stage(self.rt.tree.persist), "notes": ["session was already closed"],
                                "flow_nbq": self.flow_nbq(), "tree": self.rt.tree_label},
                    "flow": self.view("", reply)}

        failed_before = FAILURES["n"]
        asked_node = self.engine._last[0]
        before_said = {k: len(v) for k, v in rec.said.items()}
        before_unscripted, before_reasked = len(rec.unscripted), list(rec.reasked)
        self._memory_seen = (set(rec.taken), set(rec.not_applicable))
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
        self._closed = line is None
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
            "flow": self.view(node_id if line is not None else "", line or ""),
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
                if nid in rec.taken and nid not in getattr(self, "_memory_seen", (set(), set()))[0]:
                    continue                                   # said below, with the rep's words
                out.append(f"{how} under \"{n.topic if n else nid}\"" + (f"   [Flow NBQ: {flow}]" if flow else ""))
        seen_taken, seen_na = getattr(self, "_memory_seen", (set(), set()))
        for nid in rec.taken:
            if nid not in seen_taken and tree.node(nid) is not None:
                # the words it was taken with: what the memory heard, or (the open question taken on the barrier's answer
                # up front, never heard) the words filed under it
                words = (rec.heard.get(nid) or {}).get("words", "") or (rec.said.get(nid) or [""])[-1]
                out.append(f"NOT ASKED - the rep had already answered \"{tree.node(nid).topic}\": \"{words[:160]}\"")
        for nid, why in rec.not_applicable.items():
            if nid not in seen_na and tree.node(nid) is not None:
                out.append(f"NOT ASKED - \"{tree.node(nid).topic}\" does not apply, the rep said: \"{why.get('words', '')[:160]}\"")
        heard_now = rec.heard.get(node_id or "") or {}
        if node_id and heard_now.get("words") and heard_now.get("at") == len(rec.convo):
            out.append(f"the question builds on what the rep already said: \"{heard_now['words'][:160]}\"")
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
                "flow_nbq": self.flow_nbq(), "transcript": [{"speaker": s, "text": t} for s, t in self.transcript],
                "flow": self.flow_now()}

    def _save_file(self, hcp_id: str, stage: str, call_id: str) -> bool:
        """The state of play for the NEXT call. The Interaction stays as it is (prose, for the CRM); this is the structured
        state a later call reads back - counts, where each patient stands, what was answered, and what is still open.

        It merges onto the document AS IT STANDS NOW, not onto the one loaded when this call began: two calls on the same
        doctor must not silently drop each other's work. Every fact carries its call, its date and the rep who logged it."""
        from callbot.core.record import FileEntry, OnFile, OpenItem
        rec, tree = self.engine.record, self.rt.tree
        today = date.today().isoformat()
        try:
            current = OnFile(**(self.store.get_visit_state(hcp_id, self.rt.product_id) or {}))
        except Exception:
            current = OnFile()                       # unreadable or from a version we do not know: start it again, cleanly

        def entry(words: str, **kw):
            return dict(words=words, as_of=today, rep_id=self.rep_id, call=call_id, **kw)

        items: list[OpenItem] = []
        for nid, kind in (("access_blocker", "barrier"), ("pipeline_barriers", "barrier"), ("addl_patient_barrier", "barrier"),
                          ("future_barrier", "barrier"), ("no_candidate_barrier", "barrier"), ("challenge_sweep", "barrier"),
                          ("insertion_support", "support"), ("site_and_support", "support"), ("education_topics", "support")):
            for words in rec.said.get(nid, [])[-1:]:
                if words.strip():
                    items.append(OpenItem(**entry(words, kind=kind, node=nid)))
        if "adverse_event" in rec.events_seen:
            items.append(OpenItem(**entry((rec.said.get("ae_reported") or [""])[-1], kind="ae_followup", node="ae_reported")))
        # Only what STATES something still open is kept, and each keeps the short form a later call may SAY. Both run after
        # the call, off every latency path; the restatement is the recap's, faithfulness-checked.
        keep = getattr(self.rt.comprehender, "states_barrier", None)
        say = getattr(self.rt.comprehender, "summarise", None)
        if items and callable(keep) and callable(say):
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=8) as pool:
                still = list(pool.map(lambda i: True if i.kind != "barrier" else keep(i.words), items))
                items = [i for i, open_now in zip(items, still) if open_now]
                shorts = list(pool.map(lambda i: say(tree.node(i.node).topic if tree.node(i.node) else "", i.words), items))
            for item, short in zip(items, shorts):
                item.restated = _spoken(short)
        items = [i for i in items if not _names_a_patient(i.words)]
        # an open item from the LAST visit that this call raised and that is still open (no update, still open, partly,
        # no status) stays on the doctor's file for the next visit; resolved or disputed ones are dropped
        for b in rec.account_barriers:
            if not b.get("file_node"):
                continue
            outcome = rec.outcomes.get(f"account_barrier_{b.get('slot')}", "")
            if outcome in ("resolved", "disputed"):
                continue
            old = next((i for i in current.open_items if i.node == b["file_node"] and i.call == b.get("file_call")), None)
            if old is not None and not any(i.node == old.node and i.words == old.words for i in items):
                items.append(old)
        said = dict(current.said)
        for nid in [n for n in rec.said if not n.startswith("account_barrier_")]:   # the account keeps those (_write_barriers)
            words = rec.recap_words(nid)
            if tree.asks_for(nid) and words.strip() and not _names_a_patient(words):
                said[nid] = FileEntry(**entry(words))
        said = {k: v for k, v in said.items() if not _names_a_patient(getattr(v, "words", "") or "")}
        counts_now = rec.identified is not None or rec.started is not None
        doc = OnFile(
            schema_version=1, version=current.version + 1, as_of=today, from_call=call_id, rep_id=self.rep_id,
            visits=current.visits + 1, stage=stage or current.stage,
            identified=rec.identified if rec.identified is not None else current.identified,
            started=rec.started if rec.started is not None else current.started,
            counts_as_of=today if counts_now else current.counts_as_of,
            counts_rep=self.rep_id if counts_now else current.counts_rep,
            cases=(list(rec.cases) or list(current.cases))[:12],
            outcomes={**current.outcomes, **rec.outcomes},
            said={k: said[k] for k in list(said)[-40:]},           # bounded: one entry per question the tree can ask
            open_items=items[-12:],
            others=(list(rec.others) or list(current.others))[:10])
        try:
            self.store.set_visit_state(hcp_id, self.rt.product_id, doc.model_dump())
            return True
        except Exception:
            return False                              # a store without cross-visit state: the call is unaffected

    def _barrier_updates(self, hcp_id: str) -> list[dict]:
        """What this call learned about each documented barrier it RAISED (asked, or taken from what the rep had already
        said). Nothing for a visit not attached to a roster doctor, or a barrier the call never reached."""
        rec, out = self.engine.record, []
        if not hcp_id or self.rt.barriers is None:
            return out
        for b in rec.account_barriers:
            nid = f"account_barrier_{b.get('slot')}"
            if nid not in rec.asked and nid not in rec.taken:
                continue
            outcome = rec.outcomes.get(nid, "") or ("unread" if rec.said.get(nid) else "not_answered")
            stated = nid not in rec.defaulted                   # False: no status was stated; the tree's default applied
            words = rec.recap_words(nid)
            if _names_a_patient(words):
                words = ""                        # a patient identifier never reaches the account's history
            doc = b.get("documented") or b.get("say")
            note = (f"Account barrier on file ({doc}; {b.get('as_of', '')}, {b.get('source', '')}): {outcome.replace('_', ' ')}"
                    + ("" if stated else " (no status stated)"))
            out.append({"id": b["id"], "account_id": b.get("account_id", ""), "say": b.get("say", ""), "outcome": outcome,
                        "words": words, "taken": nid in rec.taken, "stated": stated,
                        "note": note + (f" - the rep said: {words}" if words else "")})
        return out

    def _write_barriers(self, updates: list[dict], call_id: str) -> bool:
        """One history entry per raised barrier; the repository applies the status rules and persists."""
        if not updates or self.rt.barriers is None:
            return False
        today = date.today().isoformat()
        for u in updates:
            self.rt.barriers.record(u["id"], {"date": today, "rep_id": self.rep_id, "call": call_id, "outcome": u["outcome"],
                                              "words": u["words"], "next_visit": u["outcome"] == "no_update",
                                              "stated": u.get("stated", True)})
        return True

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
        notes += [f"NOT ASKED - question limit ({rec.max_followups} follow-ups): {tree.node(n).topic}"
                  for n in rec.cut if tree.node(n) is not None and n not in rec.asked and n not in rec.taken]
        notes += [f"NOT ASKED - taken from what the rep had already said: {tree.node(n).topic}" for n in rec.taken if tree.node(n) is not None]
        notes += [f"NOT ASKED - does not apply ({tree.node(n).topic}); the rep said: {why.get('words', '')}"
                  for n, why in rec.not_applicable.items() if tree.node(n) is not None and not n.startswith("account_barrier_")]
        barrier_updates = self._barrier_updates(hcp_id)
        notes += [u["note"] for u in barrier_updates]
        commitments = [f"Next visit: follow up on {u['say']}" for u in barrier_updates if u["outcome"] == "no_update"]
        inter = Interaction(id=f"int_{self.sid}", hcp_id=hcp_id or f"unmatched:{ident.who()}", rep_id=self.rep_id, date=date.today().isoformat(),
                            products_discussed=[self.rt.product_id] if self.rt.product_id else [],
                            key_points=rec.recap(tree.recap, self.engine.summaries()), objections=barriers, notes=notes,
                            commitments=commitments,
                            adverse_event_flag="adverse_event" in rec.events_seen or getattr(self, "ae_flag", False),
                            raw_transcript="\n".join(f"{s}: {t}" for s, t in self.transcript))
        stage = rec.stage(tree.persist)
        written = {"interaction": False, "stage": False, "unmatched": not hcp_id, "state": False, "barriers": False}
        if rec.identity.confirmed or self.engine.roster_hit:
            try:
                self.store.add_interaction(inter)
                written["interaction"] = True
                if stage and self.rt.product_id and hcp_id:      # a stage belongs to a doctor the roster knows
                    self.store.set_product_stage(hcp_id, self.rt.product_id, stage)
                    written["stage"] = True
                if hcp_id and self.rt.product_id:
                    written["state"] = self._save_file(hcp_id, stage, inter.id)     # what the NEXT call reads back
                written["barriers"] = self._write_barriers(barrier_updates, inter.id)
            except Exception:
                pass
        p50 = lambda xs: sorted(xs)[len(xs) // 2] if xs else None        # noqa: E731
        return {"session_id": self.sid, "core": "debrief", "hcp_id": hcp_id, "written": written,
                "stage": stage, "stage_label": self.rt.stage_label.get(stage, stage),
                "barriers": [{k: v for k, v in u.items() if k != "note"} for u in barrier_updates],
                "interaction": {"products_discussed": inter.products_discussed, "key_points": inter.key_points,
                                "commitments": inter.commitments,
                                "objections": inter.objections, "notes": inter.notes,
                                "adverse_event_flag": inter.adverse_event_flag},
                "record": rec.model_dump(), "flow_nbq": self.flow_nbq(),
                "latency_ms": {"turn_p50": p50(self.turn_ms), "turn_max": max(self.turn_ms) if self.turn_ms else None,
                               "reading_p50": p50(self.read_ms), "turns": len(self.turn_ms)}}