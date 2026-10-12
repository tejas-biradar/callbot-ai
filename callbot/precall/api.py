"""HTTP routes for the pre-call prep under `/precalls`, served by the same app as the debrief's `/calls`.

`callbot/apps/api.py` includes this router; `PRECALL_ENABLED=true` in .env builds `app.state.precall`.

    POST /precalls                     {rep_id, reviewer?, client?}  -> {session_id, greeting}
    POST /precalls/{sid}/turn          {utterance}                   -> the reply JSON (same shape as /calls/{sid}/turn)
    POST /precalls/{sid}/turn/stream   {utterance}                   -> SSE: meta, token (one per sentence), done
    GET  /precalls/{sid}                                             -> the brief, the plan so far
    POST /precalls/{sid}/end                                         -> the plan (saved on the HCP's visit file)
    POST /precalls/{sid}/note          {text}                        -> a reviewer note (goes into the export)
    GET  /precalls/{sid}/export?fmt=md|json

Each prep's turns, notes and export are kept in the same `ReviewLog` the debrief uses."""

from __future__ import annotations

import json
import re
import time
import uuid

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse, StreamingResponse
from pydantic import BaseModel

from callbot.apps import review

router = APIRouter(prefix="/precalls", tags=["pre-call prep"])
_MAX_KEPT = 200


class PrepStartReq(BaseModel):
    rep_id: str = "os_001"
    reviewer: str = ""
    client: str = "api"


class PrepTurnReq(BaseModel):
    utterance: str


class PrepNoteReq(BaseModel):
    text: str


def _brand(product_id: str) -> str:
    """Return the brand's display name for the tree's product id."""
    from callbot.apps.api import _brand_name
    return _brand_name(product_id)


def _rt(request: Request):
    rt = getattr(request.app.state, "precall", None)
    if rt is None:
        raise HTTPException(503, "the pre-call prep is off: set PRECALL_ENABLED=true in .env and restart")
    return rt


def _sessions(request: Request) -> dict:
    st = request.app.state
    if not hasattr(st, "precalls"):
        st.precalls = {}
    return st.precalls


def _get(request: Request, sid: str):
    s = _sessions(request).get(sid)
    if s is None:
        raise HTTPException(404, "pre-call session not found (start one with POST /precalls)")
    return s


@router.post("")
def start(req: PrepStartReq, request: Request):
    from callbot.precall.service import PrepCall
    rt = _rt(request)
    s = request.app.state.sys
    try:
        store, _retr, _ = s.warmer.get(req.rep_id)
    except Exception as e:
        raise HTTPException(404, f"rep '{req.rep_id}' not found: {e}")
    sid = uuid.uuid4().hex[:12]
    call = PrepCall(rt, sid, req.rep_id, store, ae_sink=s.ae_sink)
    greeting = call.open()
    st = s.settings
    log = review.ReviewLog({"started": review.now(), "reviewer": req.reviewer, "client": req.client, "session_id": sid,
                            "bot_build": review.build_id(), "brand": _brand(rt.product_id), "role": store.rep_role(),
                            "rep_id": req.rep_id, "hcp_id": "", "hcp_name": "(named by the rep)", "tree": rt.tree_label,
                            "core": "precall", "flow": "pre-call prep",
                            "models": {r: f"{st.provider_for(r)}:{st.model_for(r)}" for r in ("classifier", "small", "memory")}})
    log.greeting(greeting)
    _sessions(request)[sid] = {"call": call, "review": log}
    return {"session_id": sid, "rep_id": req.rep_id, "greeting": greeting, "core": "precall", "flow": call.last_flow}


@router.get("/reps")
def reps(request: Request):
    """List the reps the prep tree is for, each with the HCPs they can name (used by the /ui page and the CLI)."""
    rt = getattr(request.app.state, "precall", None)
    if rt is None:
        return {"enabled": False, "reps": []}
    from callbot.data.jnj import build_jnj_dataset
    from callbot.apps.review import targets
    out: dict[str, dict] = {}
    for t in targets(build_jnj_dataset(), rt.product_id, _brand(rt.product_id), rt.roles):
        r = out.setdefault(t["rep_id"], {"rep_id": t["rep_id"], "rep_name": t["rep_name"], "role": t["role"], "hcps": []})
        r["hcps"].append(t["hcp_name"])
    return {"enabled": True, "tree": rt.tree_label, "reps": list(out.values())}


def _turn(request: Request, sid: str, utterance: str) -> dict:
    s = _get(request, sid)
    utt = (utterance or "").strip()
    if not utt:
        raise HTTPException(400, "empty utterance")
    t0 = time.perf_counter()
    out = s["call"].turn(utt)
    out["wall_ms"] = round((time.perf_counter() - t0) * 1000.0)
    hcp = out.get("precall", {}).get("hcp") or {}
    if hcp.get("name"):
        s["review"].meta.update({"hcp_id": hcp.get("hcp_id", ""), "hcp_name": hcp["name"]})
    s["review"].turn(utt, out)
    return out


@router.post("/{sid}/turn")
def turn(sid: str, req: PrepTurnReq, request: Request):
    return _turn(request, sid, req.utterance)


@router.post("/{sid}/turn/stream")
def turn_stream(sid: str, req: PrepTurnReq, request: Request):
    out = _turn(request, sid, req.utterance)

    def gen():
        yield f"event: meta\ndata: {json.dumps({'kind': out['kind'], 'core': 'precall'})}\n\n"
        for sent in re.split(r"(?<=[.!?])\s+", out["reply"]):
            if sent:
                yield f"event: token\ndata: {json.dumps({'text': sent + ' '})}\n\n"
        yield f"event: done\ndata: {json.dumps(out)}\n\n"
    return StreamingResponse(gen(), media_type="text/event-stream")


@router.get("/{sid}")
def get_state(sid: str, request: Request):
    call = _get(request, sid)["call"]
    return {"session_id": sid, **call.state(), "flow": call.last_flow}


@router.post("/{sid}/end")
def end(sid: str, request: Request):
    s = _get(request, sid)
    result = s["call"].end()
    s["review"].end(result)
    kept = request.app.state.reviews
    kept[sid] = s["review"]                       # kept exportable after the end (shared with /calls, bounded)
    while len(kept) > _MAX_KEPT:
        kept.pop(next(iter(kept)))
    _sessions(request).pop(sid, None)
    return result


def _log(request: Request, sid: str):
    s = _sessions(request).get(sid)
    log = (s or {}).get("review") or request.app.state.reviews.get(sid)
    if log is None:
        raise HTTPException(404, "no record of this pre-call session")
    return log


@router.post("/{sid}/note")
def note(sid: str, req: PrepNoteReq, request: Request):
    text = (req.text or "").strip()
    if not text:
        raise HTTPException(400, "empty note")
    return {"ok": True, **_log(request, sid).note(text)}


@router.get("/{sid}/export")
def export(sid: str, request: Request, fmt: str = "json"):
    log = _log(request, sid)
    if fmt == "md":
        return PlainTextResponse(log.to_markdown().replace("# NBQ validation", "# Pre-call prep", 1),
                                 media_type="text/markdown; charset=utf-8")
    if fmt == "json":
        return log.to_json()
    raise HTTPException(400, "fmt must be md or json")
