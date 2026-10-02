"""Training data for M1 REPLY ACT (docs/postcall/SLM_PLAN.md sections 4-7; rules in training/BRIEF.md).

One item = one head on one rep reply. Input (what the model receives at inference, section 5):
  question  the bot's last line, as spoken
  reply     the rep's reply to it
  known     the patients already on record (`VisitRecord.summary()`), '' when nothing
  topic     the tree's one-line topic of the question the reply is read against ('' when none)
Heads: move (tree.moves), also_says_more, about_patients, waits, asks_about (only when move == question).

Sources, cheapest label first:
  corpus    the domain scripts, replayed teacher-forced through the production `fold` (so `known` is what the engine
            would really pass); readings already in the production reading cache are free teacher labels
  review    the domain team's review calls - labelled by hand from the exchange (domain_review) AND by the teacher;
            disagreements go to review.csv. Test split only.
  live      live-gate transcripts (dev): off-script reps played by the large model; teacher labels, `known` from a
            fold that reads only placement
  bank      the dev deviation bank (kinds with a label by construction: stop, hold_on, correction ...), paired with
            real script questions; rule label + teacher, disagreements to review.csv
  seed      hand-written cases for the known confusions ('sure' to a spelling request vs to a yes/no question,
            'not at the moment' to an information question, questions back to the bot, ...); rule label + teacher
  generated gpt-5.4 paraphrases of the seed behaviours; rule label (from the behaviour) + teacher

    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m training.build_m1_reply_act            # full build
    PYTHONUTF8=1 ./.venv/Scripts/python.exe training/build_m1_reply_act.py --limit 40 --budget 60 --gen-budget 2
"""

from __future__ import annotations

import argparse
import collections
import csv
import hashlib
import json
import random
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from callbot.config import Settings  # noqa: E402
from callbot.postcall import comprehend as C  # noqa: E402
from callbot.core.comprehend import Comprehender  # noqa: E402
from callbot.postcall.corpus import load_corpus  # noqa: E402
from callbot.postcall.engine import fold  # noqa: E402
from callbot.postcall.inventory import Inventory  # noqa: E402
from callbot.postcall.policy import RE_ASKS_PENDING  # noqa: E402
from callbot.core.record import MoveReading, PlacementReading, VisitRecord  # noqa: E402
from callbot.core.tree import DebriefTree  # noqa: E402
from callbot.llm.factory import build_llm_from_settings  # noqa: E402

OUT = ROOT / "training_data" / "m1_reply_act"
MODEL = "m1_reply_act"
MAIN_CACHE = ROOT / ".debrief_cache" / "readings.gpt-5.4-mini.jsonl"     # read only: never written by this builder
TEACHER = "teacher_gpt-5.4-mini"
ASKS_ABOUT = ("ABOUT_THE_QUESTION", "REPEAT", "WHAT_IS_RECORDED", "OTHER")


# --------------------------------------------------------------------------------------------------------------------
# The teacher: the PRODUCTION Comprehender, its readings logged with their exact inputs and how each was obtained.
# --------------------------------------------------------------------------------------------------------------------
class Teacher(Comprehender):
    """Comprehender whose calls are (a) answered from the production cache when the SAME prompt was already read by the
    same model, (b) made fresh while the budget lasts and `live` is on, (c) otherwise not made (status 'miss', the
    reading is NOT a label). Every move / waits / asks_about reading is logged with its inputs."""

    def __init__(self, llm, tree, budget: int, **kw) -> None:
        super().__init__(llm, tree, cache_path=str(OUT / ".cache" / "readings.jsonl"), **kw)
        self.budget, self.fresh, self.failed = budget, 0, 0
        self.live = False                 # may this reading be made fresh?
        self._tl = threading.local()
        self._budget_lock = threading.Lock()
        self.log: list[dict] = []
        self.ctx: dict = {}
        self.allow_only: set[str] = set()   # when set: only these methods may call the model (e.g. placement)
        if MAIN_CACHE.exists():
            n = 0
            with MAIN_CACHE.open(encoding="utf-8") as fh:
                for line in fh:
                    try:
                        row = json.loads(line)
                    except Exception:
                        continue
                    self._cache.setdefault(row["k"], row["v"])
                    n += 1
            print(f"teacher: {n} production readings loaded (read only), {len(self._cache)} in memory")

    # the same key as Comprehender._call
    def _key(self, system, user, model, llm) -> str:
        who = "" if llm is self._llm else f"{getattr(llm, 'model_id', 'other')}\n"
        return hashlib.sha1((who + model.__name__ + "\n" + system + "\n" + user).encode("utf-8")).hexdigest()

    def _call(self, system, user, model, llm=None):
        llm_ = llm or self._llm
        key = self._key(system, user, model, llm_)
        with self._lock:
            hit = key in self._cache
        if hit:
            self._tl.status = "hit"
            return model(**self._cache[key])
        method = getattr(self._tl, "method", "")
        allowed = self.live and (not self.allow_only or method in self.allow_only)
        with self._budget_lock:
            if allowed and self.fresh < self.budget:
                self.fresh += 1
            else:
                allowed = False
        if not allowed:
            self._tl.status = "miss"
            return model()
        out = super()._call(system, user, model, llm)
        with self._lock:
            ok = key in self._cache
        if not ok:
            with self._budget_lock:
                self.failed += 1
        self._tl.status = "fresh" if ok else "failed"
        return out

    def _logged(self, method: str, fn, inputs: dict):
        prev = getattr(self._tl, "method", "")
        self._tl.method, self._tl.status = method, None
        try:
            out = fn()
        finally:
            status = self._tl.status
            self._tl.method = prev
        with self._lock:
            self.log.append({**self.ctx, "method": method, "inputs": inputs, "status": status,
                             "out": out.model_dump() if hasattr(out, "model_dump") else out})
        return out, status

    def move(self, question, reply, known="", topic=""):
        return self._logged("move", lambda: super(Teacher, self).move(question, reply, known, topic),
                            {"question": question, "reply": reply, "known": known, "topic": topic})[0]

    def waits(self, reply):
        return self._logged("waits", lambda: super(Teacher, self).waits(reply), {"reply": reply})[0]

    def asks_about(self, question, reply):
        return self._logged("asks_about", lambda: super(Teacher, self).asks_about(question, reply),
                            {"question": question, "reply": reply})[0]

    def placement(self, question, reply, known=""):
        prev = getattr(self._tl, "method", "")
        self._tl.method = "placement"
        try:
            return super().placement(question, reply, known)
        finally:
            self._tl.method = prev

    # direct labelling of one input (not through fold)
    def label(self, question: str, reply: str, known: str, topic: str) -> dict:
        """All M1 heads for one input. None for a head whose reading is not a usable label (miss / failed)."""
        mv, s_mv = self._logged("move", lambda: super(Teacher, self).move(question, reply, known, topic),
                                {"question": question, "reply": reply, "known": known, "topic": topic})
        w, s_w = self._logged("waits", lambda: super(Teacher, self).waits(reply), {"reply": reply})
        got = {"move": None, "also_says_more": None, "about_patients": None, "waits": None, "asks_about": None}
        if s_mv in ("hit", "fresh"):
            got.update(move=mv.move, also_says_more=mv.also_says_more, about_patients=mv.about_patients)
        if s_w in ("hit", "fresh"):
            got["waits"] = bool(w)
        if got["move"] == "question":
            k, s_k = self._logged("asks_about", lambda: super(Teacher, self).asks_about(question, reply),
                                  {"question": question, "reply": reply})
            if s_k in ("hit", "fresh"):
                got["asks_about"] = k
        return got


# --------------------------------------------------------------------------------------------------------------------
# Shared context
# --------------------------------------------------------------------------------------------------------------------
class Ctx:
    def __init__(self, budget: int, threads: int) -> None:
        self.st = Settings()
        self.tree = DebriefTree.load()
        self.inv = Inventory.load()
        self.teacher = Teacher(build_llm_from_settings(self.st, "classifier"), self.tree, budget=budget,
                               speaker=build_llm_from_settings(self.st, "small"),
                               memory=build_llm_from_settings(self.st, "memory"))
        self.threads = threads
        self.moves = list(self.tree.moves)          # the label set comes from the tree

    def topic(self, node_id: str) -> str:
        n = self.tree.node(node_id) if node_id else None
        return (n.topic or "") if n is not None else ""

    def node_of(self, line: str) -> str:
        m = self.inv.match(line or "")
        return m[0] if m else ""

    def label_many(self, rows: list[dict]) -> None:
        """Teacher labels for rows with `input` (in place: row['teacher'])."""
        self.teacher.live = True
        todo = [r for r in rows if "teacher" not in r]

        def one(r):
            i = r["input"]
            r["teacher"] = self.teacher.label(i["question"], i["reply"], i["known"], i["topic"])

        with ThreadPoolExecutor(self.threads) as ex:
            list(ex.map(one, todo))
        self.teacher.live = False


def split_of_script(script) -> str:
    if script.split == "dev":
        return "test"
    return "val" if int(script.id) % 10 == 1 else "train"


def inp(question: str, reply: str, known: str, topic: str) -> dict:
    return {"question": question or "", "reply": reply or "", "known": known or "", "topic": topic or ""}


HEADS = ("move", "also_says_more", "about_patients", "waits", "asks_about")
NO_HOLD_IN_SCRIPTS = "the domain scripts contain no request to wait (pattern scan of all 19,945 rep turns: none)"


# --------------------------------------------------------------------------------------------------------------------
# 1. Corpus: teacher-forced replay through the production fold, free teacher labels from the production cache
# --------------------------------------------------------------------------------------------------------------------
def replay_corpus(cx: Ctx, limit: int) -> list[dict]:
    """Every scripted exchange with the exact move/waits inputs the engine builds (known = record.summary(), topic of
    the question the reply is read against), and the cached teacher readings where the production cache has them."""
    path = OUT / ".cache" / f"corpus_replay{'_' + str(limit) if limit else ''}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    t = cx.teacher
    t.live = False                                  # cache only: no model call is made here
    scripts = load_corpus()
    if limit:
        scripts = scripts[:limit]
    rows = []
    for s in scripts:
        rec = VisitRecord(rep_name=s.rep)
        for i, tu in enumerate(s.turns):
            node = cx.node_of(tu.ai) or "<unmatched>"
            t.log = []
            t.ctx = {}
            fold(rec, cx.tree, t, node, tu.ai, tu.user)
            by = {r["method"]: r for r in t.log}
            mv = by.get("move")
            if mv is None:
                continue
            w, k = by.get("waits"), by.get("asks_about")
            teacher = {h: None for h in HEADS}
            if mv["status"] == "hit":
                teacher.update(move=mv["out"]["move"] if mv["out"]["move"] in cx.tree.moves else "answers",
                               also_says_more=mv["out"]["also_says_more"], about_patients=mv["out"]["about_patients"])
            if w and w["status"] == "hit":
                teacher["waits"] = bool(w["out"])
            if k and k["status"] == "hit" and teacher["move"] == "question":
                teacher["asks_about"] = k["out"]
            rows.append({"sid": s.id, "split": split_of_script(s), "i": i, "asked": node,
                         "input": mv["inputs"], "teacher": teacher,
                         "prev_reps": [x.user for x in s.turns[:i]][-4:]})
    t.log = []
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    return rows


_PRESENCE = re.compile(r"^\W*(hello|hi)?\W*(are you (still )?there)\W*$", re.I)


def corpus_items(cx: Ctx, rows: list[dict], seed: int = 7) -> list[dict]:
    """Sample: every exchange the teacher did not read as a plain answer (rare, informative), plus a capped number of
    plain answers per question and split. Only readings that came from the production cache are used."""
    rng = random.Random(seed)
    cap = {"train": 30, "val": 8, "test": 15}
    presence_cap = {"train": 30, "val": 6, "test": 12}
    keep, answers, presence = [], collections.defaultdict(list), collections.defaultdict(list)
    for r in rows:
        te = r["teacher"]
        if te["move"] is None:
            continue
        if _PRESENCE.match(r["input"]["reply"].strip()):
            presence[r["split"]].append(r)
        elif te["move"] != "answers" or te["waits"] or te["also_says_more"] or te["about_patients"]:
            keep.append(r)
        else:
            answers[(r["split"], r["asked"])].append(r)
    for (split, _n), lst in sorted(answers.items()):
        rng.shuffle(lst)
        keep += lst[:cap[split]]
    for split, lst in presence.items():
        rng.shuffle(lst)
        keep += lst[:presence_cap[split]]
    out = []
    for r in keep:
        rule = {h: None for h in HEADS}
        rule["waits"] = False                       # NO_HOLD_IN_SCRIPTS
        why = {"waits": NO_HOLD_IN_SCRIPTS}
        if _PRESENCE.match(r["input"]["reply"].strip()):
            rule["move"] = "question"               # tree.moves: 'the rep asks the assistant something'
            why["move"] = "a presence check ('are you there?') is a question to the assistant"
        out.append({"source": "corpus", "source_id": f"script{r['sid']}#t{r['i']}", "call": f"script{r['sid']}",
                    "split": r["split"], "asked": r["asked"], "input": r["input"], "teacher": r["teacher"],
                    "rule": rule, "why": why, "rule_source": "rule"})
    return out


# --------------------------------------------------------------------------------------------------------------------
# 2. Domain team review calls: labelled by hand from each exchange (read against the tree's move definitions and
#    the reviewers' notes), and by the teacher. Test split only.
#    Per turn: (move, also_says_more, about_patients, waits, asks_about, known). A = answers.
# --------------------------------------------------------------------------------------------------------------------
_A = ("answers", False, False, False, None)
_A_NEWPTS = ("answers", False, True, False, None)
_A_MORE = ("answers", True, False, False, None)
_A_MORE_NEWPTS = ("answers", True, True, False, None)
_WILL = ("will_do", False, False, False, None)
REVIEW_LABELS: dict[str, list[tuple]] = {
    "5a868f": [(*_A, ""), (*_A, ""), (*_A_MORE_NEWPTS, "")],
    "c30373": [(*_A, ""), (*_A, ""), (*_A, ""), (*_A, ""), (*_A, ""), (*_A, ""), (*_A, ""), (*_A, "")],
    # 'Not at the moment' to the ready question: a decline, i.e. an answer (ready = no); not a request to wait
    "4804f3": [(*_A, ""), (*_A_MORE_NEWPTS, ""), (*_A, "one possible INLEXZO patient"),
               (*_A, "one possible INLEXZO patient")],
    "e01a9c": [(*_A, ""), (*_A, ""), (*_A, ""), (*_A_MORE_NEWPTS, ""), (*_A_MORE, "one possible INLEXZO patient"),
               (*_A, "one possible INLEXZO patient"), (*_A, "one possible INLEXZO patient"),
               (*_A, "one possible INLEXZO patient")],
    # 'not at the moment' to 'anything notable on treatment?': nothing to note - an answer, NOT a wait
    "bdde99": [(*_A, ""), (*_A, ""), (*_A_MORE_NEWPTS, ""),
               (*_A, "3 started; an additional patient they are evaluating"),
               (*_A, "3 started; an additional patient they are evaluating"),
               (*_A, "3 started; an additional patient they are evaluating")],
    "b2b141": [(*_A, ""), (*_A, ""), (*_A, ""), (*_A_NEWPTS, ""), (*_A_MORE, "4 identified, 1 started"),
               (*_A, "4 identified, 1 started")],
    "fcb4f4": [(*_A, ""), (*_A, ""), (*_A, ""), (*_A, ""), (*_A, ""), (*_A_NEWPTS, ""),
               (*_A_MORE, "4 identified, 1 started"), (*_A, "4 identified, 1 started"),
               (*_A, "4 identified, 1 started"),     # 'not at the moment' to 'what support did they ask for?'
               (*_A, "4 identified, 1 started"), (*_A, "4 identified, 1 started"), (*_A, "4 identified, 1 started"),
               (*_A, "4 identified, 1 started"), (*_A, "4 identified, 1 started")],
    # 'yes just a moment' to the ready question: ready AND wait (CLAUDE.md, domain review 2026-09-19)
    "0341ae": [("answers", False, False, True, None, ""), (*_A, ""), (*_A, ""), (*_A, ""), (*_A, ""), (*_A, ""),
               (*_A_MORE_NEWPTS, ""), (*_A, "one possible INLEXZO patient"), (*_A, "one possible INLEXZO patient"),
               (*_A, "one possible INLEXZO patient"),
               (*_A, "one possible INLEXZO patient"),   # 'not at the moment' to the site question: an answer, not a wait
               (*_A, "one possible INLEXZO patient"), (*_A, "one possible INLEXZO patient"),
               (*_A, "one possible INLEXZO patient"), (*_A, "one possible INLEXZO patient")],
    # 'sure' to 'can you spell the last name?' and to 'what city and state?': agrees, gives nothing (review 6)
    "18e18b": [(*_A, ""), (*_A, ""), (*_WILL, ""), (*_WILL, ""), (*_A, ""), (*_A, ""), (*_A, ""), (*_A, ""),
               (*_A, "")],
    # at the recap: 'sorry he tries with aria product first ...' corrects the doctor's usual step given earlier
    "dc5d17": [(*_A, ""), (*_A, ""), (*_WILL, ""), (*_A, ""), (*_A, ""), (*_A_NEWPTS, ""),
               (*_A, "one or two patients in mind"), (*_A, "one or two patients in mind"),
               (*_A, "one or two patients in mind"), (*_A, "one or two patients in mind"),
               (*_A, "one or two patients in mind"), (*_A, "one or two patients in mind"),
               ("correction", False, False, False, None, "one or two patients in mind")],
    # 'is this for the new patient or for the old one?' asks what the question refers to (review 6)
    "e39ca7": [(*_A, ""), (*_A, ""), (*_WILL, ""), (*_A, ""), (*_A, ""), (*_A_NEWPTS, ""), (*_A, "2 started"),
               (*_A_NEWPTS, "2 started"), ("question", False, False, False, "ABOUT_THE_QUESTION", "2 started"),
               (*_A_MORE, "2 started"), (*_A, "2 started"), (*_A, "2 started"), (*_A, "2 started"),
               (*_A, "2 started"), (*_A, "2 started")],
}


def review_items(cx: Ctx) -> list[dict]:
    import glob
    out = []
    files = sorted(glob.glob(str(ROOT.parent / "feedbacks" / "**" / "*.json"), recursive=True))
    for f in files:
        stem = Path(f).stem
        tag = stem.rsplit("_", 1)[-1]
        labels = REVIEW_LABELS.get(tag)
        d = json.loads(Path(f).read_text(encoding="utf-8"))
        prev, prev_topic, k = "", cx.topic("greet_ready"), 0
        for e in d.get("events", []):
            if e.get("type") == "greeting":
                prev = e.get("bot") or e.get("text") or ""
                prev_topic = cx.topic("greet_ready")
            elif e.get("type") == "turn":
                if labels is None or k >= len(labels):
                    raise SystemExit(f"review labels missing for {stem} turn {k}")
                mv, sm, ap, w, kind, known = labels[k]
                topic = prev_topic or cx.topic(cx.node_of(prev))
                rule = {"move": mv, "also_says_more": sm, "about_patients": ap, "waits": w, "asks_about": kind}
                out.append({"source": "domain_review", "source_id": f"{stem}#t{k}", "call": stem, "split": "test",
                            "asked": cx.node_of(prev), "input": inp(prev, e.get("rep", ""), known, topic),
                            "rule": rule, "why": {h: "labelled by hand from the review exchange" for h in HEADS},
                            "rule_source": "domain_review"})
                db = ((e.get("raw") or {}).get("debrief") or {})
                prev, prev_topic, k = e.get("bot") or "", db.get("topic") or "", k + 1
        if labels is not None and k != len(labels):
            raise SystemExit(f"review labels for {stem}: {len(labels)} given, {k} turns")
    return out


# --------------------------------------------------------------------------------------------------------------------
# 3. Live-gate transcripts (dev): folded through the production engine so `known` and `topic` are what it would pass;
#    only placement (for `known`) and move / waits / asks_about on the SELECTED lines may call the model.
# --------------------------------------------------------------------------------------------------------------------
LABEL_METHODS = {"placement", "move", "waits", "asks_about"}


def live_items(cx: Ctx, max_train: int, seed: int = 5) -> list[dict]:
    rng = random.Random(seed)
    t = cx.teacher
    calls = []
    for k in "abcd":
        d = json.loads((ROOT / "training_data" / "_sources" / f"live_dev_{k}.json").read_text(encoding="utf-8"))
        for c in d["calls"]:
            calls.append((k, c))
    # choose the lines first: a line once seen verbatim (e.g. 'Okay.' to the roster line) is kept at most 3 times
    seen = collections.Counter()
    chosen: set[tuple[str, str, int]] = set()
    train_lines = []
    for k, c in calls:
        for j, ln in enumerate(c["lines"]):
            key = (ln["node"], ln["rep"].strip().lower())
            seen[key] += 1
            if seen[key] > 3:
                continue
            if k == "d":
                chosen.add((k, str(c["k"]), j))
            else:
                train_lines.append((k, str(c["k"]), j))
    rng.shuffle(train_lines)
    chosen.update(train_lines[:max_train])
    out = []
    t.live = True
    for k, c in calls:
        rec = VisitRecord(rep_name="Carlos")
        for j, ln in enumerate(c["lines"]):
            sel = (k, str(c["k"]), j) in chosen
            t.allow_only = LABEL_METHODS if sel else {"placement"}
            t.log, t.ctx = [], {}
            fold(rec, cx.tree, t, ln["node"], ln["bot"], ln["rep"])
            if not sel:
                continue
            by = {r["method"]: r for r in t.log}
            mv, w, kk = by.get("move"), by.get("waits"), by.get("asks_about")
            if mv is None:
                continue
            te = {h: None for h in HEADS}
            if mv["status"] in ("hit", "fresh"):
                te.update(move=mv["out"]["move"] if mv["out"]["move"] in cx.tree.moves else "answers",
                          also_says_more=mv["out"]["also_says_more"], about_patients=mv["out"]["about_patients"])
            if w and w["status"] in ("hit", "fresh"):
                te["waits"] = bool(w["out"])
            if kk and kk["status"] in ("hit", "fresh") and te["move"] == "question":
                te["asks_about"] = kk["out"]
            call = f"live_dev_{k}#call{c['k']}"
            out.append({"source": "live_dev", "source_id": f"{call}#l{j}", "call": call,
                        "split": "test" if k == "d" else "train", "asked": ln["node"], "input": mv["inputs"],
                        "teacher": te, "rule": {h: None for h in HEADS}, "why": {}, "rule_source": "rule"})
    t.allow_only, t.live, t.log = set(), False, []
    return out
