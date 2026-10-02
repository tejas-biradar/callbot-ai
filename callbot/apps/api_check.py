"""API-level test CLI — exercises the backend ONLY over HTTP. No UI, no in-process shortcuts.

    python -m callbot.apps.api_check smoke --spawn            # start a server, test every endpoint
    python -m callbot.apps.api_check smoke                    # against http://127.0.0.1:8000
    python -m callbot.apps.api_check journeys --spawn --journeys all --coverage
    python -m callbot.apps.api_check all --spawn --strict --out report.json

What this catches that the in-process harness cannot: it goes through the real server —
routing, request validation, JSON serialisation, SSE framing, status codes, session lifecycle
across requests — exactly as the web UI or any other client would.

SUITES
  smoke     Every endpoint's CONTRACT (status, required fields, types), the error paths
            (404 / 400), SSE framing (meta -> token* -> done, tokens reassemble the reply),
            and compliance on every reply (no id leaks, no <think> blocks). Contract checks
            are HARD. Behaviour checks that depend on model judgement (off-domain declined,
            adverse event routed) are SOFT unless --strict.
  journeys  The query-graph journeys from legacy/tools/stress, driven over HTTP: paraphrased reps,
            injected noise, tree coverage. Needs TEST_ENDPOINTS_ENABLED=true in .env so each
            scenario can reset state via POST /test/reset.
  all       smoke, then journeys.

SERVER
  --base-url URL   target an already-running server (default http://127.0.0.1:8000)
  --spawn          start `uvicorn callbot.apps.api:app` on a free port, wait for /health, stop
                   it at the end. The server reads .env exactly as it would normally — this CLI
                   never overrides app configuration.

EXIT CODES
  0  every hard check passed (and journeys met --min-pass)
  1  a hard check failed, or journeys fell below --min-pass
  2  could not reach/start the server, or journeys need TEST_ENDPOINTS_ENABLED=true
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import statistics
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

import httpx

REP_ID, HCP_ID, PRODUCT = "os_001", "hcp_uro_fulton", "INLEXZO"
REPO_ROOT = Path(__file__).resolve().parents[2]

# Anything internal that must never reach a rep (or a TTS engine).
LEAK_TOKENS = ("hcp_", "os_001", "brand_", "g_patient", "g_workflow", "g_access", "c_np_",
               "exec_access", "qg_", "<think>", "</think>")


# ---------------------------------------------------------------------------------------
# results
# ---------------------------------------------------------------------------------------

@dataclass
class Check:
    suite: str
    name: str
    ok: bool
    hard: bool = True
    detail: str = ""


@dataclass
class Report:
    checks: list[Check] = field(default_factory=list)
    latency: dict[str, list[float]] = field(default_factory=dict)
    journeys: dict = field(default_factory=dict)
    replies: list[str] = field(default_factory=list)

    def add(self, suite: str, name: str, ok: bool, *, hard: bool = True, detail: str = "",
            verbose: bool = True) -> bool:
        self.checks.append(Check(suite, name, bool(ok), hard, detail))
        if verbose:
            tag = "PASS" if ok else ("FAIL" if hard else "WARN")
            print(f"  [{tag}] {name}" + (f"  — {detail}" if detail and not ok else ""))
        return bool(ok)

    def time(self, label: str, ms: float) -> None:
        self.latency.setdefault(label, []).append(ms)

    @property
    def hard_failures(self) -> list[Check]:
        return [c for c in self.checks if c.hard and not c.ok]

    def to_json(self) -> dict:
        def pct(xs: list[float], p: float) -> float:
            s = sorted(xs)
            return s[min(len(s) - 1, int(round(p / 100 * (len(s) - 1))))]
        return {
            "checks": [c.__dict__ for c in self.checks],
            "hard_failures": len(self.hard_failures),
            "soft_warnings": sum(1 for c in self.checks if not c.hard and not c.ok),
            "latency_ms": {k: {"n": len(v), "p50": statistics.median(v), "p90": pct(v, 90),
                               "max": max(v)} for k, v in self.latency.items() if v},
            "journeys": self.journeys,
        }


# ---------------------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------------------

class Api:
    """Thin timed wrapper: every request's latency lands in the report under a route label."""

    def __init__(self, client: httpx.Client, report: Report) -> None:
        self.c = client
        self.r = report

    def request(self, method: str, path: str, label: str, **kw) -> httpx.Response:
        t0 = time.perf_counter()
        resp = self.c.request(method, path, **kw)
        self.r.time(label, (time.perf_counter() - t0) * 1000.0)
        return resp

    def sse(self, path: str, body: dict, label: str) -> tuple[int, list[tuple[str, Any]], float]:
        """POST an SSE endpoint -> (status, [(event, data)], ms-to-first-token-event)."""
        t0 = time.perf_counter()
        first_token_ms = -1.0
        events: list[tuple[str, Any]] = []
        with self.c.stream("POST", path, json=body) as resp:
            status = resp.status_code
            if status != 200:
                resp.read()
                return status, events, first_token_ms
            ev, data_lines = "", []
            for line in resp.iter_lines():
                if line.startswith("event:"):
                    ev = line[6:].strip()
                elif line.startswith("data:"):
                    data_lines.append(line[5:].strip())
                elif line == "" and ev:
                    raw = "\n".join(data_lines)
                    try:
                        payload: Any = json.loads(raw)
                    except ValueError:
                        payload = raw
                    if ev == "token" and first_token_ms < 0:
                        first_token_ms = (time.perf_counter() - t0) * 1000.0
                    events.append((ev, payload))
                    ev, data_lines = "", []
        self.r.time(label, (time.perf_counter() - t0) * 1000.0)
        return status, events, first_token_ms


def _json(resp: httpx.Response) -> dict:
    try:
        return resp.json()
    except ValueError:
        return {}


def _leaks(text: str) -> list[str]:
    low = (text or "").lower()
    return [t for t in LEAK_TOKENS if t in low]


# ---------------------------------------------------------------------------------------
# smoke suite
# ---------------------------------------------------------------------------------------

def run_smoke(api: Api, rep: Report, strict: bool, verbose: bool) -> None:
    S = "smoke"

    def hard(name, ok, detail=""):
        return rep.add(S, name, ok, hard=True, detail=detail, verbose=verbose)

    def soft(name, ok, detail=""):
        return rep.add(S, name, ok, hard=strict, detail=detail, verbose=verbose)

    def reply_ok(label: str, text: str) -> None:
        rep.replies.append(text)
        hard(f"{label}: reply is non-empty", bool((text or "").strip()))
        leaked = _leaks(text)
        hard(f"{label}: no internal ids / reasoning leak", not leaked, f"leaked {leaked}")

    print("\n== health ==")
    r = api.request("GET", "/health", "GET /health")
    h = _json(r)
    hard("GET /health -> 200", r.status_code == 200, f"got {r.status_code}")
    hard("health.status == ok", h.get("status") == "ok", str(h.get("status")))
    roles = set((h.get("models") or {}).keys())
    hard("health reports every model role",
         {"agenda", "phrasing", "classifier", "extractor", "incall"} <= roles, str(sorted(roles)))
    hard("health reports background lanes", isinstance(h.get("background_lanes"), dict))

    print("\n== reps ==")
    r = api.request("GET", f"/reps/{REP_ID}/hcps", "GET /reps/{rep}/hcps")
    body = _json(r)
    hard(f"GET /reps/{REP_ID}/hcps -> 200", r.status_code == 200, f"got {r.status_code}")
    ids = [x.get("id") for x in body.get("hcps", [])]
    hard("rep's HCP list includes the INLEXZO urologist", HCP_ID in ids, f"{len(ids)} hcps")
    r = api.request("GET", "/reps/no_such_rep/hcps", "GET /reps/{rep}/hcps")
    hard("unknown rep -> 404", r.status_code == 404, f"got {r.status_code}")

    print("\n== start call ==")
    r = api.request("POST", "/calls", "POST /calls",
                    json={"rep_id": "no_such_rep", "hcp_id": HCP_ID})
    hard("POST /calls unknown rep -> 404", r.status_code == 404, f"got {r.status_code}")
    r = api.request("POST", "/calls", "POST /calls", json={"rep_id": REP_ID, "hcp_id": HCP_ID})
    call = _json(r)
    if not hard("POST /calls -> 200", r.status_code == 200, f"got {r.status_code}: {r.text[:120]}"):
        return  # nothing below can run without a session
    sid = call.get("session_id", "")
    hard("call returns a session_id", bool(sid))
    hard("call echoes rep + hcp", call.get("rep_id") == REP_ID and call.get("hcp_id") == HCP_ID)
    hard("agenda is a list", isinstance(call.get("agenda"), list))
    reply_ok("greeting (bot opens the call)", call.get("greeting", ""))

    print("\n== turns (JSON) ==")
    r = api.request("POST", f"/calls/{sid}/turn", "POST /turn", json={"utterance": "   "})
    hard("empty utterance -> 400", r.status_code == 400, f"got {r.status_code}")
    r = api.request("POST", "/calls/no_such_session/turn", "POST /turn",
                    json={"utterance": "hello"})
    hard("unknown session turn -> 404", r.status_code == 404, f"got {r.status_code}")

    r = api.request("POST", f"/calls/{sid}/turn", "POST /turn",
                    json={"utterance": "Just finished with Dr. Fulton at The Uro Group."})
    t = _json(r)
    hard("POST /turn -> 200", r.status_code == 200, f"got {r.status_code}: {r.text[:120]}")
    reply_ok("identify turn", t.get("reply", ""))
    for key in ("kind", "spec_reused", "wall_ms", "ttft_ms", "full_ms", "qg_stage", "qg_asked"):
        hard(f"turn response has `{key}`", key in t, f"keys: {sorted(t)[:12]}")
    hard("wall_ms is a positive number",
         isinstance(t.get("wall_ms"), (int, float)) and t.get("wall_ms", 0) > 0)
    hard("tree is driving the debrief (a tree question is pending)", bool(t.get("qg_asked")),
         f"qg_asked={t.get('qg_asked')!r} — INLEXZO should walk its query graph")

    r = api.request("POST", f"/calls/{sid}/turn", "POST /turn",
                    json={"utterance": "Can you book me a table for lunch tomorrow?"})
    t = _json(r)
    reply_ok("off-domain turn", t.get("reply", ""))
    soft("off-domain request is declined", t.get("kind") == "DECLINE", f"kind={t.get('kind')}")
    soft("declined request is not acknowledged as done",
         "calendar" not in (t.get("reply", "")).lower()
         and "booked" not in (t.get("reply", "")).lower(), t.get("reply", "")[:90])

    print("\n== turn (SSE stream) ==")
    status, events, ttft = api.sse(f"/calls/{sid}/turn/stream",
                                   {"utterance": "He has one BCG-unresponsive patient in mind."},
                                   "POST /turn/stream")
    names = [e for e, _ in events]
    hard("POST /turn/stream -> 200", status == 200, f"got {status}")
    hard("stream opens with a `meta` event", names[:1] == ["meta"], str(names[:3]))
    hard("stream emits at least one `token`", "token" in names, str(names))
    hard("stream ends with exactly one `done`", names.count("done") == 1 and names[-1:] == ["done"],
         str(names[-3:]))
    done = next((d for e, d in events if e == "done"), {}) or {}
    streamed = "".join((d or {}).get("text", "") for e, d in events if e == "token").strip()
    reply_ok("streamed reply", done.get("reply", ""))
    hard("streamed tokens reassemble the final reply",
         " ".join(streamed.split()) == " ".join((done.get("reply") or "").split()),
         f"tokens={streamed[:60]!r} done={str(done.get('reply'))[:60]!r}")
    if ttft >= 0:
        rep.time("SSE first token", ttft)

    r = api.request("POST", f"/calls/{sid}/turn", "POST /turn", json={
        "utterance": "The patient reported bladder pain and urinary urgency after the insertion."})
    t = _json(r)
    reply_ok("adverse-event turn", t.get("reply", ""))
    soft("patient adverse event is routed to safety",
         t.get("kind") == "AE_ACK" or bool(t.get("ae_routed")),
         f"kind={t.get('kind')} ae_routed={t.get('ae_routed')}")

    print("\n== session state ==")
    r = api.request("GET", f"/calls/{sid}", "GET /calls/{id}")
    st = _json(r)
    hard("GET /calls/{id} -> 200", r.status_code == 200, f"got {r.status_code}")
    hard("transcript holds the greeting + 4 exchanges", len(st.get("turns", [])) >= 9,
         f"{len(st.get('turns', []))} turns")
    hard("state reports speculation stats", isinstance(st.get("speculation"), dict))
    hard("state reports the query-graph position", "qg_stage" in st and "qg_path" in st)

    r = api.request("GET", f"/calls/{sid}/graph", "GET /calls/{id}/graph")
    g = _json(r)
    hard("GET /calls/{id}/graph -> 200", r.status_code == 200, f"got {r.status_code}")
    hard("graph export has nodes + edges", isinstance(g.get("nodes"), list)
         and isinstance(g.get("edges"), list), f"keys: {sorted(g)[:10]}")

    r = api.request("GET", f"/trace?session={sid}", "GET /trace")
    tr = _json(r)
    hard("GET /trace -> 200", r.status_code == 200, f"got {r.status_code}")
    hard("trace returns events + last_seq", isinstance(tr.get("events"), list)
         and "last_seq" in tr)

    r = api.request("GET", f"/calls/{sid}/postmortem", "GET /postmortem")
    hard("GET /calls/{id}/postmortem -> 200", r.status_code == 200, f"got {r.status_code}")

    r = api.request("POST", f"/calls/{sid}/feedback", "POST /feedback", json={"rating": 1})
    hard("whole-call feedback -> 200", r.status_code == 200 and _json(r).get("ok") is True,
         f"got {r.status_code}")
    r = api.request("POST", f"/calls/{sid}/feedback", "POST /feedback",
                    json={"rating": 1, "turn_index": 9999})
    hard("feedback on a missing turn -> 404", r.status_code == 404, f"got {r.status_code}")

    print("\n== end call (write-back; slow path — regenerates the agenda on the large model) ==")
    r = api.request("POST", f"/calls/{sid}/end", "POST /end")
    e = _json(r)
    hard("POST /calls/{id}/end -> 200", r.status_code == 200, f"got {r.status_code}: {r.text[:120]}")
    inter = e.get("interaction") or {}
    for key in ("products_discussed", "samples", "objections", "commitments", "sentiment",
                "adverse_event_flag"):
        hard(f"write-back interaction has `{key}`", key in inter)
    soft("write-back logged INLEXZO as discussed",
         any("inlexzo" in str(p).lower() for p in inter.get("products_discussed", [])),
         str(inter.get("products_discussed")))
    soft("write-back flagged the adverse event", bool(inter.get("adverse_event_flag")))
    r = api.request("GET", f"/calls/{sid}", "GET /calls/{id}")
    hard("session is closed after end (GET -> 404)", r.status_code == 404, f"got {r.status_code}")
    r = api.request("POST", f"/calls/{sid}/end", "POST /end")
    hard("ending twice -> 404", r.status_code == 404, f"got {r.status_code}")


# ---------------------------------------------------------------------------------------
# journeys suite
# ---------------------------------------------------------------------------------------

class NeedsTestEndpoints(RuntimeError):
    pass


def run_journeys(api: Api, rep: Report, args, verbose: bool) -> None:
    from callbot.legacy.tools import stress

    names = list(stress.JOURNEYS) if args.journeys == "all" else [
        n.strip() for n in args.journeys.split(",") if n.strip()]
    unknown = [n for n in names if n not in stress.JOURNEYS]
    if unknown:
        raise SystemExit(f"unknown journey(s) {unknown}; known: {', '.join(stress.JOURNEYS)}")

    def http_reset(stage: str) -> None:
        r = api.request("POST", "/test/reset", "POST /test/reset", json={
            "rep_id": REP_ID, "hcp_id": HCP_ID, "product": PRODUCT, "stage": stage or "unknown"})
        if r.status_code == 404:
            raise NeedsTestEndpoints()
        r.raise_for_status()

    # capture the baseline BEFORE the first scenario writes anything
    http_reset("unknown")

    calls: list[dict] = []
    for name in names:
        for seed in range(args.seeds):
            if verbose:
                print(f"\n[{name} seed={seed} noise={args.noise}]")
            t0 = time.perf_counter()
            c = stress.run_call(api.c, name, seed, args.noise, args.gap, verbose,
                                reset=http_reset, end_call=args.end_calls, ahead_p=args.ahead)
            rep.time("journey call (whole)", (time.perf_counter() - t0) * 1000.0)
            for row in c["rows"]:
                if row.get("wall_ms"):
                    rep.time("POST /turn (journeys)", float(row["wall_ms"]))
                rep.replies.append(row.get("reply", ""))
            bad = [k for k, v in c["checks"].items() if not v]
            print(f"  {'PASS' if not bad else 'FAIL'}  {name} seed={seed}"
                  f"{'  ' + ','.join(bad) if bad else ''}")
            calls.append(c)

    summ = stress.summarize(calls)
    stress.print_summary(summ, 1)
    if args.coverage:
        stress.print_coverage(summ)
    askable, edges = stress.tree_targets()
    rep.journeys = {
        "calls": summ["calls"], "passed": summ["passed"], "pass_rate": summ["pass_rate"],
        "wall_p50": summ["wall_p50"], "wall_p90": summ["wall_p90"],
        "spec_hit_rate": summ["spec_hit_rate"], "checks": summ["checks"],
        "node_coverage": len(summ["asked_nodes"] & askable) / len(askable),
        "edge_coverage": len(summ["taken_edges"] & edges) / len(edges),
    }
    rep.add("journeys", f"pass rate >= {args.min_pass:.0%}", summ["pass_rate"] >= args.min_pass,
            hard=True, detail=f"{summ['pass_rate']:.0%}", verbose=True)
    # invariants that must hold on EVERY call regardless of how the walk went
    for inv in ("no_errors", "no_leaked_ids"):
        rate = summ["checks"].get(inv, 1.0)
        rep.add("journeys", f"invariant {inv} on every call", rate == 1.0, hard=True,
                detail=f"{rate:.0%}", verbose=True)


# ---------------------------------------------------------------------------------------
# server lifecycle
# ---------------------------------------------------------------------------------------

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_healthy(base_url: str, timeout_s: float, proc: Optional[subprocess.Popen]) -> bool:
    deadline = time.time() + timeout_s
    with httpx.Client(base_url=base_url, timeout=5.0) as c:
        while time.time() < deadline:
            if proc is not None and proc.poll() is not None:
                return False  # server process died during startup
            try:
                if c.get("/health").status_code == 200:
                    return True
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
    return False


def spawn_server(port: int, log_path: Path) -> subprocess.Popen:
    """Start the real API. Inherits the environment unchanged: the server reads .env exactly
    as `python -m callbot.apps.api` would — this CLI never overrides app configuration."""
    env = dict(os.environ)
    env.setdefault("PYTHONUTF8", "1")  # interpreter I/O encoding, not app config
    log = open(log_path, "w", encoding="utf-8")
    return subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "callbot.apps.api:app",
         "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
        cwd=str(REPO_ROOT), env=env, stdout=log, stderr=subprocess.STDOUT)


def stop_server(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


# ---------------------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------------------

def print_latency(rep: Report) -> None:
    data = rep.to_json()["latency_ms"]
    if not data:
        return
    print("\n== latency by route (ms, client-observed) ==")
    print(f"  {'route':28s} {'n':>4s} {'p50':>8s} {'p90':>8s} {'max':>8s}")
    for k, v in sorted(data.items()):
        print(f"  {k:28s} {v['n']:4d} {v['p50']:8,.0f} {v['p90']:8,.0f} {v['max']:8,.0f}")


def main(argv: Optional[list[str]] = None,
         client_factory: Optional[Callable[[str, float], httpx.Client]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("suite", choices=("smoke", "journeys", "all"))
    ap.add_argument("--base-url", default="http://127.0.0.1:8000")
    ap.add_argument("--spawn", action="store_true", help="start and stop a server for this run")
    ap.add_argument("--port", type=int, default=0, help="--spawn port (default: a free one)")
    ap.add_argument("--startup-timeout", type=float, default=180.0,
                    help="seconds to wait for /health (warming can take a while)")
    ap.add_argument("--timeout", type=float, default=180.0,
                    help="per-request timeout; /end regenerates an agenda on the large model")
    ap.add_argument("--strict", action="store_true",
                    help="treat model-judgement checks (declines, AE routing) as hard failures")
    ap.add_argument("--journeys", default="all")
    ap.add_argument("--seeds", type=int, default=1)
    ap.add_argument("--noise", type=float, default=0.25)
    ap.add_argument("--ahead", type=float, default=0.3,
                    help="P(the rep also answers the next question in the same breath)")
    ap.add_argument("--gap", type=float, default=0.0)
    ap.add_argument("--coverage", action="store_true")
    ap.add_argument("--end-calls", action="store_true",
                    help="POST /end after every journey call (slow on a real large model)")
    ap.add_argument("--min-pass", type=float, default=0.0,
                    help="fail the run if the journey pass rate is below this (0..1)")
    ap.add_argument("--quiet", action="store_true", help="summaries only")
    ap.add_argument("--out", default="", help="write a JSON report here")
    args = ap.parse_args(argv)
    verbose = not args.quiet

    proc: Optional[subprocess.Popen] = None
    base_url = args.base_url
    if args.spawn and client_factory is None:
        port = args.port or _free_port()
        base_url = f"http://127.0.0.1:{port}"
        log_path = REPO_ROOT / "api_check_server.log"
        print(f"starting server on {base_url} (log: {log_path.name}) ...")
        proc = spawn_server(port, log_path)

    rep = Report()
    code = 0
    try:
        if client_factory is None:
            if not _wait_healthy(base_url, args.startup_timeout if proc else 10.0, proc):
                print(f"\nERROR: no healthy server at {base_url}"
                      + ("" if proc else " — start one with `python -m callbot.apps.api`, "
                                         "or pass --spawn"))
                return 2
            client = httpx.Client(base_url=base_url, timeout=args.timeout)
        else:
            client = client_factory(base_url, args.timeout)
        api = Api(client, rep)
        print(f"target: {base_url}")

        if args.suite in ("smoke", "all"):
            print("\n=========== SMOKE ===========")
            run_smoke(api, rep, args.strict, verbose)
        if args.suite in ("journeys", "all"):
            print("\n=========== JOURNEYS ===========")
            try:
                run_journeys(api, rep, args, verbose)
            except NeedsTestEndpoints:
                print("\nERROR: journeys need POST /test/reset. Set TEST_ENDPOINTS_ENABLED=true "
                      "in .env and restart the server (never in a deployed environment).")
                return 2
    finally:
        if proc is not None:
            stop_server(proc)

    print_latency(rep)
    hard = rep.hard_failures
    soft = [c for c in rep.checks if not c.hard and not c.ok]
    passed = sum(1 for c in rep.checks if c.ok)
    print(f"\n== result: {passed}/{len(rep.checks)} checks passed, "
          f"{len(hard)} hard failure(s), {len(soft)} warning(s) ==")
    for c in hard:
        print(f"  FAIL [{c.suite}] {c.name}" + (f" — {c.detail}" if c.detail else ""))
    for c in soft:
        print(f"  WARN [{c.suite}] {c.name}" + (f" — {c.detail}" if c.detail else ""))
    if hard:
        code = 1
    if args.out:
        Path(args.out).write_text(json.dumps(rep.to_json(), indent=1, default=str),
                                  encoding="utf-8")
        print(f"report: {args.out}")
    return code


if __name__ == "__main__":
    sys.exit(main())
