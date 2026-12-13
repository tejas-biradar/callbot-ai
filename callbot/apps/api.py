"""FastAPI service — end-to-end call-logging API for testing & validation.

Exposes the REAL pipeline over HTTP, identical to the graded QA path:
graph-grounded agenda, comprehension classifier, entity surfacing, natural SLM phrasing,
§4a in-call reasoning + rolling extraction in the background, fail-open AE routing, and
end-of-call structured extraction (write-back).

Run:
    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.api          # serves on :8000
    # or: ...python.exe -m uvicorn callbot.apps.api:app --port 8000
Then open  http://127.0.0.1:8000/ui    for the validation page (the same capability as `nbq chat`)
      and  http://127.0.0.1:8000/docs  for interactive Swagger UI.
Bind address: API_HOST / API_PORT in .env (0.0.0.0 inside a container; 127.0.0.1 by default).

Typical flow:
    POST /calls            {"rep_id":"rep1"}                  -> {session_id, hcp, agenda...}
    POST /calls/{id}/turn  {"utterance":"I left 6 samples"}   -> {kind, reply, latency, ...}
    GET  /calls/{id}                                          -> transcript + slots + latency
    POST /calls/{id}/end                                      -> extracted Interaction
"""

from __future__ import annotations

import json
import re
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel

from callbot.apps import forensics, review, trace
from callbot.legacy.tools.qa_cli import _bot_prompt, _richest_hcp, _safe_propose
from callbot.legacy.tools.qa_suite import _safe_extract
from callbot.config import load_settings
from callbot.container import build_system
from callbot.models import AEEvent, CallSession, SlotState, Turn, fact_id
from callbot.legacy.session import (
    transcript_text_for_extraction,
    apply_rolling_interaction,
    enrich_from_utterance,
    enrich_store_from_interaction,
)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _phrase(small_llm, compliance, system_prompt: str, user_prompt: str):
    """Stream the SLM reply quietly; return (guarded_text, ttft_ms, full_ms).

    Resilient: if the model stalls/errors mid-stream, return whatever streamed so far
    (possibly empty) instead of raising — the caller substitutes a deterministic fallback
    so a turn can never die on a flaky API call."""
    t0 = time.perf_counter()
    ttft = None
    parts: list[str] = []
    try:
        for chunk in small_llm.stream(system_prompt, [{"role": "user", "content": user_prompt}]):
            if ttft is None:
                ttft = (time.perf_counter() - t0) * 1000.0
            parts.append(chunk)
    except Exception:
        pass  # stall/timeout -> return partial; caller falls back if empty
    total = (time.perf_counter() - t0) * 1000.0
    text = compliance.guard_output("".join(parts).strip())
    return text, (ttft if ttft is not None else total), total


def _fallback_reply(s, cs: "_Sess", action) -> str:
    """Instant, LLM-free reply for the action (the passthrough phraser) — used when live
    phrasing stalls/fails so the turn always completes with a sensible line."""
    try:
        hcp_ctx = cs.store.get_hcp_context(cs.session.hcp_id)
    except Exception:
        from callbot.models import HCP, HCPContext
        hcp_ctx = HCPContext(hcp=HCP(id=cs.session.hcp_id, name="the HCP"))
    try:
        return s.phraser.phrase(action, hcp_ctx) or "Got it — noted."
    except Exception:
        return "Got it — noted."


def _p50(xs: list[float]) -> Optional[int]:
    if not xs:
        return None
    s = sorted(xs)
    return round(s[len(s) // 2])


@dataclass
class _Sess:
    session: CallSession
    store: object
    recent: list = field(default_factory=list)
    ttfts: list = field(default_factory=list)
    totals: list = field(default_factory=list)
    prop_fut: Optional[Future] = None       # §4a proposal (computed last turn)
    extract_fut: Optional[Future] = None     # rolling extraction
    n_4a: int = 0
    spec_tries: int = 0                      # speculation attempted (turn endpoint)
    spec_hits: int = 0                       # speculative phrasing reused (fast path hit)
    spec_cands: int = 0                      # total speculative phrasings issued (token cost)
    slots_seen: set = field(default_factory=set)  # slots already reported filled (for trace diff)
    debrief: object = None                   # a DebriefCall when DIALOGUE_CORE=debrief answers this call
    review: object = None                    # the review record (events, reviewer notes, export) - server-side


# ---------------------------------------------------------------------------
# app lifecycle — build the system once, wire background lanes
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Tests may inject a Settings via app.state.settings_override (e.g. the mock provider);
    # production reads .env via load_settings().
    settings = getattr(app.state, "settings_override", None) or load_settings()
    # Wrap every role's LLM client in the demo tracer so the UI can show real backend
    # transactions (fast vs background lanes). Pure observability — no behavior change.
    s = build_system(settings, llm_wrapper=trace.make_wrapper(settings))
    st = s.settings
    app.state.sys = s
    app.state.reasoner = None
    if st.incall_reasoning_enabled and st.provider_for("incall") != "mock":
        from callbot.legacy.incall_reasoner import LLMInCallReasoner
        from callbot.llm.factory import build_llm_from_settings
        # Wrap the §4a client in the tracer too, so its background calls show on the Wire /
        # Engine Room (it's built here, separately from build_system's wiring).
        incall_llm = trace.make_wrapper(st)("incall", build_llm_from_settings(st, "incall"))
        app.state.reasoner = LLMInCallReasoner(incall_llm)
    app.state.rolling_on = bool(getattr(st, "rolling_extraction_enabled", False))
    app.state.roll_n = max(1, int(getattr(st, "rolling_extraction_every_n", 3)))
    # 3 parallel speculative phrasings (phase-default + gate outcomes) + the two background
    # lanes (4a reasoning, rolling extraction) per in-flight call — a pool of 4 serialised them.
    app.state.executor = ThreadPoolExecutor(max_workers=12)
    app.state.sessions = {}
    app.state.store_baselines = {}   # rep_id -> snapshot, for POST /test/reset
    app.state.reviews = {}           # sid -> ReviewLog of a FINISHED call, so it can still be exported (bounded)
    app.state.debrief = None
    if str(getattr(st, "dialogue_core", "legacy")).lower() == "debrief":
        from callbot.postcall.service import DebriefRuntime
        app.state.debrief = DebriefRuntime(st, tree_path=st.debrief_tree_path, compliance=s.compliance)
        if getattr(st, "debrief_warm_up", True):
            # before the first call is taken: the first request of each model client pays connection set-up (9-15 s)
            import logging
            logging.getLogger("callbot.api").warning("warming the model clients: %s", app.state.debrief.warm_up())
    app.state.precall = None
    app.state.precalls = {}
    if getattr(st, "precall_enabled", False):
        # the PRE-CALL prep (/precalls, callbot/precall/api.py): its own tree and runtime, the debrief's barrier
        # repository when the debrief runs (one repository per process), independent of DIALOGUE_CORE
        from callbot.precall.service import PrepRuntime
        app.state.precall = PrepRuntime(st, tree_path=st.precall_tree_path, compliance=s.compliance,
                                        barriers=getattr(app.state.debrief, "barriers", None))
        if getattr(st, "debrief_warm_up", True):        # its own clients: cold, the first prep turn paid 3+ s
            import logging
            logging.getLogger("callbot.api").warning("warming the pre-call model clients: %s", app.state.precall.warm_up())
    try:
        yield
    finally:
        app.state.executor.shutdown(wait=False)


app = FastAPI(
    title="Callbot — Field Call-Logging Assistant API",
    version="1.0",
    description="End-to-end test/validation surface for the two-speed call-logging pipeline.",
    lifespan=lifespan,
)

# CORS: the dev UI runs on a different origin (e.g. http://localhost:3000) than the API, so the
# browser blocks every cross-origin response unless the server sends Access-Control-Allow-Origin.
# Origins are configured via CORS_ALLOW_ORIGINS in .env (comma-separated; "*" = any). This applies
# to ALL routes, including /targets and the precall/debrief turn endpoints the UI calls directly.
_cors_origins = load_settings().cors_origin_list()
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    # a wildcard origin cannot be combined with credentials (the browser rejects it), so only
    # allow credentials when origins are explicitly listed.
    allow_credentials=_cors_origins != ["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

from callbot.precall.api import router as _precall_router   # noqa: E402  (/precalls - the pre-call prep)

app.include_router(_precall_router)


# ---------------------------------------------------------------------------
# request models
# ---------------------------------------------------------------------------

class StartReq(BaseModel):
    rep_id: str = "rep1"
    hcp_id: Optional[str] = None  # omit to auto-pick the richest-history HCP for the rep
    reviewer: str = ""            # who is validating (shown in the export)
    client: str = "api"           # which client started the call: ui | nbq | api


class TurnReq(BaseModel):
    utterance: str


class NoteReq(BaseModel):
    text: str


class ResetReq(BaseModel):
    rep_id: str
    hcp_id: str
    product: str = "INLEXZO"
    stage: str = "unknown"     # query-graph stage to start the HCP x product at


class FeedbackReq(BaseModel):
    rating: int                       # +1 / -1 (or any score)
    turn_index: Optional[int] = None  # omit for whole-call feedback
    note: str = ""


# ---------------------------------------------------------------------------
# endpoints
# ---------------------------------------------------------------------------

@app.get("/health")
def health():
    st = app.state.sys.settings
    return {
        "status": "ok",
        "models": {
            "agenda": f"{st.provider_for('large')}:{st.model_for('large')}",
            "phrasing": f"{st.provider_for('small')}:{st.model_for('small')}",
            "classifier": f"{st.provider_for('classifier')}:{st.model_for('classifier')}",
            "extractor": f"{st.provider_for('extract')}:{st.model_for('extract')}",
            "incall": f"{st.provider_for('incall')}:{st.model_for('incall')}",
            "memory": f"{st.provider_for('memory')}:{st.model_for('memory')}",
        },
        "core": "debrief" if app.state.debrief is not None else "legacy",
        "precall": getattr(app.state, "precall", None) is not None,
        "warm_up": getattr(app.state.debrief, "warmed", {}) if app.state.debrief is not None else {},
        "build": review.build_id(),
        "background_lanes": {
            "incall_4a": app.state.reasoner is not None,
            "rolling_extraction": app.state.rolling_on,
            "rolling_every_n": app.state.roll_n,
        },
        "active_sessions": len(app.state.sessions),
        "working_set_loader": getattr(st, "working_set_loader", None),
    }


@app.get("/accounts/{account_id}/barriers")
def account_barriers(account_id: str):
    """The barriers documented at an account, with status and history - what a rep should follow up at the next visit
    (history entries with next_visit = true). Empty when the debrief core's account barriers are off."""
    rt = app.state.debrief
    repo = getattr(rt, "barriers", None) if rt is not None else None
    if repo is None:
        return {"account_id": account_id, "enabled": False, "barriers": []}
    # the same rule as speech: a record not cleared to be told to a rep (reimbursement team, clinical preference) is not
    # returned by this rep-facing read either, and the CRM text itself never is
    recs = [b for b in repo.for_account(account_id, getattr(rt, "product_id", "")) if b.speakable()]
    return {"account_id": account_id, "enabled": True,
            "barriers": [b.model_dump(exclude={"documented"}) for b in recs],
            "next_visit": [b.say for b in recs if b.status == "open" and b.history and b.history[-1].get("next_visit")]}


@app.get("/reps/{rep_id}/hcps")
def list_hcps(rep_id: str):
    s = app.state.sys
    try:
        store, _retr, _ = s.warmer.get(rep_id)
    except Exception as e:
        raise HTTPException(404, f"rep '{rep_id}' not found: {e}")
    hcps = store.hcps_for_rep(rep_id)
    return {
        "rep_id": rep_id,
        "hcps": [{"id": h.id, "name": getattr(h, "name", ""),
                  "specialty": getattr(h, "specialty", "")} for h in hcps],
    }


@app.post("/calls")
def start_call(req: StartReq):
    s = app.state.sys
    try:
        store, _retr, _ = s.warmer.get(req.rep_id)
    except Exception as e:
        raise HTTPException(404, f"rep '{req.rep_id}' not found: {e}")
    hcp_id = req.hcp_id or _richest_hcp(store, req.rep_id)
    if not hcp_id:
        raise HTTPException(404, f"no HCP found for rep '{req.rep_id}'")
    try:
        ctx = store.get_hcp_context(hcp_id)
    except Exception as e:
        raise HTTPException(404, f"HCP '{hcp_id}' not found: {e}")

    # Create the session id up-front so the (one-time, slow) agenda generation on the
    # large model is attributed to this session in the trace (the "oneshot" lane).
    sid = uuid.uuid4().hex[:12]
    if app.state.debrief is not None:
        # The tree-walk core: no agenda generation, no background lanes - the tree decides what is
        # asked and the visit record is the state.
        from callbot.postcall.service import DebriefCall
        call = DebriefCall(app.state.debrief, sid, req.rep_id, hcp_id, store, ae_sink=s.ae_sink,
                           richness=int(getattr(s.settings, "debrief_richness", 0)) or None)
        sess = CallSession(id=sid, hcp_id=hcp_id, rep_id=req.rep_id, slot_state=SlotState.fresh(), agenda=[])
        greeting = call.open()
        log = review.ReviewLog(_review_meta(sid, req, hcp_id, ctx))
        log.greeting(greeting)
        app.state.sessions[sid] = _Sess(session=sess, store=store, debrief=call, review=log)
        return {"session_id": sid, "rep_id": req.rep_id, "hcp_id": hcp_id, "greeting": greeting,
                "core": "debrief", "flow": call.flow_now(), "specialty": getattr(ctx.hcp, "specialty", ""),
                "account_barriers": [], "account_insights": [], "agenda": [], "agenda_gen_ms": 0,
                "background_lanes": {"incall_4a": False, "rolling_extraction": False}}
    agenda = store.get_cached_agenda(hcp_id)
    agenda_ms = 0.0
    if not agenda:
        t0 = time.perf_counter()
        with trace.session_scope(sid):
            agenda = s.agenda_generator.generate(ctx)
        agenda_ms = (time.perf_counter() - t0) * 1000.0
        store.set_cached_agenda(hcp_id, agenda)

    sess = CallSession(id=sid, hcp_id=hcp_id, rep_id=req.rep_id,
                       slot_state=SlotState.fresh(), agenda=agenda)
    cs = _Sess(session=sess, store=store)
    app.state.sessions[sid] = cs
    forensics.start(sid, rep_id=req.rep_id, hcp_id=hcp_id)

    # Bot initiates the call: greet first (GREETING -> IDENTIFY) so the FE shows the bot's
    # opening line before the rep speaks. Phrased via the SMALL model like any other turn.
    greeting = ""
    try:
        ga = s.dialogue_manager.open_call(sess)
        gsys, guser = _bot_prompt(ga.kind, "", "", opening=True,
                                  rep_name=getattr(store, "rep_name", lambda: "")())
        with trace.session_scope(sid):
            greeting, _gt, _gtot = _phrase(s.small_llm, s.compliance, gsys, guser)
        greeting = greeting.strip() or "Hi — ready to capture the details from your visit?"
        sess.transcript.append(Turn(speaker="bot", text=greeting))
        cs.recent.append(greeting)
    except Exception:
        greeting = "Hi — ready to capture the details from your visit?"
    trace.recorder.event(kind="graph", lane="event", label=f"call started · hcp {hcp_id}",
                         out_preview=f"{len(agenda)} agenda items · "
                                     f"{len(ctx.account_barriers)} barriers", session_id=sid)
    return {
        "session_id": sid,
        "rep_id": req.rep_id,
        "hcp_id": hcp_id,
        "greeting": greeting,  # the bot's opening line (bot initiates the call)
        "specialty": getattr(ctx.hcp, "specialty", ""),
        "account_barriers": ctx.account_barriers,
        "account_insights": ctx.account_insights,
        "agenda": [a.phrased_question for a in agenda[:5]],
        "agenda_gen_ms": round(agenda_ms),
        "background_lanes": {
            "incall_4a": app.state.reasoner is not None,
            "rolling_extraction": app.state.rolling_on,
        },
    }


# --- shared turn machinery (used by both the JSON and SSE endpoints) ----------

_SENT_END = re.compile(r"(.+?[.!?])\s", re.DOTALL)  # flush a sentence once whitespace follows

# Cap on speculative phrasings per turn (1 phase-default + up to N gate outcomes). They run
# in parallel with the classifier, so they cost tokens, not wall-clock.
_MAX_SPEC = 3
# Control turns worth pre-phrasing too, measured on stress round 4 (358 turns): the wrap-up
# offer ("that's the lot") was 10% of turns and a clarification ("you've lost me") 7% - each
# paying classifier + a second phrasing call (~1.8 s) instead of reusing a ready reply.
_CONTROL_SPEC = ("decline_more", "confusion")


def _prepare_turn(s, cs: "_Sess", sid: str, utt: str):
    """Consume background lanes, advance the dialogue policy, build the phrasing prompt.
    Returns (action, system_prompt, user_prompt, used_4a, rolling_applied)."""
    sess = cs.session
    # consume background lanes (non-blocking; the client gap hides them)
    if cs.prop_fut is not None and cs.prop_fut.done():
        try:
            sess.proposal = cs.prop_fut.result()
        except Exception:
            sess.proposal = None
        cs.prop_fut = None
    rolled = False
    if cs.extract_fut is not None and cs.extract_fut.done():
        try:
            it = cs.extract_fut.result()
        except Exception:
            it = None
        cs.extract_fut = None
        if it is not None:
            apply_rolling_interaction(sess, it)
            sess.rolling_interaction = it
            rolled = True
            # Live graph enrichment (§E1): write new access/medication issues + commitments
            # into the rep's graph so this and the next turn can surface follow-ups.
            try:
                rep_turns = sum(1 for t in sess.transcript if t.speaker == "rep")
                enrich_store_from_interaction(cs.store, sess.hcp_id, it,
                                              turn=rep_turns, session_id=sid)
            except Exception:
                pass
            trace.recorder.event(kind="rolling", lane="event",
                                 label="rolling extraction folded into slot state",
                                 out_preview=", ".join(it.products_discussed) or "(no new products)",
                                 session_id=sid)

    proposal_present = sess.proposal is not None
    prop_rationale = getattr(sess.proposal, "rationale", "") if proposal_present else ""
    sess.transcript.append(Turn(speaker="rep", text=utt))
    a = s.dialogue_manager.process_turn(sess, utt)   # consumes sess.proposal (§4a)
    used_4a = bool(proposal_present and a.kind in ("SURFACE", "WRAP_UP"))
    if used_4a:
        cs.n_4a += 1
        trace.recorder.event(kind="proposal", lane="event",
                             label=f"§4a proposal consumed → {a.kind}",
                             in_preview=prop_rationale or "", session_id=sid)
    if a.kind == "SURFACE":
        trace.recorder.event(kind="surface", lane="event",
                             label="surfaced account note from graph",
                             out_preview=(a.text or ""), session_id=sid)

    sysp, userp = _prompt_for(a, utt, cs.recent, sess.transcript)
    return a, sysp, userp, used_4a, rolled


def _prompt_for(a, utt: str, recent: list, transcript: list) -> tuple[str, str]:
    """Build the (system, user) phrasing prompt for an action — shared by the real path and
    the parallel speculative path so both render identically."""
    q = (a.text if a.kind in ("SURFACE", "RECAP") or (a.kind == "ASK" and a.category == "confirm")
         else (a.agenda_item.phrased_question if a.agenda_item
               else "confirm everything is captured"))
    avoid = (recent[-5:] if a.kind in ("ACKNOWLEDGE", "ACK_CONCERN", "DECLINE", "AE_ACK")
             or (a.kind == "WRAP_UP" and a.final) else None)
    opening = not any(t.speaker == "bot" for t in transcript)
    return _bot_prompt(a.kind, utt, q, avoid=avoid, opening=opening,
                       followup=a.followup, category=a.category,
                       recall=a.recall, recall_text=a.recall_text, final=a.final,
                       intro=a.intro, clarify=a.clarify, topic=a.topic,
                       topics_open=a.topics_open, discussed=a.discussed,
                       # a query-graph node is not the phraser's choice to second-guess
                       fixed_topic=bool(a.node_id), context_fact=a.context_fact,
                       confirmed=a.confirmed)


# A phrased question's own opener, dropped when a say-back line is put in front of it
# ("Got it — the script's in. Got it—is access sorted?" -> "... Is access sorted?").
_OPENER_RE = re.compile(r"^(got it|okay|ok|great|understood|noted|sounds good|right|perfect|"
                        r"thanks|alright)\s*[—–\-,:.!]*\s*", re.IGNORECASE)


def _with_sayback(line: str, reply: str) -> str:
    """Prefix the ready say-back line to the phrased question."""
    if not line:
        return reply
    body = _OPENER_RE.sub("", reply.strip(), count=1).strip() or reply.strip()
    return f"{line} {body[:1].upper() + body[1:]}"


def _actions_match(a, b) -> bool:
    """Do two actions render to the SAME reply? (so the speculative phrasing is reusable.)"""
    if a is None or b is None or a.kind != b.kind:
        return False
    if a.kind == "ASK":
        aid = a.agenda_item.id if a.agenda_item else None
        bid = b.agenda_item.id if b.agenda_item else None
        # context_fact changes the rendered sentence, so a speculative phrasing without it is
        # NOT reusable for an action that carries one.
        # `confirmed_line` is deliberately NOT compared: it is a ready prefix applied after
        # phrasing, so a say-back turn reuses the same pre-phrased question as a plain one.
        return ((a.topic, a.intro, a.clarify, a.category, aid, a.context_fact, a.confirmed)
                == (b.topic, b.intro, b.clarify, b.category, bid, b.context_fact, b.confirmed))
    return ((a.text or "") == (b.text or "") and a.final == b.final and a.recall == b.recall
            and a.followup == b.followup and a.category == b.category
            and (a.topic, a.node_id, a.context_fact, a.clarify, a.confirmed)
            == (b.topic, b.node_id, b.context_fact, b.clarify, b.confirmed))


def _spec_candidates(s, snap, utt: str, recent: list) -> list:
    """Enumerate the replies the bot could need THIS turn, without calling the classifier.

    1. The LLM-FREE phase-default action (intent assumed 'provide_info') — the common case.
    2. When the bot's last question was a query-graph GATE, the next question behind EACH of
       its answers (yes/no/ongoing...). A gate's outcomes are knowable before the rep speaks,
       so pre-phrasing all of them makes a gate turn hit the fast path WHICHEVER way it is
       answered — previously those turns diverged and paid classifier + phrasing serially.

    Pure and side-effect-free (runs on a deep copy, skips store reads): safe to run in
    parallel with the real turn. Returns [(action, system_prompt, user_prompt)], deduped.
    """
    out: list = []
    seen: set = set()

    def add(action):
        if action is None:
            return
        key = (action.kind, action.topic, action.node_id, action.text or "",
               action.category, action.final, action.intro, action.clarify,
               action.context_fact, action.confirmed)
        if key in seen:
            return
        seen.add(key)
        out.append((action, *_prompt_for(action, utt, recent, snap.transcript)))

    try:
        snap.transcript.append(Turn(speaker="rep", text=utt))
        # gate outcomes FIRST: computed from the pre-turn state, before process_turn mutates
        # the snapshot (it consumes qg_asked when the default route walks the checklist).
        try:
            gc = s.dialogue_manager.gate_candidates(snap)
        except Exception:
            gc = []
        # control-turn guesses each need the PRE-turn state too. At IDENTIFY the default guess
        # is the go-ahead ("yes, ready"); most openers name the HCP instead, which loads the
        # tree and asks its first question - so that is the extra guess there.
        guesses = (("provide_info",) if snap.phase == "identify" else _CONTROL_SPEC)
        bases = [snap.model_copy(deep=True) for _ in guesses]
        add(s.dialogue_manager.process_turn(snap, utt, speculative=True))
        for cand in gc[:_MAX_SPEC]:
            add(cand)
        for intent, base in zip(guesses, bases):
            try:
                add(s.dialogue_manager.process_turn(base, utt, speculative=True,
                                                    assume_intent=intent))
            except Exception:
                pass
    except Exception:
        return out
    return out


def _speculative_phrase(s, snap, utt: str, recent: list):
    """Back-compat single-candidate speculation (used by the SSE path)."""
    cands = _spec_candidates(s, snap, utt, recent)
    if not cands:
        return None, "", 0.0, 0.0
    da, sysp, userp = cands[0]
    reply, ttft, total = _phrase(s.small_llm, s.compliance, sysp, userp)
    return da, reply, ttft, total


def _finalize_turn(s, cs: "_Sess", sid: str, action, utt: str, reply: str,
                   ttft: float, total: float) -> dict:
    """Record the bot turn, route AEs (fail-open), schedule next-turn background lanes."""
    sess = cs.session
    sess.transcript.append(Turn(speaker="bot", text=reply))
    cs.recent.append(reply)
    cs.ttfts.append(ttft)
    cs.totals.append(total)

    ae_routed = False
    ae_source = None
    if action.kind == "AE_ACK":
        s.ae_sink.route(AEEvent(id=str(uuid.uuid4()), hcp_id=sess.hcp_id, rep_id=sess.rep_id,
                                session_id=sid, text=utt, source="fast_tripwire"))
        ae_routed, ae_source = True, "fast_tripwire"
    elif s.compliance.detect_adverse_event(utt):
        s.ae_sink.route(AEEvent(id=str(uuid.uuid4()), hcp_id=sess.hcp_id, rep_id=sess.rep_id,
                                session_id=sid, text=utt, source="regex_backstop"))
        ae_routed, ae_source = True, "regex_backstop"
    if ae_routed:
        trace.recorder.event(kind="ae", lane="event",
                             label=f"adverse event → safety queue ({ae_source})",
                             in_preview=utt, session_id=sid)

    # New slot fills since last turn → one event naming what was captured.
    filled_now = {k for k, v in sess.slot_state.filled.items() if v}
    newly = filled_now - cs.slots_seen
    if newly:
        trace.recorder.event(kind="slot", lane="event",
                             label="slots captured: " + ", ".join(sorted(newly)),
                             session_id=sid)
        cs.slots_seen = filled_now

    if action.kind == "WRAP_UP":
        sess.status = "wrapped"

    if app.state.reasoner is not None:
        ctx_now = cs.store.get_hcp_context(sess.hcp_id)
        cs.prop_fut = app.state.executor.submit(
            trace.with_session(sid, _safe_propose, app.state.reasoner,
                               sess.model_copy(deep=True), ctx_now)
        )
    rep_turns = sum(1 for t in sess.transcript if t.speaker == "rep")
    # Real-time enrichment (§E1): if the rep just named a specific access/medication issue,
    # write it into the graph now so the NEXT turn can follow up on it. Skip recall/recap
    # turns (the rep is asking ABOUT prior facts, not raising a new one).
    enriched_text = None
    try:
        if action.kind != "RECAP" and not action.recall:
            if enrich_from_utterance(cs.store, sess.hcp_id, utt, turn=rep_turns, session_id=sid):
                enriched_text = utt.strip().rstrip(".")
    except Exception:
        pass
    if app.state.rolling_on and cs.extract_fut is None and rep_turns % app.state.roll_n == 0:
        ttext = transcript_text_for_extraction(sess)   # declined chatter is not visit content
        cs.extract_fut = app.state.executor.submit(
            trace.with_session(sid, _safe_extract, s.extractor, ttext, sess.hcp_id, sess.rep_id)
        )

    return {
        "kind": action.kind,
        "ae_routed": ae_routed,
        "first_token_ms": round(ttft),
        "full_ms": round(total),
        "slots_filled": [k for k, v in sess.slot_state.filled.items() if v],
        "enriched": enriched_text,
    }


def _record_forensics(sid: str, utt: str, a, out: dict) -> None:
    """Append a per-turn forensic record (best-effort, off the hot path)."""
    try:
        forensics.record_turn(
            sid, rep=utt, bot=out.get("reply", ""), kind=a.kind,
            followup=a.followup, category=a.category, recall=a.recall,
            via_4a=out.get("via_4a", False), rolling_applied=out.get("rolling_applied", False),
            ae_routed=out.get("ae_routed", False), enriched=out.get("enriched"),
            slots_filled=out.get("slots_filled", []),
            first_token_ms=out.get("first_token_ms", 0), full_ms=out.get("full_ms", 0),
        )
    except Exception:
        pass


def _get_session(sid: str) -> "_Sess":
    cs = app.state.sessions.get(sid)
    if cs is None:
        raise HTTPException(404, "session not found (start a call with POST /calls)")
    return cs


@app.post("/calls/{sid}/turn")
def turn(sid: str, req: TurnReq):
    """Non-streaming: returns the full reply in one JSON (handy for scripts/tests)."""
    t_wall = time.perf_counter()  # server wall-clock: request in -> reply out
    s = app.state.sys
    cs = _get_session(sid)
    utt = (req.utterance or "").strip()
    if not utt:
        raise HTTPException(400, "empty utterance")
    if cs.debrief is not None:
        with trace.session_scope(sid):
            out = cs.debrief.turn(utt)
        out["wall_ms"] = round((time.perf_counter() - t_wall) * 1000.0)
        if cs.review is not None:
            cs.review.turn(utt, out)
        return out
    with trace.session_scope(sid):  # attribute classifier + phrasing calls to this session
        # Take the classifier OFF the blocking path: phrase the LLM-free phase-default
        # action in a parallel thread WHILE the real classifier runs. If the real route
        # matches the default (the common case), reuse the speculative phrasing — so the
        # reply is ready at ~max(classifier, phrasing) instead of classifier + phrasing.
        spec_futs: list = []
        try:
            snap = cs.session.model_copy(deep=True)
            for cand_a, cand_sys, cand_user in _spec_candidates(s, snap, utt, list(cs.recent)):
                spec_futs.append((cand_a, app.state.executor.submit(
                    _phrase, s.small_llm, s.compliance, cand_sys, cand_user)))
        except Exception:
            spec_futs = []

        a, sysp, userp, used_4a, rolled = _prepare_turn(s, cs, sid, utt)

        reply = ttft = total = None
        spec_reused = False
        if spec_futs:
            cs.spec_tries += 1
            cs.spec_cands += len(spec_futs)
            for da, fut in spec_futs:
                if not _actions_match(a, da):
                    continue  # a candidate we no longer need; its future is simply dropped
                try:
                    dreply, dttft, dtotal = fut.result(timeout=20)
                except Exception:
                    break
                if dreply.strip():
                    reply, ttft, total = dreply, dttft, dtotal
                    spec_reused = True
                    cs.spec_hits += 1
                    if da.node_id and da.node_id != (a.node_id or ""):
                        pass  # same rendered question, different node — still a valid reuse
                break
        if reply is None:  # divergent route (or spec failed) -> phrase the real action now
            reply, ttft, total = _phrase(s.small_llm, s.compliance, sysp, userp)
        if not reply.strip():  # live phrasing stalled/failed -> instant deterministic fallback
            reply = _fallback_reply(s, cs, a)
        if reply in cs.recent:  # exact duplicate -> regenerate once with a harder avoid
            opening = not any(t.speaker == "bot" for t in cs.session.transcript[:-1])
            q = (a.text if a.kind in ("SURFACE", "RECAP") or (a.kind == "ASK" and a.category == "confirm")
                 else (a.agenda_item.phrased_question if a.agenda_item else "confirm everything is captured"))
            sysp, userp = _bot_prompt(a.kind, utt, q, avoid=cs.recent[-8:], opening=opening,
                                      followup=a.followup, category=a.category,
                                      recall=a.recall, recall_text=a.recall_text, final=a.final,
                                      intro=a.intro, clarify=a.clarify, topic=a.topic,
                                      topics_open=a.topics_open, discussed=a.discussed,
                                      fixed_topic=bool(a.node_id),
                                      context_fact=a.context_fact,
                                      confirmed=a.confirmed)
            reply, ttft, total = _phrase(s.small_llm, s.compliance, sysp, userp)
        reply = _with_sayback(getattr(a, "confirmed_line", ""), reply)
        out = _finalize_turn(s, cs, sid, a, utt, reply, ttft, total)
    out.update({"reply": reply, "via_4a": used_4a, "rolling_applied": rolled,
                "followup": a.followup, "category": a.category,
                "recall": a.recall, "recall_text": a.recall_text,
                # latency instrumentation: was the pre-phrased reply reused, and the
                # server-side wall-clock for the whole turn (what a caller actually waits)
                "kind": a.kind, "spec_reused": spec_reused, "clarify": a.clarify,
                # a §4a fact woven INTO this question rather than taking a turn of its own
                "context_fact": a.context_fact,
                # answers recorded without asking (the rep already said them), and answers
                # banked for questions not reached yet
                "confirmed": a.confirmed or getattr(a, "confirmed_line", ""),
                "qg_volunteered": [v["node"] for v in cs.session.qg_volunteered_now],
                "qg_known": dict(cs.session.qg_known),
                # what the classifier read this turn - diagnosis only
                "read": dict(cs.session.last_read),
                # a signal-driven jump taken on this turn (audit / nbq display)
                "qg_jump": (dict(cs.session.qg_jumps[-1])
                            if cs.session.qg_jumps and cs.session.qg_jumps[-1].get("turn") is None
                            and a.node_id else {}),
                "spec_candidates": len(spec_futs),
                "qg_node": a.node_id or "", "qg_stage": cs.session.qg_stage,
                "qg_asked": cs.session.qg_asked, "qg_path": list(cs.session.qg_path),
                "ttft_ms": round(ttft or 0.0), "full_ms": round(total or 0.0),
                "wall_ms": round((time.perf_counter() - t_wall) * 1000.0)})
    _record_forensics(sid, utt, a, out)
    return out


@app.post("/calls/{sid}/turn/stream")
def turn_stream(sid: str, req: TurnReq):
    """SSE: streams the reply as compliance-checked sentence chunks (TTS-ready).

    Events:  `meta`  -> {kind, via_4a, rolling_applied}
             `token` -> {text}          (one per guarded sentence, as soon as it's ready)
             `done`  -> {reply, ae_routed, first_token_ms, full_ms, slots_filled}
    Tokens are emitted per-sentence AFTER the compliance output-guard, so a stripped
    medical-claim sentence is never streamed to the client.
    """
    s = app.state.sys
    cs = _get_session(sid)
    utt = (req.utterance or "").strip()
    if not utt:
        raise HTTPException(400, "empty utterance")
    if cs.debrief is not None:
        # The wording is the domain team's, ready the moment the reply has been read: stream it a
        # sentence at a time so TTS can start on the acknowledgement.
        t_wall = time.perf_counter()
        with trace.session_scope(sid):
            out = cs.debrief.turn(utt)
        out["wall_ms"] = round((time.perf_counter() - t_wall) * 1000.0)
        if cs.review is not None:
            cs.review.turn(utt, out)

        def _ready():
            yield f"event: meta\ndata: {json.dumps({'kind': out['kind'], 'core': 'debrief'})}\n\n"
            for sent in re.split(r"(?<=[.!?])\s+", out["reply"]):
                if sent:
                    yield f"event: token\ndata: {json.dumps({'text': sent + ' '})}\n\n"
            yield f"event: done\ndata: {json.dumps(out)}\n\n"
        return StreamingResponse(_ready(), media_type="text/event-stream")
    with trace.session_scope(sid):  # classifier runs here (sync, on the latency path)
        a, sysp, userp, used_4a, rolled = _prepare_turn(s, cs, sid, utt)

    def gen():
        # This body runs after the handler returns, iterated in copied contexts, so the
        # session contextvar can't carry — attribute the phrasing stream explicitly via
        # record_stream(session_id=sid), and pass sid to the finalize events directly.
        yield f"event: meta\ndata: {json.dumps({'kind': a.kind, 'via_4a': used_4a, 'rolling_applied': rolled})}\n\n"
        t0 = time.perf_counter()
        ttft = None
        buf = ""
        emitted: list[str] = []
        if getattr(a, "confirmed_line", ""):        # ready say-back: first sentence, instantly
            emitted.append(a.confirmed_line)
            yield f"event: token\ndata: {json.dumps({'text': a.confirmed_line + ' '})}\n\n"
        stream = trace.record_stream(
            s.small_llm, sysp, [{"role": "user", "content": userp}], session_id=sid,
        )
        try:
            for chunk in stream:
                if ttft is None:
                    ttft = (time.perf_counter() - t0) * 1000.0
                buf += chunk
                while True:
                    m = _SENT_END.match(buf)
                    if not m:
                        break
                    sent, buf = m.group(1).strip(), buf[m.end():]
                    if getattr(a, "confirmed_line", "") and len(emitted) == 1:
                        sent = _OPENER_RE.sub("", sent, count=1).strip()
                        sent = sent[:1].upper() + sent[1:]
                    clean = s.compliance.guard_output(sent)
                    if clean:
                        emitted.append(clean)
                        yield f"event: token\ndata: {json.dumps({'text': clean + ' '})}\n\n"
            if buf.strip():  # trailing partial sentence
                clean = s.compliance.guard_output(buf.strip())
                if clean:
                    emitted.append(clean)
                    yield f"event: token\ndata: {json.dumps({'text': clean})}\n\n"
        except Exception:
            pass  # stall/timeout mid-stream -> fall back below; the turn still completes
        total = (time.perf_counter() - t0) * 1000.0
        reply = " ".join(emitted).strip()
        if not reply:  # nothing streamed (stall/empty) -> instant deterministic fallback
            reply = _fallback_reply(s, cs, a)
            yield f"event: token\ndata: {json.dumps({'text': reply})}\n\n"
        out = _finalize_turn(s, cs, sid, a, utt, reply, (ttft if ttft is not None else total), total)
        out["reply"] = reply
        out["via_4a"] = used_4a
        out["rolling_applied"] = rolled
        out["followup"] = a.followup
        out["category"] = a.category
        out["recall"] = a.recall
        _record_forensics(sid, utt, a, out)
        yield f"event: done\ndata: {json.dumps(out)}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")


@app.get("/calls/{sid}/flow")
def get_flow(sid: str):
    """The question flow as it stands NOW (debrief core): the same `flow` block a turn returns, re-read - so compliance
    verdicts that land between turns (they run in the background while the rep talks) reach the page without a turn."""
    cs: _Sess = app.state.sessions.get(sid)
    if cs is None:
        raise HTTPException(404, "session not found")
    if cs.debrief is None:
        raise HTTPException(409, "the question flow is served by the debrief core (DIALOGUE_CORE=debrief)")
    return cs.debrief.flow_now()


@app.get("/calls/{sid}")
def get_call(sid: str):
    cs: _Sess = app.state.sessions.get(sid)
    if cs is None:
        raise HTTPException(404, "session not found")
    sess = cs.session
    if cs.debrief is not None:
        return {"session_id": sid, "rep_id": sess.rep_id, "hcp_id": sess.hcp_id, **cs.debrief.state()}
    return {
        "session_id": sid,
        "rep_id": sess.rep_id,
        "hcp_id": sess.hcp_id,
        "status": sess.status,
        "turns": [{"speaker": t.speaker, "text": t.text} for t in sess.transcript],
        "slots_filled": [k for k, v in sess.slot_state.filled.items() if v],
        "agenda_covered": len(sess.covered_agenda_ids),
        "incall_4a_acted_on": cs.n_4a,
        # position in the product query graph (stage-gated debrief tree)
        "qg_stage": sess.qg_stage, "qg_node": sess.qg_node, "qg_path": list(sess.qg_path),
        "speculation": {"tries": cs.spec_tries, "hits": cs.spec_hits,
                        "candidates": cs.spec_cands,
                        "hit_rate": round(cs.spec_hits / cs.spec_tries, 3) if cs.spec_tries else None},
        "latency_ms": {"first_token_p50": _p50(cs.ttfts), "full_p50": _p50(cs.totals),
                       "turns": len(cs.ttfts)},
    }


@app.get("/calls/{sid}/graph")
def get_graph(sid: str):
    """Export the rep's hot working-set graph for this session + retrieval highlights.

    `active_hcp_node` is the call's HCP; `raised_texts` are the barrier/insight notes the
    bot has surfaced so far (so the UI can light up the exact nodes pulled from the graph)."""
    cs: _Sess = app.state.sessions.get(sid)
    if cs is None:
        raise HTTPException(404, "session not found")
    sess = cs.session
    graph = cs.store.export_graph()
    raised: list = []
    barriers: list = []
    commitments: list = []
    try:
        ctx = cs.store.get_hcp_context(sess.hcp_id)
        barriers = ctx.account_barrier_nodes
        commitments = [{"text": c.text, "status": c.status} for c in ctx.open_commitments]
        raised = [
            t for t in (list(ctx.account_barriers) + list(ctx.account_insights))
            if fact_id(t) in sess.raised_context_ids
        ]
    except Exception:
        pass
    return {
        "session_id": sid,
        "rep_id": sess.rep_id,
        "active_hcp_node": f"hcp:{sess.hcp_id}",
        "raised_texts": raised,
        # live enrichment (§E1): account barrier nodes incl. source/category/needs_followup
        "account_barriers": barriers,
        "in_call_barriers": [b for b in barriers if b.get("source") == "in_call"],
        "open_commitments": commitments,
        **graph,
    }


@app.get("/trace")
def get_trace(since: int = 0, session: Optional[str] = None):
    """Live backend transaction trace (LLM calls + semantic events) for the demo UI.

    Poll with the last `last_seq` you saw as `since`; pass `session` to scope to one call.
    Each event carries its two-speed `lane` (fast | background | oneshot | event)."""
    events, last_seq = trace.recorder.since(since, session_id=session)
    return {"events": events, "last_seq": last_seq}


@app.get("/calls/{sid}/postmortem")
def postmortem(sid: str):
    """Forensic post-mortem of the call: per-turn latency, kind mix, lane usage, coverage
    gaps (turns handled generically → candidate signal for a new `kind`), latency bottleneck
    by model role, and any rep feedback."""
    pm = forensics.postmortem(sid)
    if pm is None:
        raise HTTPException(404, "no forensics for this session")
    return pm


@app.post("/calls/{sid}/feedback")
def feedback(sid: str, req: FeedbackReq):
    """Capture rep feedback — a reward signal for offline analysis / future RL. Omit
    `turn_index` for whole-call feedback, or set it to rate a specific turn."""
    ok = forensics.set_feedback(sid, req.rating, turn_index=req.turn_index, note=req.note)
    if not ok:
        raise HTTPException(404, "session or turn not found")
    return {"ok": True, "session_id": sid, "turn_index": req.turn_index, "rating": req.rating}


@app.post("/calls/{sid}/end")
def end_call(sid: str):
    """Authoritative write-back: extract -> store -> regenerate agenda -> snapshot.
    NOTE: this regenerates the next-visit agenda on the large model, so it can take
    tens of seconds — it's the real end-of-call slow path, off the conversational path."""
    s = app.state.sys
    cs: _Sess = app.state.sessions.get(sid)
    if cs is None:
        raise HTTPException(404, "session not found")
    sess = cs.session
    if cs.debrief is not None:
        # the visit record IS the call log; the Flow NBQ stage for the next visit is derived from it
        result = cs.debrief.end()
        if cs.review is not None:
            cs.review.end(result)
            _keep_review(sid, cs.review)
        app.state.sessions.pop(sid, None)
        forensics.drop(sid)
        return result
    trace.recorder.event(kind="graph", lane="event", label="end call → writeback (slow path)",
                         session_id=sid)
    with trace.session_scope(sid):  # attribute writeback extract + agenda regen (slow path)
        inter = s.session_manager.end_call(sess)
    events = getattr(s.ae_sink, "events", None)
    result = {
        "session_id": sid,
        "interaction": {
            "products_discussed": inter.products_discussed,
            "samples": [{"product_id": x.product_id, "qty": x.qty} for x in inter.samples],
            "key_points": inter.key_points,
            "objections": inter.objections,
            "commitments": inter.commitments,
            "sentiment": str(getattr(inter.sentiment, "value", inter.sentiment)),
            "adverse_event_flag": inter.adverse_event_flag,
        },
        "ae_events_routed_total": len(events) if events is not None else None,
        "incall_4a_acted_on": cs.n_4a,
        "speculation": {"tries": cs.spec_tries, "hits": cs.spec_hits,
                        "hit_rate": round(cs.spec_hits / cs.spec_tries, 3) if cs.spec_tries else None},
        "latency_ms": {"first_token_p50": _p50(cs.ttfts), "full_p50": _p50(cs.totals),
                       "turns": len(cs.ttfts)},
        # forensic post-mortem + where the JSONL flight-recorder was written
        "postmortem": forensics.postmortem(sid),
        "forensics_path": forensics.persist(sid, getattr(app.state, "forensics_dir", "forensics")),
    }
    app.state.sessions.pop(sid, None)
    forensics.drop(sid)
    return result


# ---------------------------------------------------------------------------
# test support — off unless TEST_ENDPOINTS_ENABLED=true in .env; loopback-only
# ---------------------------------------------------------------------------

# What a call WRITES into a rep's warm store: commitments/objections, in-call barrier nodes,
# committed interactions. Restored on reset so each scenario starts from the same state.
# ---------------------------------------------------------------------------
# The review record and the web page. The CLI (`nbq`) and the page at /ui are both THIN clients of these: the record of
# a call - its turns, the reviewer's notes, the export - is kept here, next to the call.
# ---------------------------------------------------------------------------

_UI_FILE = review.REPO_ROOT / "callbot" / "apps" / "web" / "index.html"
_MAX_REVIEWS = 200


def _review_meta(sid: str, req: "StartReq", hcp_id: str, ctx) -> dict:
    st = app.state.sys.settings
    rt = app.state.debrief
    return {"started": review.now(), "reviewer": req.reviewer, "client": req.client, "session_id": sid,
            "bot_build": review.build_id(), "models": health()["models"],
            "brand": _brand_name(rt.product_id) if rt is not None else "", "role": _rep_role(req.rep_id),
            "rep_id": req.rep_id, "hcp_id": hcp_id, "hcp_name": getattr(ctx.hcp, "name", hcp_id),
            "tree": rt.tree_label if rt is not None else "", "core": "debrief" if rt is not None else "legacy",
            "dialogue_core": getattr(st, "dialogue_core", "")}


def _brand_name(product_id: str) -> str:
    try:
        from callbot.data.jnj import build_jnj_dataset
        return next((b.name for b in build_jnj_dataset().brands if b.id == product_id), product_id)
    except Exception:
        return product_id


def _rep_role(rep_id: str) -> str:
    try:
        store, _r, _ = app.state.sys.warmer.get(rep_id)
        return store.rep_role()
    except Exception:
        return ""


def _keep_review(sid: str, log) -> None:
    reviews = app.state.reviews
    reviews[sid] = log
    while len(reviews) > _MAX_REVIEWS:
        reviews.pop(next(iter(reviews)))


def _review_of(sid: str):
    cs = app.state.sessions.get(sid)
    log = (cs.review if cs is not None else None) or app.state.reviews.get(sid)
    if log is None:
        raise HTTPException(404, "no review record for this session (only the debrief core keeps one)")
    return log


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse("/ui")


@app.get("/ui", include_in_schema=False)
def ui():
    """The validation page: the same capability as `nbq chat`, in a browser, served by this API."""
    if not _UI_FILE.exists():
        raise HTTPException(500, f"the web page is missing from this build ({_UI_FILE})")
    return FileResponse(_UI_FILE, media_type="text/html")


@app.get("/targets")
def list_targets():
    """Which rep and HCP a validation call can be made as, per brand x role (the rule `nbq` uses)."""
    rt = app.state.debrief
    if rt is None:
        return {"core": "legacy", "targets": []}
    from callbot.data.jnj import build_jnj_dataset
    from callbot import demo
    pack = demo.brand()
    return {"core": "debrief", "tree": rt.tree_label,
            "targets": review.targets(build_jnj_dataset(), rt.product_id, _brand_name(rt.product_id), rt.roles),
            "demo": (f"{pack.get('name', '')} - {pack.get('disclaimer', '')}" if pack else "")}


@app.post("/calls/{sid}/note")
def add_note(sid: str, req: NoteReq):
    """A reviewer's comment at this point of the call; it goes into the export."""
    text = (req.text or "").strip()
    if not text:
        raise HTTPException(400, "empty note")
    return {"ok": True, **_review_of(sid).note(text)}


@app.get("/calls/{sid}/export")
def export(sid: str, fmt: str = "json"):
    """The call so far - at any moment, also after it ended: fmt=md (readable) or fmt=json (every raw response)."""
    log = _review_of(sid)
    if fmt == "md":
        return PlainTextResponse(log.to_markdown(), media_type="text/markdown; charset=utf-8")
    if fmt == "json":
        return log.to_json()
    raise HTTPException(400, "fmt must be md or json")


_RESETTABLE_STORE_KEYS = ("_graph", "_commitments", "_objections", "_interactions", "_accounts")
_LOOPBACK = {"127.0.0.1", "::1", "localhost", "testclient"}


@app.post("/test/reset")
def test_reset(req: ResetReq, request: Request):
    """TEST SUPPORT: restore a rep's warm store to its baseline and set an HCP x product
    query-graph stage, so an API-level run can start each scenario from a known state.

    Returns 404 unless TEST_ENDPOINTS_ENABLED=true (indistinguishable from a missing route),
    and 403 for a non-loopback client even when enabled. The baseline is snapshotted on the
    FIRST reset for a rep — reset before a run's first call, or the baseline will include
    whatever earlier calls on that server already wrote."""
    import copy

    st = app.state.sys.settings
    if not getattr(st, "test_endpoints_enabled", False):
        raise HTTPException(404, "Not Found")
    host = (request.client.host if request.client else "") or ""
    if host not in _LOOPBACK:
        raise HTTPException(403, "test endpoints are loopback-only")
    try:
        store, _r, _ = app.state.sys.warmer.get(req.rep_id)
    except Exception as e:
        raise HTTPException(404, f"rep '{req.rep_id}' not found: {e}")
    baselines = app.state.store_baselines
    with store._lock:
        if req.rep_id not in baselines:
            baselines[req.rep_id] = {k: copy.deepcopy(getattr(store, k))
                                     for k in _RESETTABLE_STORE_KEYS}
            restored = False
        else:
            for k, v in baselines[req.rep_id].items():
                setattr(store, k, copy.deepcopy(v))
            restored = True
        store.set_product_stage(req.hcp_id, req.product, req.stage or "unknown")
    return {"ok": True, "rep_id": req.rep_id, "hcp_id": req.hcp_id,
            "stage": store.get_product_stage(req.hcp_id, req.product),
            "baseline": "restored" if restored else "captured"}


@app.post("/test/reset-demo")
def test_reset_demo():
    """TEST SUPPORT: put the demo back to how a fresh server starts, without a restart. The server remembers a visit in
    TWO places and both are cleared:
      - the account barriers (status + per-rep history, in memory AND in the state file): what was answered on a
        barrier, and the 14-day quiet period after a rep answered it;
      - the visit memory of every warmed rep (in memory only): 'last time you logged ...', open items, the stage,
        interactions. Each rep is re-loaded from the seed on their next call.
    Clearing only the barriers left the visit memory, so the bot still spoke of the earlier call until a restart.
    A call already open keeps what it loaded: start a new call after the reset.

    404 unless TEST_ENDPOINTS_ENABLED=true. Unlike the other test endpoints it answers any client, not only loopback:
    the demo is opened from another machine (a VM), where the loopback rule refused the '/ui' button with a 403."""
    st = app.state.sys.settings
    if not getattr(st, "test_endpoints_enabled", False):
        raise HTTPException(404, "Not Found")
    cleared, seen = 0, set()
    for attr in ("debrief", "precall"):
        repo = getattr(getattr(app.state, attr, None), "barriers", None)
        if repo is not None and hasattr(repo, "reset") and id(repo) not in seen:
            seen.add(id(repo))
            cleared += repo.reset()          # debrief and precall share ONE repository; reset it once
    reps = app.state.sys.warmer.forget_all()
    app.state.store_baselines.clear()        # a /test/reset baseline would put the forgotten state back
    return {"ok": True, "barriers_cleared": cleared, "barriers_on": bool(seen), "reps_reloaded": reps}


def main() -> None:
    """Serve the API. The bind address comes from .env (API_HOST / API_PORT): 127.0.0.1 by default, so a laptop does not
    expose it; 0.0.0.0 inside a container, where 127.0.0.1 is unreachable from outside (the image used to ship that)."""
    import uvicorn
    st = load_settings()
    uvicorn.run("callbot.apps.api:app", host=st.api_host, port=int(st.api_port), reload=False)


if __name__ == "__main__":
    main()
