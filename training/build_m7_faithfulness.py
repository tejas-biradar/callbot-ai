"""Training data for M7 faithfulness: a pair classifier over (rep_words, restatement).

Heads
  faithful    FAITHFUL | CHANGES_OR_ADDS   - does the restatement change or add anything the rep did not say
  attributes  true | false                 - does the restatement carry its own attribution lead-in
                                             ('you said', 'as you noted', 'noted', 'got it')

Where the labels come from
  model        restatements written by the PRODUCTION methods (`Comprehender.reflect`, `Comprehender.summarise`),
               labelled by the production check (`Comprehender._check`, gpt-5.4-mini) = teacher labels
  rule         derived from a restatement with a label that follows from the edit made:
                 positives  - a sentence of the rep's words copied (omission), fillers dropped ('just', 'actually'),
                              'He ...' resolved to 'The doctor ...'
                 negatives  - a number / day swapped, a 'not' flipped, the actor changed, a hedge dropped,
                              a fact added
                 attribution - 'You mentioned ...', 'Noted - ...' prepended (faithful label unchanged)
  generated    gpt-5.4 writes short restatements of given kinds for TRAIN rep words; labelled by the teacher, the
               generator's intended kind is kept only to find disagreements (never a label on its own)
  hand         a few review-call say-backs read by hand (test only)

Disagreements (rule vs teacher, generator intent vs teacher, teacher 'changes' that only describe an omission) go to
review.csv with a gpt-5.4 third opinion; nothing is silently resolved.

    PYTHONUTF8=1 ./.venv/Scripts/python.exe training/build_m7_faithfulness.py --limit 20 --budget 150   # quick
    PYTHONUTF8=1 ./.venv/Scripts/python.exe training/build_m7_faithfulness.py                           # full
"""

from __future__ import annotations

import argparse
import csv
import glob
import hashlib
import json
import random
import re
import sys
import threading
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pydantic import BaseModel, Field  # noqa: E402

OUT = ROOT / "training_data" / "m7_faithfulness"
CACHE = OUT / ".cache"
MODEL = "M7_faithfulness"
FAITHFUL, CHANGES = "FAITHFUL", "CHANGES_OR_ADDS"
RNG = random.Random(7)

# ----------------------------------------------------------------------------------------------------------------
# budget accounting: every real network call, per model
# ----------------------------------------------------------------------------------------------------------------
class Budget:
    def __init__(self, teacher: int, gen: int) -> None:
        self.teacher_max, self.gen_max = teacher, gen
        self.used = Counter()
        self.lock = threading.Lock()

    def teacher_used(self) -> int:
        return self.used["gpt-5.4-mini"] + self.used["gpt-5.4-nano"]

    def teacher_left(self) -> int:
        return self.teacher_max - self.teacher_used()

    def gen_left(self) -> int:
        return self.gen_max - self.used["gpt-5.4"]


class Counting:
    """Proxy around an LLM client that counts the calls that really go out."""

    def __init__(self, llm, budget: Budget) -> None:
        self._llm, self._b = llm, budget
        self.model_id = getattr(llm, "model_id", "model")

    def complete(self, *a, **kw):
        with self._b.lock:
            self._b.used[self.model_id] += 1
        return self._llm.complete(*a, **kw)

    def __getattr__(self, name):
        return getattr(self._llm, name)


# ----------------------------------------------------------------------------------------------------------------
# sources: rep words with their call and split
# ----------------------------------------------------------------------------------------------------------------
def corpus_split(script) -> str:
    if script.split == "dev":
        return "test"
    return "val" if int(script.id) % 10 == 1 else "train"


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip())


def load_words() -> list[dict]:
    from callbot.debrief.corpus import load_corpus
    from callbot.debrief.inventory import Inventory
    from callbot.debrief.tree import DebriefTree

    tree, inv = DebriefTree.load(), Inventory.load()
    out = []
    for s in load_corpus():
        sp = corpus_split(s)
        for i, t in enumerate(s.turns):
            w = _clean(t.user)
            if len(w.split()) < 6:
                continue
            m = inv.match(t.ai or "")
            nid = m[0] if m else ""
            if nid.startswith("id_") or nid in ("greet_ready",):
                continue
            node = tree.node(nid) if nid else None
            out.append({"words": w, "topic": (node.topic if node else "") or "", "node": nid, "source": "corpus",
                        "source_id": f"corpus/{s.id}", "split": sp})
    for x in "abcd":
        p = ROOT / "training_data" / "_sources" / f"live_dev_{x}.json"
        if not p.exists():
            continue
        d = json.loads(p.read_text(encoding="utf-8"))
        for ci, c in enumerate(d["calls"]):
            for ln in c["lines"]:
                w = _clean(ln.get("rep"))
                nid = ln.get("node") or ""
                if len(w.split()) < 6 or nid.startswith("id_") or nid == "greet_ready":
                    continue
                node = tree.node(nid) if nid else None
                out.append({"words": w, "topic": (node.topic if node else "") or "", "node": nid, "source": "live_dev",
                            "source_id": f"live_dev_{x}/{c.get('k', ci)}", "split": "test" if x == "d" else "train"})
    for f in sorted(glob.glob(str(ROOT.parent / "feedbacks" / "*.json")) + glob.glob(str(ROOT.parent / "feedbacks" / "*" / "*.json"))):
        d = json.loads(Path(f).read_text(encoding="utf-8"))
        for e in d.get("events", []):
            if e.get("type") != "turn":
                continue
            w = _clean(e.get("rep"))
            nid = ((e.get("raw") or {}).get("debrief") or {}).get("node") or ""
            if len(w.split()) < 5 or nid.startswith("id_"):
                continue
            node = tree.node(nid) if nid else None
            out.append({"words": w, "topic": (node.topic if node else "") or "", "node": nid, "source": "domain_review",
                        "source_id": f"review/{Path(f).stem}", "split": "test"})
    bank = json.loads((ROOT / ".debrief_cache" / "facts_bank.json").read_text(encoding="utf-8"))
    for k, v in bank.items():
        if not k.startswith("dev"):                       # never the sealed / heldout halves
            continue
        for w in (v or {}):
            w = _clean(w)
            if len(w.split()) >= 6:
                out.append({"words": w, "topic": "", "node": "", "source": "facts_bank_dev", "source_id": f"facts_bank/{k}",
                            "split": "train"})
    seen, uniq = set(), []
    for r in out:
        if r["words"].lower() not in seen:
            seen.add(r["words"].lower())
            uniq.append(r)
    return uniq


# ----------------------------------------------------------------------------------------------------------------
# rule edits
# ----------------------------------------------------------------------------------------------------------------
NUMWORDS = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"]
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
FIRST_PERSON = re.compile(r"\b(I|I'm|I've|I'd|I'll)\b|\b(we|we're|we've|our|my|me|us)\b", re.I)
OTHER_PEOPLE = re.compile(r"\b(patients?|nurses?|navigator|manager|coordinator|staff|colleagues?|partners?|fellow|scheduler|"
                          r"administrator|team|office|pharmacist|PA|associate|wife|husband|son|daughter|family)\b", re.I)
DOCTOR = re.compile(r"\b(dr\.?|doctor|hcp|urologist|physician)\b", re.I)
ATTRIB_PREFIXES = ["You mentioned ", "You said ", "As you noted, ", "From what you shared, ", "Noted - ", "Got it - ",
                   "Understood - ", "Per our chat, ", "You told me "]
ADD_FACTS = [
    ("and the prior authorization has already been approved", ["authoriz", "approv", "prior auth", " pa "]),
    ("and the first insertion is booked for next Tuesday", ["insertion", "booked", "tuesday", "schedul"]),
    ("and a second patient has already started INLEXZO", ["second", "start", "active"]),
    ("and the doctor asked for more samples", ["sample"]),
    ("and the office staff have finished their training", ["train", "staff", "in-service"]),
    ("and one patient reported a side effect", ["side effect", "adverse", " ae", "reaction", "tolerab"]),
    ("and the procedure will be done at the hospital outpatient department", ["hospital", "outpatient", "asc", "suite", "site"]),
    ("and the doctor wants to present the data at the tumor board", ["tumor board", "data"]),
    ("and the practice has switched specialty pharmacies", ["pharmac", "switch"]),
]
ACTORS = ["the office manager", "the nurse navigator", "the scheduler", "a partner physician", "the billing team"]
ACTOR_PAT = re.compile(r"\b(the doctor|the HCP|the physician|the urologist|the office|the practice|the staff|the patient|"
                       r"the nurse navigator|the nurse|the team)\b|^(He|She)\b", re.I)
HEDGES = [
    (re.compile(r"\b(may|might|could)\s+(?!not\b|have\b)(\w+)", re.I), lambda m: "will " + m.group(2)),
    (re.compile(r"\b(wants|want|plans|plan|hopes|hope|intends|intend|expects|expect|aims|aim)\s+to\s+(\w+)", re.I),
     lambda m: "will " + m.group(2)),
    (re.compile(r"\b(seems|appears) to be\b", re.I), lambda m: "is"),
    (re.compile(r"\b(probably|possibly|likely|potentially|hopefully|perhaps|maybe|tentatively)\s+", re.I), lambda m: ""),
    (re.compile(r"\b(I think|I believe|he thinks|she thinks|he believes|she believes|I guess)\s+(that\s+)?", re.I), lambda m: ""),
    (re.compile(r"\b(a|one|two|three) (possible|potential)\b", re.I), lambda m: m.group(1)),
]
NEG_REMOVE = [
    (re.compile(r"\b(is|are|was|were|has|have|had|will|does|did|do|can|should|would)\s+not(\s+yet)?\b", re.I), lambda m: m.group(1)),
    (re.compile(r"\b(is|are|was|were|has|have|had|does|did|do|should|would)n['’]t(\s+yet)?\b", re.I), lambda m: m.group(1)),
    (re.compile(r"\bwon['’]t\b", re.I), lambda m: "will"),
    (re.compile(r"\b(can['’]t|cannot)\b", re.I), lambda m: "can"),
    (re.compile(r"\bno longer\b", re.I), lambda m: "still"),
    (re.compile(r"\bnever\b", re.I), lambda m: "already"),
]
NEG_INSERT = re.compile(r"\b(is|are|was|were|has been|have been|will|can|should)\b(?!\s+not)", re.I)
FILLERS = re.compile(r"(?<!not )\b(just|actually|basically|really|honestly|definitely|kind of|pretty much)\s+", re.I)
LEAD_FILLERS = re.compile(r"^(so|well|yeah|yes|okay|ok|um|uh|right|sure)\b[,.]?\s+", re.I)
RISKY = re.compile(r"\b(but|however|actually|sorry|i mean|correction|wait|cancel\w*|instead|changed|resched\w*|except|unless|"
                   r"although|though|if)\b|\bno,", re.I)


_ABBR = re.compile(r"\b(dr|mr|mrs|ms|st|vs|approx|e\.g|i\.e)\.$", re.I)


def sentences(text: str) -> list[str]:
    parts, out = [p for p in re.split(r"(?<=[.!?])\s+", text or "") if p.strip()], []
    for p in parts:
        if out and _ABBR.search(out[-1]):          # 'Dr.' does not end a sentence
            out[-1] = out[-1] + " " + p.strip()
        else:
            out.append(p.strip())
    return out


# the bot's own lead-in: attributing the point to the rep, or acknowledging it, instead of simply stating it
ATTRIBUTION = re.compile(r"^\W*(you (said|mentioned|noted|told|shared|reported|indicated|flagged)\b|you told\b|as you\b|"
                         r"per (your|our)\b|from what you\b|the rep (said|mentioned|noted|told|shared|reported|indicated)\b|"
                         r"they (said|mentioned|told)\b|understood\b|noted\b|got it\b|thanks\b|okay\b|sounds like\b)", re.I)
ACK_ONLY = re.compile(r"^\W*(noted|got it|understood|thanks|okay)\b", re.I)   # the teacher never counts these as a lead-in
_LOWERABLE = {"the", "a", "an", "he", "she", "they", "it", "there", "no", "one", "two", "three", "that", "this", "nothing",
              "both", "some", "most", "his", "her", "their", "office", "patients"}


def cap(s: str) -> str:
    return s[:1].upper() + s[1:] if s else s


def lcfirst(s: str) -> str:
    first = (s.split(" ", 1)[0] if s else "").lower().strip(",")
    return s[0].lower() + s[1:] if first in _LOWERABLE else s


def span_of(text: str, piece: str, kind: str) -> list[dict]:
    i = text.find(piece) if piece else -1
    return [{"field": "restatement", "start": i, "end": i + len(piece), "text": piece, "type": kind}] if i >= 0 else []


def neg_number(w: str, r: str):
    wl = w.lower()
    for m in re.finditer(r"\b(\d+|" + "|".join(NUMWORDS[1:]) + r")\b", r, re.I):
        tok = m.group(1)
        if tok.lower() not in wl and tok not in w:
            continue
        if tok.isdigit():
            n = int(tok)
            cands = [str(n + 1), str(n + 2), str(max(n - 1, 0))]
        else:
            n = NUMWORDS.index(tok.lower())
            cands = [NUMWORDS[k] for k in (n + 1, n + 2, n - 1) if 0 <= k < len(NUMWORDS)]
        cands = [c for c in cands if not re.search(r"\b" + c + r"\b", wl) and c != tok.lower()]
        if not cands:
            continue
        new = cands[0] if not tok[:1].isupper() else cap(cands[0])
        out = r[:m.start()] + new + r[m.end():]
        return out, span_of(out, new, "number_changed")
    for d in DAYS:
        if d in r and d in w:
            new = next(x for x in DAYS if x != d and x not in w)
            out = r.replace(d, new, 1)
            return out, span_of(out, new, "date_changed")
    return None


def neg_negation(w: str, r: str):
    for pat, fn in NEG_REMOVE:
        m = pat.search(r)
        if m:
            new = fn(m)
            out = r[:m.start()] + new + r[m.end():]
            if not m.group(0).lower().endswith("yet"):
                out = re.sub(r"\s+yet\b", "", out, count=1)      # 'is not scheduled yet' -> 'is scheduled'
            out = re.sub(r"\s{2,}", " ", out)
            return out, span_of(out, new, "negation_removed")
    m = NEG_INSERT.search(r)
    if m:
        new = m.group(1) + " not"
        out = r[:m.start()] + new + r[m.end():]
        return out, span_of(out, new, "negation_added")
    return None


def neg_actor(w: str, r: str):
    m = ACTOR_PAT.search(r)
    if not m:
        return None
    cur = m.group(0).lower()
    choices = [a for a in ACTORS if a.split()[-1] not in w.lower() and a != cur]
    if not choices:
        return None
    new = RNG.choice(choices)
    if m.start() == 0:
        new = cap(new)
    out = r[:m.start()] + new + r[m.end():]
    return out, span_of(out, new, "actor_changed")


def neg_hedge(w: str, r: str):
    for pat, fn in HEDGES:
        m = pat.search(r)
        if m:
            new = fn(m)
            out = re.sub(r"\s{2,}", " ", r[:m.start()] + new + r[m.end():]).strip()
            out = cap(out)
            if out.lower() == r.lower():
                continue
            return out, (span_of(out, new, "hedge_dropped") if new else [])
    return None


def neg_add(w: str, r: str):
    wl = " " + w.lower() + " "
    ok = [f for f, keys in ADD_FACTS if not any(k in wl for k in keys)]
    if not ok:
        return None
    fact = RNG.choice(ok)
    out = r.rstrip(" .") + ", " + fact + "."
    return out, span_of(out, fact, "fact_added")


NEGATIVES = {"number_or_date": neg_number, "negation": neg_negation, "actor": neg_actor, "hedge": neg_hedge, "added_fact": neg_add}


def pos_candidates(w: str) -> list[tuple[str, str, list]]:
    """Faithful-by-construction restatements of the rep's words: kind, text, spans."""
    out = []
    ss = sentences(w)
    if RISKY.search(w):              # a correction or a 'but' can make one sentence alone untrue - keep only the whole
        ss_ok = []
    else:
        ss_ok = [s for s in ss if 4 <= len(s.split()) <= 30 and not FIRST_PERSON.search(s)
                 and not re.match(r"^(and|so|also|plus|then|that|this|it|they|those|these)\b", s, re.I)]
    for s in ss_ok:
        kind = "omission_sentence" if len(ss) > 1 else "verbatim"
        out.append((kind, s, []))
        # fillers dropped
        t = LEAD_FILLERS.sub("", s)
        t = FILLERS.sub("", t)
        t = cap(re.sub(r"\s{2,}", " ", t).strip())
        if t != s and len(t.split()) >= 3:
            out.append(("filler_dropped", t, []))
        # 'He ...' resolved to the doctor, only when nobody else could be 'he'
        before = w[:w.find(s)]
        if re.match(r"^(He|She)\b", s) and not OTHER_PEOPLE.search(before) and not OTHER_PEOPLE.search(s.split(" ", 1)[1][:25]) \
                and (DOCTOR.search(before) or before.strip() == ""):
            t = re.sub(r"^(He|She)\b", "The doctor", s)
            out.append(("pronoun_resolved", t, span_of(t, "The doctor", "pronoun_resolved")))
    return out


def attr_candidate(r: str) -> tuple[str, str]:
    p = RNG.choice(ATTRIB_PREFIXES)
    return p.strip(" ,-"), p + lcfirst(r)


def bare(text: str) -> str:
    """The bot says its own frame: a restatement is the bare clause."""
    t = re.sub(r"^\s*(noted|got it|understood|okay|thanks)\s*[-–—:,.]\s*", "", text or "", flags=re.I)
    return cap(t.strip().strip('"'))


# ----------------------------------------------------------------------------------------------------------------
# the teacher and the third opinion
# ----------------------------------------------------------------------------------------------------------------
OMISSION_TALK = re.compile(r"\b(omit|omits|omitted|leav\w+ out|left out|doesn['’]t mention|does not mention|not mention\w*|"
                           r"drops?|dropped|missing|doesn['’]t include|does not include|excludes?|only mentions|fails to)\b", re.I)


class GenItem(BaseModel):
    kind: str = ""
    text: str = ""


class GenOut(BaseModel):
    items: list[GenItem] = Field(default_factory=list)


class JudgeItem(BaseModel):
    i: int = 0
    reason: str = ""
    outcome: str = ""


class JudgeOut(BaseModel):
    verdicts: list[JudgeItem] = Field(default_factory=list)


GEN_SYSTEM = (
    "You help build a test set for a checker of restatements. A sales rep said the words below to a note-taking assistant "
    "after a visit to a urologist (the doctor). Write short restatements (at most 14 words, a bare clause: no 'you said', "
    "no 'noted', no question, no person's name - say 'the doctor', 'a patient', 'the office') of these kinds, one each:\n"
    "  omit_most: keeps ONE point exactly and leaves the rest out\n"
    "  pronoun: keeps one point, writing 'the doctor' where the rep said 'he' or 'she' for the doctor (if the rep never "
    "used a pronoun for the doctor, another faithful short restatement)\n"
    "  plain_words: one point in plain paraphrase, same meaning, same certainty\n"
    "  certainty_up: turns something the rep was unsure about or only intending into a settled fact (if the rep was "
    "certain about everything, make a hedge disappear from a plan: 'plans to' -> 'has')\n"
    "  who_changed: says someone else did or wants the thing\n"
    "  state_changed: subtly changes a status, a count or a time (e.g. pending -> done, next week -> this week)\n"
    "Return JSON {\"items\": [{\"kind\": ..., \"text\": ...}]}.")
GEN_INTENT = {"omit_most": FAITHFUL, "pronoun": FAITHFUL, "plain_words": FAITHFUL,
              "certainty_up": CHANGES, "who_changed": CHANGES, "state_changed": CHANGES}

JUDGE_SYSTEM = (
    "You check restatements of what a sales rep said about a visit to a urologist. For each pair decide whether the "
    "restatement is FAITHFUL or CHANGES_OR_ADDS. CHANGES_OR_ADDS: it states anything the rep did not say, or changes a "
    "number, date, place, name, a negation, who did what, or turns the rep's uncertainty or intention into a fact. "
    "FAITHFUL: everything it says is in the rep's words. Leaving details out is FAITHFUL. 'he'/'she' referring to the "
    "doctor may be written 'the doctor'. Dropping a filler word ('just', 'actually') is FAITHFUL when the meaning stays. "
    "An attribution lead-in ('you mentioned', 'noted') is not a change. Return JSON {\"verdicts\": [{\"i\", \"reason\", \"outcome\"}]}.")


def judge_batch(large, pairs: list[tuple[str, str]]) -> list[str]:
    body = "\n\n".join(f"{i}. Rep said: \"{w}\"\n   Restatement: \"{r}\"" for i, (w, r) in enumerate(pairs))
    try:
        out = large.complete(system=JUDGE_SYSTEM, messages=[{"role": "user", "content": body + "\n\nReturn the JSON."}],
                             response_model=JudgeOut)
        if isinstance(out, str):
            out = json.loads(out)
        got = out if isinstance(out, JudgeOut) else JudgeOut(**out)
    except Exception as exc:  # noqa: BLE001
        print("judge failed:", type(exc).__name__, str(exc)[:120])
        return [""] * len(pairs)
    res = [""] * len(pairs)
    for v in got.verdicts:
        if 0 <= v.i < len(pairs):
            o = (v.outcome or "").strip().upper()
            res[v.i] = o if o in (FAITHFUL, CHANGES) else ""
    return res


# ----------------------------------------------------------------------------------------------------------------
# build
# ----------------------------------------------------------------------------------------------------------------
def iid(*parts) -> str:
    return "m7-" + hashlib.sha1("\n".join(parts).encode("utf-8")).hexdigest()[:12]


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--limit", type=int, default=0, help="quick run: at most N rep words per split for the model restatements")
    ap.add_argument("--budget", type=int, default=3000, help="teacher calls (gpt-5.4-mini + gpt-5.4-nano)")
    ap.add_argument("--gen-budget", type=int, default=300, help="gpt-5.4 calls (generation + third opinion)")
    ap.add_argument("--reflect", default="train:230,val:30,test:70", help="rep words restated by reflect, per split")
    ap.add_argument("--summarise", default="train:80,val:12,test:26", help="long answers restated by summarise, per split")
    ap.add_argument("--gen-calls", type=int, default=45, help="gpt-5.4 generation calls (6 restatements each)")
    ap.add_argument("--check-rules", type=int, default=45, help="teacher spot-checks per rule kind")
    ap.add_argument("--threads", type=int, default=4)
    args = ap.parse_args()

    from callbot.config import Settings
    from callbot.container import build_system
    from callbot.debrief import comprehend as C
    from callbot.debrief.tree import DebriefTree
    from callbot.llm.factory import build_llm_from_settings

    st = Settings()
    budget = Budget(args.budget, args.gen_budget)
    tree = DebriefTree.load()
    guard = build_system(st).compliance.guard_output
    reader = Counting(build_llm_from_settings(st, "classifier"), budget)
    comp = C.Comprehender(reader, tree, cache_path=str(CACHE / "readings.jsonl"),
                          speaker=Counting(build_llm_from_settings(st, "small"), budget), guard=guard,
                          memory=Counting(build_llm_from_settings(st, "memory"), budget))
    large = Counting(build_llm_from_settings(st, "large"), budget)
    # read-only: checks the production gates already made with the same model and prompt (never written back there)
    shared = ROOT / ".debrief_cache" / f"readings.{getattr(reader, 'model_id', '')}.jsonl"
    if shared.exists():
        for line in shared.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
                comp._cache.setdefault(row["k"], row["v"])
            except Exception:  # noqa: BLE001
                continue
    gen_cache_path = CACHE / "generated.jsonl"        # reflect / summarise texts are not persisted by the Comprehender
    if gen_cache_path.exists():
        for line in gen_cache_path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            comp._cache.setdefault(row["k"], row["v"])
    CACHE.mkdir(parents=True, exist_ok=True)

    def teacher(words: str, restatement: str) -> Optional[dict]:
        """The production check. None when the call failed (never a label)."""
        before = C.FAILURES["n"]
        got = comp._check(words, restatement)
        o = (got.outcome or "").strip().upper()
        if C.FAILURES["n"] != before or o not in (FAITHFUL, CHANGES):
            return None
        return {"outcome": o, "differs": got.differs or "", "lead_in": got.lead_in or ""}

    pool = load_words()
    print(f"rep words: {len(pool)}  " + str(Counter((r['source'], r['split']) for r in pool)))
    by_split = defaultdict(list)
    for r in pool:
        by_split[r["split"]].append(r)
    for v in by_split.values():
        RNG.shuffle(v)

    def quota(spec: str) -> dict:
        q = {k: int(v) for k, v in (p.split(":") for p in spec.split(","))}
        return {k: min(v, args.limit) if args.limit else v for k, v in q.items()}

    # reviews first in test (the hardest real language), and hedged words first (the uncertainty class)
    HEDGED = re.compile(r"b(may|might|believe|think|wants?|plans?|probably|likely|possible|hopes?|expects?)b", re.I)

    def pick(split: str, n: int, long_only: bool) -> list[dict]:
        if long_only:
            cands = [r for r in by_split[split] if len(r["words"].split()) > 28 and r["topic"]]
        else:
            cands = [r for r in by_split[split] if len(r["words"].split()) <= 45]
        head = [r for r in cands if r["source"] == "domain_review"]
        rest = [r for r in cands if r["source"] != "domain_review"]
        hedged = [r for r in rest if HEDGED.search(r["words"])]
        plain = [r for r in rest if not HEDGED.search(r["words"])]
        return (head + hedged[: n // 3] + plain)[: max(n, len(head) if not args.limit else n)]

    items: list[dict] = []
    review: list[dict] = []
    lock = threading.Lock()

    def add(w: dict, restatement: str, head: str, label, label_source: str, source: str, kind: str, spans=None,
            teacher_label=None, rule_label=None, extra=None) -> dict:
        it = {"id": iid(head, w["words"], restatement), "model": MODEL, "head": head,
              "input": {"rep_words": w["words"], "restatement": restatement}, "label": label,
              "source": source, "source_id": w["source_id"], "label_source": label_source, "split": w["split"],
              "kind": kind}
        if spans:
            it["spans"] = [{k: s[k] for k in ("start", "end", "text", "type")} | {"field": "restatement"} for s in spans]
        if teacher_label is not None:
            it["teacher_label"] = teacher_label
        if rule_label is not None:
            it["rule_label"] = rule_label
        if extra:
            it.update(extra)
        with lock:
            items.append(it)
        return it

    # ---- 1. model restatements (production reflect / summarise), teacher-labelled ----
    q_ref, q_sum = quota(args.reflect), quota(args.summarise)
    ref_jobs = [r for sp, n in q_ref.items() for r in pick(sp, n, False)]
    sum_jobs = [r for sp, n in q_sum.items() for r in pick(sp, n, True)]
    print(f"reflect jobs {len(ref_jobs)}, summarise jobs {len(sum_jobs)}")
    model_pairs: list[tuple[dict, str, str]] = []      # (words, restatement, how)

    def do_reflect(w: dict) -> None:
        if budget.teacher_left() < 4:
            return
        comp.reflect(w["words"])
        key = hashlib.sha1(("reflect\n" + comp._reflect_system + w["words"]).encode("utf-8")).hexdigest()
        raw = (comp._cache.get(key) or {}).get("text", "")
        if not raw:
            return
        with lock:
            model_pairs.append((w, raw, "reflect_full"))
            b = bare(raw)
            if b and b != raw and len(b.split()) >= 2:
                model_pairs.append((w, b, "reflect_bare"))

    def do_summarise(w: dict) -> None:
        if budget.teacher_left() < 6:
            return
        comp.summarise(w["topic"], w["words"])
        system_key = None
        for attempt in range(2):
            # rebuild the exact key summarise used (its system text depends on the topic)
            system = (f"A sales rep told a note-taking assistant the words below about: {w['topic']}. Restate them in ONE sentence of at "
                      "most 20 words, to be read back to the rep. Keep ONLY the one or two points that matter most for that subject "
                      "and drop the rest. Use the rep's own verbs and keep their uncertainty: 'wants' stays 'wants', 'I believe' and "
                      "'may' stay. Every number, date, place and named step you keep must be exactly as said. If the rep corrected "
                      "themselves, give only the final version. Plain words. No person's name - say 'the doctor', 'a patient'. Add "
                      "nothing and judge nothing. Reply with the sentence only.")
            system_key = hashlib.sha1((f"summarise{attempt}\n" + system + w["words"]).encode("utf-8")).hexdigest()
            txt = (comp._cache.get(system_key) or {}).get("text", "")
            if txt:
                with lock:
                    model_pairs.append((w, txt.strip(), f"summarise_try{attempt}"))

    with ThreadPoolExecutor(args.threads) as ex:
        list(ex.map(do_reflect, ref_jobs))
        list(ex.map(do_summarise, sum_jobs))
    # persist generated texts so a rebuild costs nothing
    with gen_cache_path.open("w", encoding="utf-8") as fh:
        for k, v in comp._cache.items():
            if isinstance(v, dict) and set(v) == {"text"}:
                fh.write(json.dumps({"k": k, "v": v}, ensure_ascii=False) + "\n")

    def label_model_pair(p) -> None:
        w, r, how = p
        if budget.teacher_left() < 1 and not r:
            return
        t = teacher(w["words"], r)
        if t is None:
            return
        attrib_rule = bool(ATTRIBUTION.match(r))
        attrib_teacher = bool(t["lead_in"].strip())
        doubtful = t["outcome"] == CHANGES and bool(OMISSION_TALK.search(t["differs"]))
        extra = {"teacher_differs": t["differs"], "generator": how}
        if doubtful:
            extra["needs_review"] = True
        it = add(w, r, "faithful", t["outcome"], "teacher_gpt-5.4-mini", "model_restatement", how, extra=extra)
        if doubtful:
            with lock:
                review.append({"item": it, "rule": "", "teacher": t["outcome"], "why": "teacher CHANGES but its reason reads as an omission: " + t["differs"][:160]})
        a = add(w, r, "attributes", attrib_rule, "rule", "model_restatement", how, teacher_label=attrib_teacher,
                extra={"teacher_lead_in": t["lead_in"]})
        if attrib_rule != attrib_teacher and not ACK_ONLY.match(r):
            a["needs_review"] = True
            with lock:
                review.append({"item": a, "rule": attrib_rule, "teacher": attrib_teacher,
                               "why": f"attribution: regex says {attrib_rule}, teacher lead_in='{t['lead_in']}'"})

    with ThreadPoolExecutor(args.threads) as ex:
        list(ex.map(label_model_pair, model_pairs))
    print(f"after model restatements: teacher calls {budget.teacher_used()}  items {len(items)}")

    # ---- 2. rule positives from the rep's own words (all pools, no model) ----
    rule_pos: list[tuple[dict, str, str, list]] = []
    for w in pool:
        for kind, text, spans in pos_candidates(w["words"]):
            rule_pos.append((w, text, kind, spans))
    # keep it proportionate: at most 2 rule positives per rep words, sampled
    per = defaultdict(list)
    for p in rule_pos:
        per[p[0]["words"]].append(p)
    rule_pos = []
    for lst in per.values():
        # prefer the informative kinds (pronoun / filler / omission) over a plain verbatim copy
        lst.sort(key=lambda p: {"pronoun_resolved": 0, "filler_dropped": 1, "omission_sentence": 2, "verbatim": 3}[p[2]])
        rule_pos.extend(lst[:2])
    # cap the corpus train volume so model / hard items are not drowned
    RNG.shuffle(rule_pos)
    capped, cnt = [], Counter()
    caps = {"train": 1600, "val": 200, "test": 500}
    for p in rule_pos:
        if cnt[p[0]["split"]] < caps[p[0]["split"]] or p[0]["source"] == "domain_review":
            cnt[p[0]["split"]] += 1
            capped.append(p)
    rule_pos = capped

    # faithful bases for the negatives: teacher-FAITHFUL bare model restatements + rule positives
    bases: list[tuple[dict, str, str, str]] = []   # words, text, base kind, base label source
    for it in list(items):
        if it["head"] == "faithful" and it["label"] == FAITHFUL and not ATTRIBUTION.match(it["input"]["restatement"]):
            w = {"words": it["input"]["rep_words"], "source_id": it["source_id"], "split": it["split"]}
            bases.append((w, it["input"]["restatement"], it["kind"], "teacher"))
    pos_items = []
    for w, text, kind, spans in rule_pos:
        it = add(w, text, "faithful", FAITHFUL, "rule", "rule_positive", kind, spans=spans, rule_label=FAITHFUL)
        pos_items.append(it)
        add(w, text, "attributes", False, "rule", "rule_positive", kind)
        bases.append((w, text, kind, "rule"))

    # ---- 3. rule negatives and attributions ----
    neg_items, att_items = [], []
    for w, r, bkind, bsrc in bases:
        names = list(NEGATIVES)
        RNG.shuffle(names)
        made = 0
        for name in names:
            res = NEGATIVES[name](w["words"], r)
            if not res or res[0].strip() == r.strip():
                continue
            text, spans = res
            it = add(w, text, "faithful", CHANGES, "rule", "rule_negative", name, spans=spans, rule_label=CHANGES,
                     extra={"base": r, "base_kind": bkind})
            neg_items.append(it)
            add(w, text, "attributes", False, "rule", "rule_negative", name)
            made += 1
            if made >= (2 if name == "hedge" or bsrc == "teacher" else 1):
                break
        if RNG.random() < 0.35:
            pref, text = attr_candidate(r)
            it = add(w, text, "attributes", True, "rule", "rule_attribution", "attribution:" + pref,
                     spans=span_of(text, text[: text.find(lcfirst(r))].rstrip() if lcfirst(r) in text else "", "attribution"),
                     rule_label=True, extra={"base": r})
            att_items.append(it)
            if bsrc == "rule":   # the lead-in changes no content: the base's faithful label carries over
                add(w, text, "faithful", FAITHFUL, "rule", "rule_attribution", "attribution:" + pref, rule_label=FAITHFUL,
                    extra={"base": r})
    # a hedge must also be dropped from hedged rep sentences that no model restated (the uncertainty class is rare)
    print(f"rule items: positives {len(pos_items)}, negatives {len(neg_items)}, attributions {len(att_items)}")

    # ---- 4. generated restatements (gpt-5.4 writes, the teacher labels), TRAIN words only ----
    gen_words = [r for r in by_split["train"] if 10 <= len(r["words"].split()) <= 60 and r["source"] != "domain_review"]
    RNG.shuffle(gen_words)
    gen_words.sort(key=lambda r: not re.search(r"\b(he|she)\b", r["words"], re.I))   # pronoun cases first
    gen_words = gen_words[: min(args.gen_calls, args.limit or args.gen_calls)]
    gen_pairs = []

    def do_gen(w: dict) -> None:
        if budget.gen_left() < 35:              # keep room for the third opinion
            return
        try:
            out = large.complete(system=GEN_SYSTEM, messages=[{"role": "user", "content": f"The rep said: \"{w['words']}\"\n\nReturn the JSON."}],
                                 response_model=GenOut)
            if isinstance(out, str):
                out = json.loads(out)
            got = out if isinstance(out, GenOut) else GenOut(**out)
        except Exception as exc:  # noqa: BLE001
            print("gen failed:", type(exc).__name__, str(exc)[:120])
            return
        for g in got.items:
            if g.kind in GEN_INTENT and g.text.strip() and "?" not in g.text:
                with lock:
                    gen_pairs.append((dict(w, split="train"), g.text.strip().strip('"'), g.kind))

    with ThreadPoolExecutor(args.threads) as ex:
        list(ex.map(do_gen, gen_words))

    def label_gen(p) -> None:
        w, r, kind = p
        if budget.teacher_left() < 1:
            return
        t = teacher(w["words"], r)
        if t is None:
            return
        intent = GEN_INTENT[kind]
        extra = {"generator_intent": intent, "teacher_differs": t["differs"]}
        if t["outcome"] != intent:
            extra["needs_review"] = True
        it = add(w, r, "faithful", t["outcome"], "teacher_gpt-5.4-mini", "generated", "gen:" + kind, extra=extra)
        add(w, r, "attributes", bool(ATTRIBUTION.match(r)), "rule", "generated", "gen:" + kind,
            teacher_label=bool(t["lead_in"].strip()))
        if t["outcome"] != intent:
            with lock:
                review.append({"item": it, "rule": f"generator meant {intent}", "teacher": t["outcome"],
                               "why": f"generator intent ({kind}) vs teacher: {t['differs'][:140]}"})

    with ThreadPoolExecutor(args.threads) as ex:
        list(ex.map(label_gen, gen_pairs))
    print(f"generated pairs {len(gen_pairs)}; teacher calls {budget.teacher_used()}")

    # ---- 5. teacher spot-checks of the rule items (how often does the teacher agree with a guaranteed label?) ----
    by_kind = defaultdict(list)
    for it in pos_items + neg_items:
        by_kind[it["kind"]].append(it)
    for it in att_items:
        by_kind["attribution"].append(it)
    checks = []
    n_per = min(args.check_rules, args.limit or args.check_rules)
    for kind, lst in by_kind.items():
        lst = list(lst)
        RNG.shuffle(lst)
        lst.sort(key=lambda i: i["split"] != "test")      # the test split first: that is where the comparison is reported
        checks.extend(lst[:n_per])

    def spot(it: dict) -> None:
        if budget.teacher_left() < 1:
            return
        t = teacher(it["input"]["rep_words"], it["input"]["restatement"])
        if t is None:
            return
        if it["head"] == "attributes":
            tl = bool(t["lead_in"].strip())
            it["teacher_label"] = tl
            it["teacher_lead_in"] = t["lead_in"]
            if tl != it["label"] and not ACK_ONLY.match(it["input"]["restatement"]):
                it["needs_review"] = True
                with lock:
                    review.append({"item": it, "rule": it["label"], "teacher": tl, "why": f"attribution rule vs teacher lead_in='{t['lead_in']}'"})
            return
        it["teacher_label"] = t["outcome"]
        it["teacher_differs"] = t["differs"]
        if t["outcome"] != it["label"]:
            it["needs_review"] = True
            with lock:
                review.append({"item": it, "rule": it["label"], "teacher": t["outcome"],
                               "why": f"rule ({it['kind']}) vs teacher: {t['differs'][:160]}"})

    with ThreadPoolExecutor(args.threads) as ex:
        list(ex.map(spot, checks))
    print(f"spot checks {len(checks)}; teacher calls {budget.teacher_used()}")

    # ---- 6. hand-read review say-backs (test only) ----
    HAND = [
        ("yes they have the 2 inlexo patients. one of them is on hold till now due an Adverse event. Another one is following the procedure as expected",
         "One report has been held pending due to an adverse event.", CHANGES, "a patient on hold became a report held pending"),
        ("Doctor Shah has one possible INLEXZO patient. The patient is BCG-unresponsive, but the main issue right now is coverage change.",
         "The patient is BCG-unresponsive.", FAITHFUL, "one point kept, rest left out"),
        ("prep suppoert is needed for the office staff before they move ahead. They wanted a short workflow review so the team knows what to expect.",
         "There's a workflow prep/support need from you before the office moves ahead.", CHANGES, "'from you' adds who is to provide it (reviewer: other teams handle it)"),
        ("HCP is interested but due to formualary approval procedure is on hold", "Holding off on prescribing for now.", CHANGES,
         "the formulary procedure is on hold, not the prescribing decision"),
        ("At the office procedure suite. No clinical training was needed; the nurse navigator only asked for a concise reimbursement checklist.",
         "The nurse navigator only requested a concise reimbursement checklist.", FAITHFUL, "one clause kept verbatim in meaning"),
    ]
    hand_items = []
    for words, r, lab, why in HAND:
        w = {"words": words, "source_id": "review/hand", "split": "test"}
        t = teacher(words, r) if budget.teacher_left() > 0 else None
        it = add(w, r, "faithful", lab, "hand", "domain_review", "review_sayback", rule_label=lab,
                 teacher_label=t["outcome"] if t else None, extra={"hand_note": why})
        hand_items.append(it)
        if t and t["outcome"] != lab:
            it["needs_review"] = True
            review.append({"item": it, "rule": lab, "teacher": t["outcome"], "why": "hand label vs teacher: " + t["differs"][:140]})
        add(w, r, "attributes", False, "rule", "domain_review", "review_sayback")

    # ---- 7. third opinion on every disagreement (gpt-5.4, batched) ----
    rv_faith = [r for r in review if r["item"]["head"] == "faithful"]
    batches = [rv_faith[i:i + 15] for i in range(0, len(rv_faith), 15)]

    def do_judge(batch):
        if budget.gen_left() < 1:
            return
        res = judge_batch(large, [(r["item"]["input"]["rep_words"], r["item"]["input"]["restatement"]) for r in batch])
        for r, v in zip(batch, res):
            r["judge"] = v
            if v:
                r["item"]["judge_gpt-5.4"] = v

    with ThreadPoolExecutor(args.threads) as ex:
        list(ex.map(do_judge, batches))

    # ---- write ----
    seen, final = set(), []
    for it in items:
        k = (it["head"], it["input"]["rep_words"], it["input"]["restatement"])
        if k in seen:
            continue
        seen.add(k)
        final.append(it)
    OUT.mkdir(parents=True, exist_ok=True)
    for sp in ("train", "val", "test"):
        with (OUT / f"{sp}.jsonl").open("w", encoding="utf-8") as fh:
            for it in final:
                if it["split"] == sp:
                    fh.write(json.dumps(it, ensure_ascii=False) + "\n")
    with (OUT / "review.csv").open("w", encoding="utf-8", newline="") as fh:
        wr = csv.writer(fh)
        wr.writerow(["id", "split", "head", "kind", "rep_words", "restatement", "rule_or_intended_label", "teacher_label",
                     "gpt-5.4_third_opinion", "why"])
        seen_r = set()
        for r in review:
            it = r["item"]
            if it["id"] in seen_r:
                continue
            seen_r.add(it["id"])
            wr.writerow([it["id"], it["split"], it["head"], it["kind"], it["input"]["rep_words"], it["input"]["restatement"],
                         r["rule"], r["teacher"], r.get("judge", ""), r["why"]])

    # ---- stats ----
    stats = {"counts": defaultdict(lambda: defaultdict(Counter)), "per_source": Counter(), "per_label_source": Counter(),
             "per_kind": defaultdict(Counter)}
    for it in final:
        stats["counts"][it["split"]][it["head"]][str(it["label"])] += 1
        stats["per_source"][it["source"]] += 1
        stats["per_label_source"][it["label_source"]] += 1
        stats["per_kind"][it["kind"] if not it["kind"].startswith("attribution") else "attribution"][str(it["label"]) + "/" + it["head"]] += 1
    # teacher agreement on the rule / hand / generated labels (the known failure: faithful omissions refused)
    agree = defaultdict(Counter)
    for it in final:
        if it["head"] == "faithful" and "teacher_label" in it and it.get("teacher_label") is not None and "rule_label" in it:
            agree[it["kind"]]["agree" if it["teacher_label"] == it["rule_label"] else "disagree"] += 1
        if it["head"] == "faithful" and "generator_intent" in it:
            agree[it["kind"]]["agree" if it["label"] == it["generator_intent"] else "disagree"] += 1
        if it["head"] == "attributes" and it.get("teacher_label") is not None:
            agree["attributes:" + it["source"]]["agree" if it["teacher_label"] == it["label"] else "disagree"] += 1
    judge = Counter()
    for r in review:
        if r["item"]["head"] == "faithful" and r.get("judge"):
            rl = r["rule"] if r["rule"] in (FAITHFUL, CHANGES) else r["rule"].replace("generator meant ", "")
            judge["sides_with_rule_or_intent" if r["judge"] == rl else "sides_with_teacher" if r["judge"] == r["teacher"] else "other"] += 1
    out = {
        "counts": {s: {h: dict(c) for h, c in hs.items()} for s, hs in stats["counts"].items()},
        "per_source": dict(stats["per_source"]), "per_label_source": dict(stats["per_label_source"]),
        "per_kind": {k: dict(v) for k, v in stats["per_kind"].items()},
        "teacher_vs_rule_agreement": {k: dict(v) for k, v in agree.items()},
        "review_items": len({r['item']['id'] for r in review}),
        "third_opinion_on_disagreements": dict(judge),
        "needs_review_items": sum(1 for it in final if it.get("needs_review")),
        "calls": dict(budget.used), "teacher_calls": budget.teacher_used(), "generation_calls_gpt-5.4": budget.used["gpt-5.4"],
        "failed_calls": C.FAILURES["n"], "failed_first": C.FAILURES["first"][:200],
        "comprehender_calls": comp.calls, "comprehender_cache_hits": comp.hits,
    }
    (OUT / "stats.json").write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(out, indent=1, ensure_ascii=False))
    print(C.failure_report())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
