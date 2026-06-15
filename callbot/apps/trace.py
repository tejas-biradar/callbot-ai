"""Live telemetry for the demo UI — a thread-safe trace of backend transactions.

This is a *demo/observability* surface, not part of the call pipeline. It records every
LLM call (via :class:`TracingLLM`) plus semantic events (surface / §4a proposal / rolling
extraction / AE routing / slot fills) into one process-global ring buffer, tagged by the
two-speed *lane* so the UI can show the fast path (on the latency critical path) versus the
background lanes (hidden in the inter-turn gap).

Nothing here changes call behavior: tracing is pure side-effect recording, failures are
swallowed, and the wrapper delegates verbatim to the inner client.
"""

from __future__ import annotations

import contextvars
import itertools
import threading
import time
from collections import deque
from contextlib import contextmanager
from typing import Any, Iterator, Optional

from callbot.interfaces import LLMClient

# Current session id for attribution. ThreadPoolExecutor does NOT propagate contextvars
# to worker threads, so background lanes must set this explicitly (see with_session()).
_SESSION: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "callbot_trace_session", default=None
)

_NOW_MS = lambda: time.time() * 1000.0  # noqa: E731  epoch ms, for client-side ordering


def _clip(text: str, n: int = 140) -> str:
    """One-line, length-bounded preview. Never echoes a full prompt (no secret leakage)."""
    s = " ".join(str(text).split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _user_preview(messages: list[dict[str, str]]) -> str:
    for m in reversed(messages or []):
        if m.get("role") == "user":
            return _clip(m.get("content", ""))
    return ""


class TraceRecorder:
    """Bounded, lock-guarded ring buffer of trace events with a monotonic seq."""

    def __init__(self, maxlen: int = 4000) -> None:
        self._events: deque[dict] = deque(maxlen=maxlen)
        self._by_seq: dict[int, dict] = {}  # in-flight events, for finish()/update()
        self._seq = itertools.count(1)
        self._lock = threading.Lock()

    def start(
        self,
        *,
        lane: str,
        role: Optional[str],
        model: str,
        provider: str,
        kind: str = "llm",
        label: str = "",
        in_preview: str = "",
        session_id: Optional[str] = None,
    ) -> int:
        with self._lock:
            seq = next(self._seq)
            ev = {
                "seq": seq,
                "session_id": session_id if session_id is not None else _SESSION.get(),
                "lane": lane,
                "role": role,
                "model": model,
                "provider": provider,
                "kind": kind,
                "label": label or (role or kind),
                "in_preview": in_preview,
                "out_preview": "",
                "status": "start",
                "t_start_ms": _NOW_MS(),
                "ttft_ms": None,
                "dur_ms": None,
            }
            self._events.append(ev)
            self._by_seq[seq] = ev
            return seq

    def update(self, seq: int, **fields: Any) -> None:
        with self._lock:
            ev = self._by_seq.get(seq)
            if ev is not None:
                ev.update(fields)

    def finish(self, seq: int, *, status: str = "ok", **fields: Any) -> None:
        with self._lock:
            ev = self._by_seq.pop(seq, None)
            if ev is not None:
                ev["status"] = status
                ev.update(fields)

    def event(
        self,
        *,
        kind: str,
        label: str,
        lane: str = "event",
        role: Optional[str] = None,
        model: str = "",
        provider: str = "",
        in_preview: str = "",
        out_preview: str = "",
        dur_ms: Optional[float] = None,
        session_id: Optional[str] = None,
    ) -> int:
        """Record a single, already-complete event (semantic, non-LLM)."""
        with self._lock:
            seq = next(self._seq)
            self._events.append(
                {
                    "seq": seq,
                    "session_id": session_id if session_id is not None else _SESSION.get(),
                    "lane": lane,
                    "role": role,
                    "model": model,
                    "provider": provider,
                    "kind": kind,
                    "label": label,
                    "in_preview": in_preview,
                    "out_preview": out_preview,
                    "status": "ok",
                    "t_start_ms": _NOW_MS(),
                    "ttft_ms": None,
                    "dur_ms": dur_ms,
                }
            )
            return seq

    def since(self, after_seq: int, session_id: Optional[str] = None) -> tuple[list[dict], int]:
        """Return events with seq > after_seq (for this session, plus session-less ones).

        Events are mutated in place (start → finish), so the cursor only advances over the
        contiguous prefix of COMPLETED events — an in-flight (status="start") event is
        re-sent on later polls once it finishes, instead of being skipped in its start state.
        Clients must dedupe/replace by `seq`.
        """
        with self._lock:
            out = [
                dict(ev)
                for ev in self._events
                if ev["seq"] > after_seq
                and (session_id is None or ev["session_id"] in (session_id, None))
            ]
        last = after_seq
        for ev in out:  # deque preserves seq order
            if ev["status"] == "start":
                break
            last = ev["seq"]
        return out, last


# Process-global recorder (the API imports this singleton).
recorder = TraceRecorder()


@contextmanager
def session_scope(session_id: Optional[str]):
    """Bind the current session id for a *synchronous* request/task scope.

    Only safe where enter/exit happen in the same context — not across a StreamingResponse
    generator (Starlette iterates it in copied contexts; use record_stream() there instead).
    The reset is guarded so a cross-context exit degrades gracefully rather than raising.
    """
    token = _SESSION.set(session_id)
    try:
        yield
    finally:
        try:
            _SESSION.reset(token)
        except ValueError:
            _SESSION.set(None)


def record_stream(client, system, messages, *, session_id,
                  role=None, model=None, provider=None, lane=None):
    """Manually-traced streaming with an EXPLICIT session id.

    Use inside a StreamingResponse generator, where the session contextvar can't carry
    across copied contexts. Unwraps a TracingLLM to avoid double-recording the same call.
    Yields the inner client's chunks verbatim.
    """
    inner = getattr(client, "_inner", client)
    role = role or getattr(client, "_role", "small")
    model = model or getattr(client, "_model", getattr(client, "model_id", ""))
    provider = provider or getattr(client, "_provider", "")
    lane = lane or getattr(client, "_lane", "fast")
    seq = recorder.start(lane=lane, role=role, model=model, provider=provider, kind="llm",
                         in_preview=_user_preview(messages), session_id=session_id)
    t0 = time.perf_counter()
    ttft = None
    parts: list[str] = []
    try:
        for chunk in inner.stream(system, messages):
            if ttft is None:
                ttft = (time.perf_counter() - t0) * 1000
                recorder.update(seq, ttft_ms=ttft)
            parts.append(chunk)
            yield chunk
    except Exception as exc:
        recorder.finish(seq, status="error", dur_ms=(time.perf_counter() - t0) * 1000,
                        out_preview=_clip(repr(exc)))
        raise
    recorder.finish(seq, status="ok", dur_ms=(time.perf_counter() - t0) * 1000,
                    ttft_ms=ttft, out_preview=_clip("".join(parts)))


def with_session(session_id: Optional[str], fn, *args, **kwargs):
    """Run fn with the session bound — use to wrap ThreadPoolExecutor.submit() targets."""
    def runner():
        with session_scope(session_id):
            return fn(*args, **kwargs)
    return runner


# Lane assignment per role: which side of the two-speed architecture a call sits on.
LANE_FOR_ROLE = {
    "small": "fast",         # user-facing phrasing — ON the latency path
    "classifier": "fast",    # per-turn comprehension — ON the latency path (sync, pre-phrasing)
    "incall": "background",  # §4a in-call reasoning — OFF the path
    "extract": "background", # rolling extraction + end writeback — OFF the path
    "large": "oneshot",      # agenda generation (gpt-5) — one-time, cached, OFF the path
}


class TracingLLM(LLMClient):
    """Wraps an LLMClient to record every complete()/stream() call into the recorder.

    Pure observability: delegates verbatim to the inner client; recording errors never
    surface to the caller (the call's own exceptions still propagate unchanged).
    """

    def __init__(self, inner: LLMClient, *, role: str, model: str, provider: str, lane: str):
        self._inner = inner
        self._role = role
        self._model = model
        self._provider = provider
        self._lane = lane

    @property
    def model_id(self) -> str:
        return self._inner.model_id

    def complete(self, system, messages, response_model=None):
        seq = recorder.start(
            lane=self._lane, role=self._role, model=self._model, provider=self._provider,
            kind="llm", in_preview=_user_preview(messages),
        )
        t0 = time.perf_counter()
        try:
            out = self._inner.complete(system, messages, response_model=response_model)
        except Exception as exc:
            recorder.finish(seq, status="error", dur_ms=(time.perf_counter() - t0) * 1000,
                            out_preview=_clip(repr(exc)))
            raise
        recorder.finish(seq, status="ok", dur_ms=(time.perf_counter() - t0) * 1000,
                        out_preview=_clip(_describe(out)))
        return out

    def stream(self, system, messages) -> Iterator[str]:
        seq = recorder.start(
            lane=self._lane, role=self._role, model=self._model, provider=self._provider,
            kind="llm", in_preview=_user_preview(messages),
        )
        t0 = time.perf_counter()

        def gen() -> Iterator[str]:
            ttft = None
            parts: list[str] = []
            try:
                for chunk in self._inner.stream(system, messages):
                    if ttft is None:
                        ttft = (time.perf_counter() - t0) * 1000
                        recorder.update(seq, ttft_ms=ttft)
                    parts.append(chunk)
                    yield chunk
            except Exception as exc:
                recorder.finish(seq, status="error", dur_ms=(time.perf_counter() - t0) * 1000,
                                out_preview=_clip(repr(exc)))
                raise
            recorder.finish(seq, status="ok", dur_ms=(time.perf_counter() - t0) * 1000,
                            ttft_ms=ttft, out_preview=_clip("".join(parts)))

        return gen()


def _describe(out: Any) -> str:
    """Short preview of a complete() result (str or a pydantic model)."""
    if isinstance(out, str):
        return out
    dump = getattr(out, "model_dump", None)
    if callable(dump):
        try:
            return str(dump())
        except Exception:
            pass
    return str(out)


def make_wrapper(settings):
    """Return an llm_wrapper(role, client) -> TracingLLM for build_system()."""
    def wrap(role: str, client: LLMClient) -> LLMClient:
        return TracingLLM(
            client,
            role=role,
            model=settings.model_for(role),
            provider=settings.provider_for(role),
            lane=LANE_FOR_ROLE.get(role, "background"),
        )
    return wrap
