"""Helpers shared by the debrief and the pre-call prep: the patient-identifier check on durable data, and the
model-client warm-up."""

from __future__ import annotations

import re

# Safety backstop for durable data only; conversation decisions use the `patient_identifier` reading instead.
# An entry is dropped when it looks like it names a patient: a courtesy title and name, a name with an age, a date of
# birth, or a record number. When in doubt the entry is dropped: a patient identifier is never stored.
_IDENTIFIER_PATTERNS = [
    re.compile(r"\b(mr|mrs|ms|miss)\.?\s+[A-Z][a-z]+", re.I),                       # Mr Smith, Mrs. Alvarez
    re.compile(r"\b[A-Z][a-z]+\s+[A-Z][a-z]+\s*,?\s*(is\s+)?\d{1,3}\s*(years?\s*old|yo\b|y/o\b)?", re.X),   # Albert Smith, 67
    re.compile(r"\b(dob|date of birth)\b", re.I),
    re.compile(r"\b(mrn|medical record (number|no))\b", re.I),
    re.compile(r"\b\d{2}[/-]\d{2}[/-]\d{2,4}\b"),                                   # a date of birth written out
]


def _names_a_patient(words: str) -> bool:
    """Return True when the words look like they identify a patient."""
    text = words or ""
    for pattern in _IDENTIFIER_PATTERNS:
        m = pattern.search(text)
        if not m:
            continue
        if pattern is _IDENTIFIER_PATTERNS[1] and re.search(r"\b(dr|doctor)\b", text[max(0, m.start() - 12):m.end()], re.I):
            continue                        # a name after 'Dr' / 'Doctor' is the HCP, not a patient
        return True
    return False


def _warm(llm) -> str:
    """Send one tiny request through a model client and return how long it took, or why it failed."""
    import time as _time
    t0 = _time.perf_counter()
    try:
        llm.complete(system="Reply with the single word OK.", messages=[{"role": "user", "content": "ping"}])
        return f"{(_time.perf_counter() - t0) * 1000:.0f} ms"
    except Exception as exc:                          # a failed warm-up never stops the service
        return f"failed after {(_time.perf_counter() - t0) * 1000:.0f} ms ({type(exc).__name__})"


def warm_up(comprehender, timeout_s: float = 45.0) -> dict[str, str]:
    """Warm each distinct model client a turn uses with one tiny request, in parallel, before the first call.

    The first request on a client pays the connection set-up, so warming moves that cost off the first turn. It does
    not change anything the bot says or decides.

    Returns:
        Role -> the warm-up time, the failure, or a note that it is still warming after `timeout_s`."""
    from concurrent.futures import ThreadPoolExecutor, wait
    clients: dict[str, object] = {}
    for role, llm in (("reader", comprehender._llm), ("speaker", comprehender._speaker), ("memory", comprehender._memory)):
        if not any(llm is c for c in clients.values()):
            clients[role] = llm
    pool = ThreadPoolExecutor(max_workers=len(clients))
    futures = {role: pool.submit(_warm, llm) for role, llm in clients.items()}
    wait(list(futures.values()), timeout=timeout_s)
    out = {role: (f.result() if f.done() else f"still warming after {timeout_s:.0f} s") for role, f in futures.items()}
    pool.shutdown(wait=False)
    return out
