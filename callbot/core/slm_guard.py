"""The business's compliance classifier (an SLM endpoint) as a guardrail on questions ADDED during a call.

The debrief never writes a question - every wording is the domain team's, picked by the tree's conditions. A question that
joins the flow because of what the rep said is still checked by this second, independent guardrail before it is asked: the
whole conversation so far plus the candidate question as the last `Q` is sent to `POST <url>` (the endpoint's own format:
'Q1: ...\\nA1: ...'), and its `scope` decides. The standard questions of the opening flow are pre-approved and never sent.

Off every latency path: a check starts the moment a new question is QUEUED, on its own workers, while the conversation
goes on; by the time the walk reaches the question the verdict is normally in. When it is not, the walk waits a short
moment (`WAIT_S`) and otherwise passes the question over - a question that was not cleared is never asked.

On or off from `.env`: SLM_COMPLIANCE_ENABLED, SLM_COMPLIANCE_URL. Nothing else is configured: role and brand come from the
call, `context_id` is a random UUID per call."""

from __future__ import annotations

import json
import ssl
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Optional

import httpx

WAIT_S = 1.0                   # how long the walk waits for a verdict when it reaches an unchecked new question
TIMEOUT_S = 8.0                # one request; a later verdict still updates the flow if the call is still going

CHECKING, COMPLIANT, NOT_COMPLIANT, ERROR, PRE_APPROVED, OFF = (
    "checking", "compliant", "not_compliant", "error", "pre_approved", "off")


def qa_transcript(lines: list[tuple[str, str]], question: str) -> str:
    """The conversation in the endpoint's format: each bot line a `Qn`, each rep reply its `An`, the candidate last."""
    out, n = [], 0
    for who, text in lines:
        text = " ".join((text or "").split())
        if not text:
            continue
        if who == "bot":
            n += 1
            out.append(f"Q{n}: {text}")
        else:
            out.append(f"A{max(n, 1)}: {text}")
    out.append(f"Q{n + 1}: {' '.join(question.split())}")
    return "\n".join(out)


class Check:
    """One question's check: started once, read many times (the flow shows it, the walk may wait on it)."""

    def __init__(self, question: str) -> None:
        self.question, self.status, self.reason, self.ms = question, CHECKING, "", 0
        self.started = time.time()
        self.done = threading.Event()
        self.future: Optional[Future] = None

    def wait(self, timeout: float) -> str:
        self.done.wait(timeout)
        return self.status

    def view(self) -> dict:
        return {"status": self.status, "reason": self.reason, "ms": self.ms, "question": self.question}


class SlmGuard:
    def __init__(self, url: str, workers: int = 4, client: Optional[httpx.Client] = None) -> None:
        self.url = url
        # the system's own trust store (a company CA is installed there, not in certifi's bundle)
        self._client = client or httpx.Client(timeout=TIMEOUT_S, verify=ssl.create_default_context())
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="slm-guard")

    def start(self, question: str, lines: list[tuple[str, str]], role: str, brand: str, context_id: str) -> Check:
        check = Check(question)
        body = {"context_id": context_id, "role": role, "transcript": qa_transcript(lines, question), "brand": [brand]}
        check.future = self._pool.submit(self._run, check, body)
        return check

    def _run(self, check: Check, body: dict) -> None:
        t0 = time.perf_counter()
        try:
            r = self._client.post(self.url, json=body, headers={"accept": "*/*", "x-cls-mode": "SLM"})
            r.raise_for_status()
            got = r.json()
            scope = str(got.get("scope") or "").strip().lower()
            check.status = COMPLIANT if scope == "compliant" else NOT_COMPLIANT
            check.reason = str(got.get("reason") or "")
            check.ms = int(round(float((got.get("timing_ms") or {}).get("api_total") or 0))) or int((time.perf_counter() - t0) * 1000)
        except (httpx.HTTPError, ValueError, json.JSONDecodeError) as e:
            check.status, check.reason = ERROR, f"{type(e).__name__}: {str(e)[:200]}"
            check.ms = int((time.perf_counter() - t0) * 1000)
        finally:
            check.done.set()
