"""Training data for M6 PATIENT PLACEMENT (docs/postcall/SLM_PLAN.md sections 4-7; rules in training/BRIEF.md).

INLEXZO-pathway specific: the phases (U/B/C/M/D) and flags come from the INLEXZO/OS tree (`phases`, `placement.flags`).

One item = one head on one rep reply. Input (what the model receives at inference, SLM_PLAN section 5):
  question  the bot's line the rep replied to (the opener question, or a mid-call question)
  reply     the rep's reply
  known     the patients already on record, exactly as the engine passes it (`VisitRecord.summary()` after the
            opener was placed); '' at the opener
  pathway   the tree the phase / flag definitions come from (label_sets.json holds them)
Heads (labels from the teacher = production `Comprehender.placement`, which already applies the count proof and the two
second looks):
  patients               list of {phase, count, who} + spans (type patient_<phase>) aligned to the reply
  counts                 {identified, started, count_retracted} + spans (identified_count / started_count) on the quotes
  flags                  list of tree flag ids
  eligibility_established  (input: reply only)  the second look `_eligibility_established`
  speaks_of_a_patient      (input: reply only)  the second look `_speaks_of_a_patient`

Sources: domain scripts (opener_broad answers + mid-call patient mentions), live-gate dev transcripts, the domain team's
review calls (test only), and gpt-5.4 generated trap replies (train). Rule expectations (script branch taken after the
opener, the domain review's known traps, the generator's intended category) are compared with the teacher; every
disagreement goes to review.csv, both labels kept.

    PYTHONUTF8=1 ./.venv/Scripts/python.exe training/build_m6_placement.py                       # full build
    PYTHONUTF8=1 ./.venv/Scripts/python.exe training/build_m6_placement.py --limit 20 --budget 60 --gen-budget 2
"""

from __future__ import annotations

import argparse
import collections
import csv
import difflib
import glob
import hashlib
import json
import random
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from callbot.config import Settings  # noqa: E402
from callbot.postcall import comprehend as C  # noqa: E402
from callbot.core.comprehend import Comprehender  # noqa: E402
from callbot.postcall.corpus import load_corpus  # noqa: E402
from callbot.postcall.inventory import Inventory  # noqa: E402
from callbot.postcall.policy import applies  # noqa: E402
from callbot.core.record import OutcomeReading, PlacementReading, VisitRecord  # noqa: E402
from callbot.core.tree import DebriefTree  # noqa: E402
from callbot.llm.factory import build_llm_from_settings  # noqa: E402

OUT = ROOT / "training_data" / "m6_placement"
MODEL = "m6_placement"
PATHWAY = "inlexzo_os"
MAIN_CACHE = ROOT / ".debrief_cache" / "readings.gpt-5.4-mini.jsonl"     # read only
TEACHER = "teacher_gpt-5.4-mini"
PAT = re.compile(r"patient|candidate|\bcase|started|scheduled|insertion|on inlexzo|identified|another one|second one|"
                 r"first one|next one|\b\d+(st|nd|rd|th)\b|bcg|on hold|maintenance|opportunit", re.I)
MID_NODES = ("pipeline_next_status", "pipeline_barriers", "blocker_step", "other_patients", "current_patient_status",
             "addl_patient_bcg_status", "addl_patient_barrier", "insertion_scheduled", "no_identifiers",
             "maintenance_clarify", "future_barrier", "access_blocker", "other_hcps_status", "decision_status",
             "bcg_status_confirm", "insertion_timing_site", "no_candidate_barrier", "closing_insights", "challenge_sweep")
EVENT_NODES = {"ae_reported", "no_identifiers", "pqc_reported", "blocker_step", "ae_education_clarify",
               "truncated_clarify", "presence_repeat", "pause"}


def norm(x: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"(Doctor|Dr\.?)\s*[A-Z][a-z]+", "Doctor X", x or "")).strip().lower()


# --------------------------------------------------------------------------------------------------------------------
# The teacher
# --------------------------------------------------------------------------------------------------------------------
class Teacher(Comprehender):
    """Production Comprehender; readings the production cache already holds (same prompt, same model) are free. Fresh
    calls stop at the budget; a call over budget or a failed call marks the item, which is then dropped."""

    def __init__(self, llm, tree, budget: int) -> None:
        super().__init__(llm, tree, cache_path=str(OUT / ".cache" / "readings.jsonl"))
        self.budget, self.fresh, self.failed, self.reused = budget, 0, 0, 0
        self._tl = threading.local()
        self._blk = threading.Lock()
        own = set(self._cache)
        if MAIN_CACHE.exists():
            for line in MAIN_CACHE.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                    self._cache.setdefault(row["k"], row["v"])
                except Exception:
                    continue
        self._own = own

    def begin(self):
        self._tl.bad = False

    def bad(self) -> bool:
        return getattr(self._tl, "bad", False)

    def _call_model(self, key, system, user, model, llm):
        with self._blk:
            if self.fresh >= self.budget:
                self._tl.bad = True
                return model()
            self.fresh += 1
        n0 = C.FAILURES["n"]
        out = super()._call_model(key, system, user, model, llm)
        with self._lock:
            ok = key in self._cache
        if not ok:
            with self._blk:
                self.failed += 1
            self._tl.bad = True
        return out

    def key(self, system, user, model) -> str:
        return hashlib.sha1((model.__name__ + "\n" + system + "\n" + user).encode("utf-8")).hexdigest()

    def read_item(self, question: str, reply: str, known: str, extra_looks: bool) -> Optional[dict]:
        """raw first pass, final (production) placement, and the second looks - None when any call failed / over budget."""
        self.begin()
        user = (f"Already recorded: {known}\n" if known else "") + self._exchange(question, reply)
        k = self.key(self._placement_system, user, PlacementReading)
        was_cached = k in self._cache
        raw = self._call(self._placement_system, user, PlacementReading)
        final = self.placement(question, reply, known)
        raw_phases = {c.phase for c in raw.cases}
        elig = speaks = None
        # production asks a second look only when B / U was placed; on hard sources (extra_looks) it is also asked where
        # the answer is informative: a patient not on treatment, or a possible / no patient flag
        pending = bool(raw_phases - {"M", "D"}) or bool(set(raw.flags) & {"prospects", "no_current_patients", "rep_unsure"})
        if "B" in raw_phases or (extra_looks and pending):
            elig = self._eligibility_established(reply)
        after_b = {("U" if (c.phase == "B" and elig is False) else c.phase) for c in raw.cases}
        if "U" in after_b or (extra_looks and pending):
            speaks = self._speaks_of_a_patient(reply)
        if self.bad():
            return None
        if was_cached and k not in self._own:
            with self._blk:
                self.reused += 1
        return {"raw": raw.model_dump(), "final": final.model_dump(), "eligibility_established": elig,
                "speaks_of_a_patient": speaks}


# --------------------------------------------------------------------------------------------------------------------
# Span alignment
# --------------------------------------------------------------------------------------------------------------------
_TOK = re.compile(r"[A-Za-z0-9]+")


def _tokens(text: str):
    return [(m.group().lower(), m.start(), m.end()) for m in _TOK.finditer(text or "")]


def align(words: str, reply: str, used: list[tuple[int, int]], exact_only: bool = False) -> Optional[tuple[int, int]]:
    """Character span of `words` in `reply`: exact token sequence first (first occurrence not already used), then, unless
    exact_only, the best fuzzy token window (ratio >= 0.6)."""
    q = [t for t, _s, _e in _tokens(words)]
    r = _tokens(reply)
    if not q or not r:
        return None
    rt = [t for t, _s, _e in r]
    free = lambda s, e: not any(s < ue and us < e for us, ue in used)  # noqa: E731
    for i in range(len(rt) - len(q) + 1):
        if rt[i:i + len(q)] == q and free(r[i][1], r[i + len(q) - 1][2]):
            return r[i][1], r[i + len(q) - 1][2]
    if exact_only:
        return None
    best, span = 0.0, None
    for n in range(max(1, len(q) - 2), len(q) + 3):
        for i in range(0, len(rt) - n + 1):
            ratio = difflib.SequenceMatcher(None, q, rt[i:i + n]).ratio()
            if ratio > best and free(r[i][1], r[i + n - 1][2]):
                best, span = ratio, (r[i][1], r[i + n - 1][2])
    return span if best >= 0.6 else None


# --------------------------------------------------------------------------------------------------------------------
# Rule expectations (never labels: compared with the teacher, disagreements to review.csv)
# --------------------------------------------------------------------------------------------------------------------
def check(exp: dict, final: dict) -> list[str]:
    phases = {c["phase"] for c in final["cases"]}
    flags = set(final["flags"])
    why = []
    for p in exp.get("need_phases", []):
        if p not in phases:
            why.append(f"expected a {p} patient")
    for p in exp.get("no_phases", []):
        if p in phases:
            why.append(f"placed a {p} patient")
    for f in exp.get("need_flags", []):
        if f not in flags:
            why.append(f"expected flag {f}")
    for f in exp.get("no_flags", []):
        if f in flags:
            why.append(f"unexpected flag {f}")
    if exp.get("no_cases") and final["cases"]:
        why.append("expected no patient case")
    for c in ("identified", "started"):
        if exp.get(c) == "null" and final[c] is not None:
            why.append(f"{c} count should be none")
        if exp.get(c) == "set" and final[c] is None:
            why.append(f"{c} count expected")
    if exp.get("retracted") and not final.get("count_retracted"):
        why.append("expected count_retracted")
    if "branch" in exp:
        present = phases | flags
        if not applies(exp["branch"][1], present):
            why.append(f"script went to branch '{exp['branch'][0]}' {exp['branch'][1]} but placement gives {sorted(present)}")
    return why


TRAP_RULES = [   # the domain review's known traps, applied to any reply that matches
    (re.compile(r"in mind,? but (they are|they're) not ready", re.I),
     {"no_phases": ["B", "C", "M"], "need_flags": ["prospects"]}, "domain review: 'in mind but not ready' is prospects, not B"),
    (re.compile(r"\b(2|two|3|three|4|four)\s+(inlexzo|inlexo|active)\s+patients", re.I),
     {"need_phases": ["M"], "started": "set"}, "domain review: N patients on INLEXZO is started N, M"),
    (re.compile(r"\bif (one|a patient|someone|a candidate) comes up|even when one comes up", re.I),
     {"no_flags": ["prospects"]}, "tree flag: a hypothetical 'if one comes up' is not prospects"),
]


def trap_expect(reply: str) -> tuple[dict, str]:
    exp, why = {}, []
    for rx, e, w in TRAP_RULES:
        if rx.search(reply):
            for k, v in e.items():
                exp[k] = (exp.get(k, []) + v) if isinstance(v, list) else v
            why.append(w)
    if exp.get("started") == "set" and re.search(r"identified", reply, re.I) is None:
        exp["identified"] = "null"
    return exp, "; ".join(why)


# --------------------------------------------------------------------------------------------------------------------
# Sources
# --------------------------------------------------------------------------------------------------------------------
def script_split(s) -> str:
    if s.split == "dev":
        return "test"
    return "val" if int(s.id) % 10 == 1 else "train"


def branch_rule(tree, ids: list[Optional[str]], i: int):
    """The branch the domain's script walked after the opener: the first branch-opening node that follows it."""
    first_of = {}
    for b in tree.branches:
        walk = [n.id for top in b.nodes for n in top.walk()]
        if walk:
            first_of.setdefault(walk[0], (b.id, b.applies))
    for n in ids[i + 1:]:
        if n in EVENT_NODES or n is None:
            continue
        return first_of.get(n)
    return None


def collect_scripts(tree, inv, limit: int):
    scripts = load_corpus()
    openers, mids = [], []
    for s in scripts:
        ids = [(inv.match(t.ai) or (None,))[0] for t in s.turns]
        if "opener_broad" not in ids:
            continue
        i = ids.index("opener_broad")
        t = s.turns[i]
        exp, why = trap_expect(t.user)
        br = branch_rule(tree, ids, i)
        if br:
            exp["branch"] = [br[0], br[1]]
        openers.append({"source": "script_opener", "source_id": f"script-{s.id}", "call": f"script-{s.id}",
                        "split": script_split(s), "question": t.ai, "reply": t.user, "known_from": "opener",
                        "exp": exp, "exp_why": "; ".join(x for x in [why, "script branch" if br else ""] if x),
                        "node": "opener_broad"})
        for j in range(i + 1, len(ids)):
            tj = s.turns[j]
            if ids[j] in MID_NODES and PAT.search(tj.user or ""):
                e2, w2 = trap_expect(tj.user)
                mids.append({"source": "script_midcall", "source_id": f"script-{s.id}-t{j}", "call": f"script-{s.id}",
                             "split": script_split(s), "question": tj.ai, "reply": tj.user, "known_from": f"script-{s.id}",
                             "exp": e2, "exp_why": w2, "node": ids[j]})
    return openers, mids


def dedup_by_template(items, per_split_variants: dict, key=lambda it: norm(it["reply"])):
    """Keep a few name variants per template; drop templates of train/val that also occur in a stricter split
    (test > val > train) so the held-out numbers are not inflated by near-identical scripted replies."""
    order = {"test": 0, "val": 1, "train": 2}
    seen_in = collections.defaultdict(set)
    for it in items:
        seen_in[key(it)].add(it["split"])
    kept, dropped, counts = [], 0, collections.Counter()
    for it in sorted(items, key=lambda x: (order[x["split"]], x["source_id"])):
        k = key(it)
        strict = min(order[s] for s in seen_in[k])
        if order[it["split"]] > strict:
            dropped += 1
            continue
        if counts[(it["split"], k)] >= per_split_variants[it["split"]]:
            continue
        counts[(it["split"], k)] += 1
        kept.append(it)
    return kept, dropped


def collect_live(limit: int):
    out = []
    for f in "abcd":
        data = json.loads((ROOT / "training_data" / "_sources" / f"live_dev_{f}.json").read_text(encoding="utf-8"))
        split = "test" if f == "d" else "train"
        for ci, call in enumerate(data["calls"]):
            cid = f"live_{f}-{ci}"
            lines = call["lines"]
            seen_opener = False
            for li, ln in enumerate(lines):
                rep, node = ln.get("rep") or "", ln.get("node")
                if node == "opener_broad":
                    seen_opener = True
                    e, w = trap_expect(rep)
                    out.append({"source": "live_dev", "source_id": f"{cid}-l{li}", "call": cid, "split": split,
                                "question": ln.get("bot", ""), "reply": rep, "known_from": "opener", "exp": e,
                                "exp_why": w, "node": node})
                elif seen_opener and PAT.search(rep) and node not in ("close",):
                    e, w = trap_expect(rep)
                    out.append({"source": "live_dev", "source_id": f"{cid}-l{li}", "call": cid, "split": split,
                                "question": ln.get("bot", ""), "reply": rep, "known_from": cid, "exp": e,
                                "exp_why": w, "node": node})
    return out


def collect_reviews():
    out = []
    for f in sorted(glob.glob(str(ROOT.parent / "feedbacks" / "**" / "*.json"), recursive=True)):
        data = json.loads(Path(f).read_text(encoding="utf-8"))
        turns = [e for e in data.get("events", []) if e.get("type") == "turn"]
        cid = "review-" + Path(f).stem
        opener_done = False
        for i in range(1, len(turns)):
            q, rep = turns[i - 1].get("bot") or "", turns[i].get("rep") or ""
            qnode = ((turns[i - 1].get("raw") or {}).get("debrief") or {}).get("node")
            if not rep.strip():
                continue
            at_opener = qnode == "opener_broad" or (not opener_done and len(rep.split()) >= 8 and PAT.search(rep))
            if not (at_opener or (opener_done and PAT.search(rep))):
                continue
            e, w = trap_expect(rep)
            out.append({"source": "domain_review", "source_id": f"{cid}-t{i}", "call": cid, "split": "test",
                        "question": q, "reply": rep, "known_from": "opener" if at_opener and not opener_done else cid,
                        "exp": e, "exp_why": w, "node": qnode or ""})
            if at_opener and len(rep.split()) >= 5:
                opener_done = True
    return out


# --------------------------------------------------------------------------------------------------------------------
# Generated traps (gpt-5.4 writes the replies; the TEACHER labels them; the category is only an expectation)
# --------------------------------------------------------------------------------------------------------------------
class GenItem(BaseModel):
    known: str = ""
    reply: str = ""


class GenBatch(BaseModel):
    items: list[GenItem] = Field(default_factory=list)


OPENER_Q = "What came up around treatment paradigm, practical barriers, and current or upcoming INLEXZO patient opportunities for this HCP?"
CATEGORIES = {
    "prospects_not_ready": ("opener", "The doctor has possible or future patients in mind but NOBODY specific and nobody confirmed BCG-unresponsive: 'one or two in mind but not ready yet', 'a few still on BCG who may fail', 'may have one later'.",
                            {"no_phases": ["B", "C", "M", "D"], "need_flags": ["prospects"]}),
    "on_inlexzo_count": ("opener", "The doctor has N patients ALREADY ON INLEXZO (active, on treatment); maybe one is on hold or paused for a side effect / AE-type concern and resumed or not; the rep never says 'identified'.",
                         {"need_phases": ["M"], "started": "set", "identified": "null", "no_phases": ["B"]}),
    "hypothetical": ("opener", "The doctor has NO patient now; he would consider INLEXZO IF or WHEN a BCG-unresponsive patient comes up. Purely hypothetical.",
                     {"no_cases": True, "no_flags": ["prospects"]}),
    "eligible_undecided": ("opener", "One or two patients who ARE BCG-unresponsive / failed BCG / post BCG failure; the doctor has NOT decided yet or is waiting on access / coverage before deciding.",
                           {"need_phases": ["B"], "no_phases": ["M"]}),
    "decided_execution": ("opener", "The doctor HAS decided to go ahead with INLEXZO for a patient; the case is in execution: scheduling the insertion, prior authorization pending, staff training before first insertion.",
                          {"need_phases": ["C"]}),
    "discontinued": ("opener", "A patient who was on INLEXZO has STOPPED / discontinued it (side effects, progression, went to cystectomy); maybe other patients continue.",
                     {"need_phases": ["D"]}),
    "identified_started": ("opener", "The rep states counts plainly: 'X identified, Y already started', maybe the next one being scheduled; sometimes self-corrects a count ('3 - actually 4 identified').",
                           {"identified": "set", "started": "set"}),
    "summed_not_stated": ("opener", "The rep describes patients one by one ('one started in June, another one started last week, and a third is being scheduled') WITHOUT ever stating a total count.",
                          {"identified": "null"}),
    "evaluating_additional": ("opener", "One patient is on INLEXZO, AND one specific additional patient is being evaluated whose BCG status is not established yet.",
                              {"need_phases": ["M", "U"]}),
    "rep_unsure": ("opener", "The REP says they do not know of any opportunities / are not sure whether the doctor has patients (the rep's own knowledge is limited).",
                   {"need_flags": ["rep_unsure"], "no_phases": ["B", "C", "M"]}),
    "maintenance_words": ("opener", "The reply contains the exact words 'maintenance phase' (a patient in a maintenance phase on INLEXZO, or talk of BCG maintenance phase); vary what is meant.",
                          {"need_flags": ["maintenance_phase"]}),
    "no_current": ("opener", "The doctor has no current or upcoming patient opportunity for INLEXZO; they only reviewed the product.",
                   {"no_cases": True, "need_flags": ["no_current_patients"]}),
    "other_physician": ("opener", "The doctor visited has NO patients of his own, but the rep mentions that a PARTNER or another physician in the group has patients on INLEXZO or being scheduled.",
                        {"no_phases": ["M", "C"]}),
    "asr_noisy": ("opener", "Any mix of patient situations, dictated sloppily: lower case, no punctuation, fillers (um, like, you know), a misheard word (inlexo, in lexo, bcg unresponsive), a false start.",
                  {}),
    "midcall_update": ("mid", "A mid-call remark that UPDATES a patient already on record ('the second one is now scheduled', 'the one on hold restarted', 'the patient being evaluated turned out BCG-unresponsive', 'the third one went to cystectomy instead'). `known` summarises the patients on record in the engine's style, e.g. '3 identified, 1 started; the additional patient being evaluated'.",
                       {}),
    "midcall_new_patient": ("mid", "A mid-call remark that brings up a NEW patient not on record, who has just failed BCG / is BCG-unresponsive and the doctor is considering INLEXZO. `known` summarises the patients already on record, e.g. '2 identified, 1 started'.",
                            {"need_phases": ["B"]}),
    "count_correction": ("mid", "The rep corrects an earlier count with a new number ('sorry, it's five identified, not four', 'actually two have started, not one'). `known` holds the earlier counts, e.g. '4 identified, 1 started'.",
                         {}),
    "count_retracted": ("mid", "The rep says an earlier count was WRONG but gives NO new number ('scratch the count I gave, I'm not sure how many it is'). `known` holds the earlier counts, e.g. '4 identified, 1 started'.",
                        {"retracted": True, "identified": "null"}),
}
MID_QUESTIONS = ["Anything else come up on those patients?", "Do they have any INLEXZO insertion procedure scheduled right now?",
                 "What changed since the earlier count?", "Did anything else come up about support or next steps?",
                 "What is the specific access or approval blocker right now?"]
STYLES = ["terse, 1 sentence", "rambling, 3-4 sentences with barrier talk mixed in", "spoken, with fillers and a self-correction",
          "lower case, no punctuation, like speech-to-text", "clipped field-rep shorthand", "polite and complete"]


def generate(cats: dict, calls_per_cat: int, per_call: int, threads: int, gen_budget: int, cache: Path):
    store = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
    large = build_llm_from_settings(Settings(), "large")
    jobs = [(c, k) for c in cats for k in range(calls_per_cat)]
    used = {"calls": 0, "failed": 0}
    lock = threading.Lock()

    def one(job):
        cat, k = job
        key = f"{cat}/{k}/{per_call}"
        if key in store:
            return key, store[key]
        with lock:
            if used["calls"] >= gen_budget:
                return key, None
            used["calls"] += 1
        where, what, _exp = cats[cat]
        style = STYLES[k % len(STYLES)]
        system = ("You write realistic spoken replies of a pharmaceutical sales rep dictating notes about a urologist visit to a "
                  "voice assistant. Product: INLEXZO, an intravesical system for bladder cancer after BCG failure (BCG-unresponsive), "
                  "inserted in the office or an ASC. Never name or identify a patient. Vary doctor names, numbers and wording. "
                  "Return JSON {\"items\": [{\"known\": \"...\", \"reply\": \"...\"}]}.")
        q = OPENER_Q if where == "opener" else MID_QUESTIONS[k % len(MID_QUESTIONS)]
        user = (f"The assistant asked: \"{q}\"\nWrite {per_call} DIFFERENT replies. Situation: {what}\nStyle: {style}.\n"
                + ("`known` must be \"\" for every item." if where == "opener" else
                   "Give each item its own `known` (the patients already on record, short, in the engine's style)."))
        try:
            got = large.complete(system=system, messages=[{"role": "user", "content": user}], response_model=GenBatch)
            if isinstance(got, dict):
                got = GenBatch(**got)
            rows = [{"q": q, "known": (i.known if where == "mid" else ""), "reply": i.reply.strip()} for i in got.items if i.reply.strip()]
        except Exception:
            with lock:
                used["failed"] += 1
            return key, None
        return key, rows[:per_call]

    with ThreadPoolExecutor(threads) as pool:
        for key, rows in pool.map(one, jobs):
            if rows is not None:
                store[key] = rows
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(store, ensure_ascii=False, indent=0), encoding="utf-8")
    items = []
    for key, rows in store.items():
        cat, k, per = key.split("/")
        if cat not in cats or int(k) >= calls_per_cat:
            continue
        for n, r in enumerate(rows):
            items.append({"source": "generated", "source_id": f"gen-{cat}-{k}-{n}", "call": f"gen-{cat}-{k}-{n}",
                          "split": "train", "question": r["q"], "reply": r["reply"], "known": r["known"],
                          "known_from": "given", "exp": cats[cat][2], "exp_why": f"generator category {cat}",
                          "node": "opener_broad" if cats[cat][0] == "opener" else "", "category": cat})
    return items, used


# --------------------------------------------------------------------------------------------------------------------
# Items per head
# --------------------------------------------------------------------------------------------------------------------
def emit(it: dict, got: dict, n: int) -> tuple[list[dict], list[str]]:
    reply, final = it["reply"], got["final"]
    inp = {"question": it["question"], "reply": reply, "known": it["known"], "pathway": PATHWAY}
    base = {"model": MODEL, "input": inp, "source": it["source"], "source_id": it["source_id"],
            "label_source": it.get("label_source", TEACHER), "split": it["split"]}
    notes, out = [], []
    used: list[tuple[int, int]] = []
    cases, spans = [], []
    for c in final["cases"]:
        # the words are in the reply (a patient mentioned now), or - mid-call - in `known` (an update to a patient on
        # record: 'the second one is now scheduled'); the span names its field
        sp, field = align(c.get("who", ""), reply, used), "reply"
        if not sp and it["known"]:
            sp, field = align(c.get("who", ""), it["known"], []), "known"
        case = {"phase": c["phase"], "count": c.get("count"), "who": c.get("who", ""), "span": None}
        if sp:
            if field == "reply":
                used.append(sp)
            src = reply if field == "reply" else it["known"]
            case["span"] = len(spans)
            spans.append({"start": sp[0], "end": sp[1], "text": src[sp[0]:sp[1]], "type": f"patient_{c['phase']}", "field": field})
        else:
            notes.append(f"patient words '{c.get('who', '')}' not found in the reply or the record")
        cases.append(case)
    meta = {"node": it.get("node", ""), "teacher_raw": got["raw"], "category": it.get("category", "")}
    item = dict(base, id=f"{it['source_id']}#patients", head="patients", label=cases, meta=meta)
    if spans:
        item["spans"] = spans
    out.append(item)
    cspans = []
    for k in ("identified", "started"):
        if final[k] is not None:
            sp = align(final[f"{k}_quote"], reply, [], exact_only=True)
            if sp:
                cspans.append({"start": sp[0], "end": sp[1], "text": reply[sp[0]:sp[1]], "type": f"{k}_count", "field": "reply"})
    item = dict(base, id=f"{it['source_id']}#counts", head="counts",
                label={"identified": final["identified"], "started": final["started"],
                       "count_retracted": bool(final.get("count_retracted"))})
    if cspans:
        item["spans"] = cspans
    out.append(item)
    out.append(dict(base, id=f"{it['source_id']}#flags", head="flags", label=sorted(final["flags"])))
    for head in ("eligibility_established", "speaks_of_a_patient"):
        if got[head] is not None:
            out.append(dict(base, id=f"{it['source_id']}#{head}", head=head, input={"reply": reply}, label=got[head]))
    return out, notes


def label_key(final: dict) -> str:
    return "|".join(sorted(f"{c['phase']}" for c in final["cases"])) or "-"


# --------------------------------------------------------------------------------------------------------------------
def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="cap on items per source (quick run)")
    ap.add_argument("--budget", type=int, default=2900, help="fresh teacher calls")
    ap.add_argument("--gen-budget", type=int, default=100, help="gpt-5.4 generation calls")
    ap.add_argument("--gen-calls-per-cat", type=int, default=4)
    ap.add_argument("--gen-per-call", type=int, default=8)
    ap.add_argument("--mid-cap", type=int, default=420, help="unique mid-call script items")
    ap.add_argument("--threads", type=int, default=4)
    args = ap.parse_args()
    random.seed(7)
    OUT.mkdir(parents=True, exist_ok=True)
    tree, inv = DebriefTree.load(), Inventory.load()
    teacher = Teacher(build_llm_from_settings(Settings(), "classifier"), tree, args.budget)
    (OUT / "label_sets.json").write_text(json.dumps({"pathway": PATHWAY, "phases": tree.case_phases(),
                                                     "flags": tree.flags}, indent=1, ensure_ascii=False), encoding="utf-8")

    openers, mids = collect_scripts(tree, inv, args.limit)
    openers, drop_o = dedup_by_template(openers, {"train": 2, "val": 1, "test": 1})
    live = collect_live(args.limit)
    reviews = collect_reviews()
    gen, gen_used = generate(CATEGORIES, args.gen_calls_per_cat, args.gen_per_call, args.threads, args.gen_budget,
                             OUT / ".cache" / "generated.json")
    if args.limit:
        openers = random.sample(openers, min(args.limit, len(openers)))
        live, reviews, gen = live[:args.limit], reviews[:args.limit], random.sample(gen, min(args.limit, len(gen)))

    results: dict[str, dict] = {}          # source_id -> teacher reading
    call_known: dict[str, str] = {}        # call -> the record summary after its opener was placed

    def run(items, extra_looks):
        def one(it):
            if it["known_from"] == "opener":
                it["known"] = ""
            elif it["known_from"] != "given":
                it["known"] = call_known.get(it["known_from"], "")
            return it, teacher.read_item(it["question"], it["reply"], it["known"], extra_looks)
        with ThreadPoolExecutor(args.threads) as pool:
            for it, got in pool.map(one, items):
                if got is not None:
                    results[it["source_id"]] = got
                    if it["known_from"] == "opener":
                        rec = VisitRecord()
                        rec.place(PlacementReading(**got["final"]), tree.flags, merge=False)
                        call_known[it["call"]] = rec.summary()
        print(f"  labelled {sum(1 for i in items if i['source_id'] in results)}/{len(items)}; fresh calls so far {teacher.fresh}, "
              f"reused from production cache {teacher.reused}, failed {teacher.failed}", flush=True)

    print(f"reviews {len(reviews)}, live {len(live)}, openers {len(openers)} (dropped {drop_o} duplicate templates), generated {len(gen)}")
    run([i for i in reviews if i["known_from"] == "opener"], True)
    run([i for i in reviews if i["known_from"] != "opener"], True)
    run([i for i in live if i["known_from"] == "opener"], True)
    run([i for i in live if i["known_from"] != "opener"], True)
    run(openers, False)
    # opener known-summary for every script call: its own opener, or the template's labelled variant
    tmpl_known = {}
    for it in openers:
        if it["call"] in call_known:
            tmpl_known[norm(it["reply"])] = call_known[it["call"]]
    scripts_all = {f"script-{s.id}": s for s in load_corpus()}
    for call, s in scripts_all.items():
        if call not in call_known:
            ids = [(inv.match(t.ai) or (None,))[0] for t in s.turns]
            if "opener_broad" in ids:
                k = norm(s.turns[ids.index("opener_broad")].user)
                if k in tmpl_known:
                    call_known[call] = tmpl_known[k]
    run(gen, True)
    for it in mids:
        it["known"] = call_known.get(it["known_from"], "")
    mids = [m for m in mids if m["known_from"] in call_known]
    mids, drop_m = dedup_by_template(mids, {"train": 1, "val": 1, "test": 1},
                                     key=lambda it: norm(it["reply"]) + "||" + it["known"])
    by_node = collections.defaultdict(list)
    for m in mids:
        by_node[m["node"]].append(m)
    for v in by_node.values():
        random.shuffle(v)
    picked = []
    cap = args.limit or args.mid_cap
    while len(picked) < cap and any(by_node.values()):
        for n in list(by_node):
            if by_node[n] and len(picked) < cap:
                picked.append(by_node[n].pop())
    print(f"mid-call script items {len(picked)} (dropped {drop_m} duplicate templates)")
    run(picked, False)

    # ---- write ----
    all_items = reviews + live + openers + gen + picked
    rows, review_rows = collections.defaultdict(list), []
    stats = {"per_split_head_label": collections.Counter(), "per_source": collections.Counter(),
             "per_label_source": collections.Counter(), "rare": collections.Counter()}
    span_miss = 0
    for it in all_items:
        got = results.get(it["source_id"])
        if got is None:
            continue
        lines, notes = emit(it, got, 0)
        span_miss += len(notes)
        final = got["final"]
        why = check(it.get("exp") or {}, final)
        if why or notes:
            review_rows.append({"id": it["source_id"], "split": it["split"], "source": it["source"],
                                "question": it["question"][:120], "known": it["known"], "reply": it["reply"],
                                "rule_label": json.dumps(it.get("exp") or {}), "teacher_label": json.dumps(
                                    {k: final[k] for k in ("cases", "flags", "identified", "started", "count_retracted")}),
                                "why": "; ".join(why + notes) + (f" [{it['exp_why']}]" if it.get("exp_why") else "")})
            for ln in lines:
                ln.setdefault("meta", {})["rule_disagrees"] = why if why else []
        for ln in lines:
            rows[ln["split"]].append(ln)
            lab = ln["label"]
            if ln["head"] == "patients":
                lab = label_key(final)
            elif ln["head"] == "counts":
                lab = "+".join(k for k in ("identified", "started") if lab[k] is not None) or ("retracted" if lab["count_retracted"] else "none")
            elif ln["head"] == "flags":
                lab = "|".join(lab) or "-"
            stats["per_split_head_label"][f"{ln['split']}|{ln['head']}|{lab}"] += 1
        stats["per_source"][f"{it['source']}|{it['split']}"] += 1
        stats["per_label_source"][it.get("label_source", TEACHER)] += 1
        phases = {c["phase"] for c in final["cases"]}
        for p in phases & {"D", "U", "C"}:
            stats["rare"][f"phase_{p}|{it['split']}"] += 1
        for f in final["flags"]:
            if f in ("rep_unsure", "maintenance_phase"):
                stats["rare"][f"flag_{f}|{it['split']}"] += 1
        if final.get("count_retracted"):
            stats["rare"][f"count_retracted|{it['split']}"] += 1
        if got["raw"] != final:
            stats["rare"][f"second_look_changed_placement|{it['split']}"] += 1
    for split in ("train", "val", "test"):
        with (OUT / f"{split}.jsonl").open("w", encoding="utf-8") as fh:
            for ln in rows[split]:
                fh.write(json.dumps(ln, ensure_ascii=False) + "\n")
    with (OUT / "review.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["id", "split", "source", "question", "known", "reply", "rule_label", "teacher_label", "why"])
        w.writeheader()
        w.writerows(review_rows)
    summary = {k: dict(sorted(v.items())) for k, v in stats.items()}
    summary.update({"items_per_split": {s: len(v) for s, v in rows.items()},
                    "replies_labelled": len(results), "teacher_calls_fresh": teacher.fresh,
                    "teacher_readings_reused_from_production_cache": teacher.reused,
                    "teacher_calls_failed": teacher.failed, "failures_global": dict(C.FAILURES),
                    "generation_calls": gen_used, "review_rows": len(review_rows), "patient_spans_not_aligned": span_miss,
                    "dropped_duplicate_templates": {"openers": drop_o, "midcall": drop_m}})
    (OUT / "stats.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k: summary[k] for k in ("items_per_split", "replies_labelled", "teacher_calls_fresh",
                                              "teacher_readings_reused_from_production_cache", "teacher_calls_failed",
                                              "generation_calls", "review_rows", "patient_spans_not_aligned")}, indent=1))
    print(C.failure_report())


if __name__ == "__main__":
    main()
