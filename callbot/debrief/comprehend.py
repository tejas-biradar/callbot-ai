"""Reading one rep reply: the only place a model is used on the turn path.

The model does not choose the next question and does not answer a pending yes/no. It reports,
against closed sets, what the reply DOES (events), what it says about the HCP's funnel
(situations, facts), which information it gives (topics) and who was visited. The policy does
the rest deterministically.
"""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from typing import Optional

from callbot.debrief.record import EVENTS, FACTS, SITUATIONS, TOPICS, ReplyReading, VisitRecord


def _block(title: str, items: dict[str, str]) -> str:
    return title + "\n" + "\n".join(f"  {k}: {v}" for k, v in items.items())


SYSTEM = (
    "You read ONE reply from a pharmaceutical sales rep who is logging a visit to a urologist "
    "about INLEXZO (a bladder-cancer therapy used after BCG failure). An assistant asked the "
    "question shown; you report what the reply says, as JSON. You never decide what to ask next.\n\n"
    + _block("events - what the reply DOES (usually none):", EVENTS) + "\n\n"
    + _block("situations - what THIS reply newly says about this HCP's patients. Usually only the "
             "answer to the broad opening question carries one. Do not repeat what is already "
             "known; pick the ONE that fits unless the reply plainly describes two:", SITUATIONS) + "\n\n"
    + _block("facts:", FACTS) + "\n\n"
    + _block("covered - topics this reply makes it pointless to ask about. The test: if the "
             "assistant asked about that topic next, would the rep say 'I just told you'? Only "
             "then. Naming a category is not the detail (\"the main issue is prior authorization\" "
             "does not say what exactly is pending); interest or a delay is not a decision; "
             "\"the visit was about education\" does not say which topics. Never infer:", TOPICS) + "\n\n"
    "answer: \"yes\" / \"no\" only when the question was a yes/no check (ready to start? is that the "
    "same HCP? close the note?) and the reply answers it; else \"\".\n"
    "hcp_name / account / location: copy what the rep said. has_first_and_last_name is true only "
    "when BOTH a first and a last name of a person are given (\"Dr. Lawrence Kim\", \"Michael "
    "Patel\"); an account or city alone is not a name.\n"
    "identified / started: patient counts when stated; if the rep corrects a number, the corrected one.\n"
    "Use only the ids listed above. Empty lists are normal."
)


class Comprehender:
    """Reads a reply with the CLASSIFIER-role model. Results are cached on disk by prompt, so
    replaying the domain scripts again costs nothing unless the prompt changed."""

    def __init__(self, llm, cache_path: Optional[str] = ".debrief_cache/readings.jsonl") -> None:
        self._llm = llm
        self._lock = threading.Lock()
        self._cache: dict[str, dict] = {}
        self._path = Path(cache_path) if cache_path else None
        if self._path and self._path.exists():
            for line in self._path.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                    self._cache[row["k"]] = row["v"]
                except Exception:
                    continue
        self.calls = 0
        self.hits = 0

    @staticmethod
    def prompt(intent: str, question: str, reply: str, record: VisitRecord) -> str:
        known = ", ".join(record.situations + record.facts) or "nothing yet"
        return (f"Already known about this HCP: {known}\n"
                f"Assistant asked ({intent}): {question}\n"
                f"Rep replied: \"{reply}\"\n\nReturn the JSON.")

    def read(self, intent: str, question: str, reply: str, record: VisitRecord) -> ReplyReading:
        user = self.prompt(intent, question, reply, record)
        key = hashlib.sha1((SYSTEM + "\n" + user).encode("utf-8")).hexdigest()
        with self._lock:
            hit = self._cache.get(key)
        if hit is not None:
            self.hits += 1
            return ReplyReading(**hit)
        self.calls += 1
        try:
            out = self._llm.complete(system=SYSTEM, messages=[{"role": "user", "content": user}],
                                     response_model=ReplyReading)
            reading = out if isinstance(out, ReplyReading) else ReplyReading(**(out if isinstance(out, dict) else json.loads(out)))
        except Exception:
            return ReplyReading()              # unread: the policy simply asks again / moves on
        with self._lock:
            self._cache[key] = reading.model_dump()
            if self._path:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                with self._path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"k": key, "v": reading.model_dump()}, ensure_ascii=False) + "\n")
        return reading
