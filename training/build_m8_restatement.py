"""Training data for M8, the restatement writer (docs/SLM_PLAN.md sections 4-7; training/BRIEF.md).

Three heads, one small generative model:
  reflect    the rep's words -> ONE short clause (<= 14 words) said after 'Got it - '       (Comprehender.reflect)
  summarise  a LONG answer + the question's topic -> ONE sentence (<= 20 words) for the recap (Comprehender.summarise)
  restated   the rep's words that speak to a question -> the clause said after 'You mentioned'  (HEARD_SYSTEM `restated`)

Targets are written by the PRODUCTION prompts (reflect: the speaker model with `_reflect_system`; summarise: the reading
model with the prompt `summarise` builds, captured from the method itself; restated: HEARD_SYSTEM on the memory model),
plus a second candidate from gpt-5.4 with the SAME prompt, within the generation budget. A target is kept ONLY if it
passes the gates of `Comprehender._speakable`: no '?', length, no attribution lead-in (regex and the check's
`lead_in`), the compliance guard, and the faithfulness `_check` (gpt-5.4-mini). Everything that fails is written to
`rejected.jsonl` with the reason (negatives for M7); a candidate rejected ONLY by the faithfulness check that stays
close to the rep's words goes to `review.csv` as borderline (the check is known to reject many faithful restatements).

    PYTHONUTF8=1 ./.venv/Scripts/python.exe training/build_m8_restatement.py --limit 10 --budget 80 --gen-budget 10
    PYTHONUTF8=1 ./.venv/Scripts/python.exe training/build_m8_restatement.py            # full run, within budget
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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT = ROOT / "training_data" / "m8_restatement"
CACHE = OUT / ".cache"
MODEL = "M8"
LIMITS = {"reflect": 14, "summarise": 20, "restated": 14}           # the M8 spec; production backstops are 20 / 30 / 18
RECAP_MIN_WORDS = 29                                                 # tree.recap.max_words = 28: only longer answers are summarised
NOT_WALKING = ("greet_", "id_")                                      # identity / greeting: no restatement is ever said there
_TL = threading.local()
# inputs where a restatement is most likely to go wrong in a way that matters (counted, reported separately)
RARE = {"ae_words": re.compile(r"\b(side effects?|adverse|AE|reaction|dysuria|urgency|hematuria|hospitali[sz]ed|ER visit|symptoms?)\b", re.I),
        "person_name": re.compile(r"\b(?:Dr|Doctor|Mr|Mrs|Ms)\.?\s*[A-Z][a-z]+"),
        "hedge": re.compile(r"\b(I think|I believe|maybe|might|may|probably|not sure|possibly|likely)\b", re.I),
        "self_correction": re.compile(r"\b(actually|I mean|sorry|correction|corrected)\b", re.I)}


# ---------------------------------------------------------------- model plumbing: counted, cached, failures visible
class Meter:
    def __init__(self, budget: int, gen_budget: int):
        self.lock = threading.Lock()
        self.n = Counter()          # real calls per kind: teacher / gen
        self.failed = Counter()
        self.budget, self.gen_budget = budget, gen_budget

    def room(self, kind: str, need: int) -> bool:
        with self.lock:
            cap = self.budget if kind == "teacher" else self.gen_budget
            return self.n[kind] + need <= cap


class Counted:
    """Wraps an LLM client: counts real calls, marks a failed one on the calling thread (a failed call must never
    become a label), and otherwise behaves as the client (model_id etc. for the Comprehender's cache file)."""

    def __init__(self, inner, kind: str, meter: Meter):
        self._inner, self._kind, self._meter = inner, kind, meter

    def complete(self, *a, **kw):
        with self._meter.lock:
            self._meter.n[self._kind] += 1
        try:
            return self._inner.complete(*a, **kw)
        except Exception:
            _TL.failed = True
            with self._meter.lock:
                self._meter.failed[self._kind] += 1
            raise

    def __getattr__(self, name):
        return getattr(self._inner, name)


class GenCache:
    """Generated text cached by (model, system, user) so a re-run costs nothing."""

    def __init__(self, path: Path):
        self.path, self.lock, self.d = path, threading.Lock(), {}
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    r = json.loads(line)
                    self.d[r["k"]] = r["v"]
                except Exception:
                    pass

    def get(self, llm, system: str, user: str, schema=None, salt: str = ""):
        k = hashlib.sha1(f"{salt}{llm.model_id}\n{schema.__name__ if schema else ''}\n{system}\n{user}".encode("utf-8")).hexdigest()
        with self.lock:
            if k in self.d:
                return self.d[k]
        _TL.failed = False
        try:
            out = llm.complete(system=system, messages=[{"role": "user", "content": user}],
                               **({"response_model": schema} if schema else {}))
        except Exception:
            return None                                          # failed: never cached, never a label
        if schema is not None:
            if isinstance(out, str):
                out = json.loads(out)
            v = (out if isinstance(out, schema) else schema(**out)).model_dump()
        else:
            v = (out or "").strip()
        with self.lock:
            self.d[k] = v
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"k": k, "v": v}, ensure_ascii=False) + "\n")
        return v


# ---------------------------------------------------------------- sources
def split_of(script) -> str:
    if script.split == "dev":
        return "test"
    return "val" if int(script.id) % 10 == 1 else "train"


def load_sources(tree, inv):
    """Every rep reply with the node it answered, the conversation up to and including it, and the lines that follow
    (questions the memory may be asked about). One record per reply; calls keep their split."""
    from callbot.debrief.corpus import load_corpus
    calls = []
    for s in load_corpus():
        convo, rows = [], []
        for t in s.turns:
            m = inv.match(t.ai)
            convo = convo + [f"AI : {t.ai.strip()}", f"REP: {(t.user or '').strip()}"]
            rows.append({"node": m[0] if m else None, "bot": t.ai.strip(), "rep": (t.user or "").strip(), "convo": convo})
        calls.append({"source": "domain_script", "call": f"script:{s.id}", "split": split_of(s), "rows": rows})
    for f in sorted(glob.glob(str(ROOT / "training_data" / "_sources" / "live_dev_*.json"))):
        letter = Path(f).stem[-1]
        d = json.loads(Path(f).read_text(encoding="utf-8"))
        for ci, c in enumerate(d["calls"]):
            rows = []
            for ln in c["lines"]:
                before = [x for x in (ln.get("before") or "").split("\n") if x.strip()]
                convo = before + [f"AI : {ln['bot'].strip()}", f"REP: {(ln.get('rep') or '').strip()}"]
                rows.append({"node": ln.get("node"), "bot": ln["bot"].strip(), "rep": (ln.get("rep") or "").strip(),
                             "convo": convo})
            calls.append({"source": "live_dev", "call": f"live_{letter}:{c.get('k', ci)}",
                          "split": "test" if letter == "d" else "train", "rows": rows})
    for f in sorted(glob.glob(str(ROOT.parent / "feedbacks" / "**" / "*.json"), recursive=True)):
        d = json.loads(Path(f).read_text(encoding="utf-8"))
        if not isinstance(d, dict) or "events" not in d:
            continue
        prev_bot, prev_node, convo, rows = "", None, [], []
        for e in d["events"]:
            if e.get("type") == "greeting":
                prev_bot = (e.get("bot") or "").strip()
                m = inv.match(prev_bot)
                prev_node = m[0] if m else None
                convo = [f"AI : {prev_bot}"]
                continue
            if e.get("type") != "turn":
                continue
            rep = (e.get("rep") or "").strip()
            convo = convo + [f"REP: {rep}"]
            rows.append({"node": prev_node, "bot": prev_bot, "rep": rep, "convo": list(convo)})
            prev_bot = (e.get("bot") or "").strip()
            raw = ((e.get("raw") or {}).get("debrief") or {}) if isinstance(e.get("raw"), dict) else {}
            m = inv.match(prev_bot)
            prev_node = raw.get("node") or (m[0] if m else None)
            convo = convo + [f"AI : {prev_bot}"]
        calls.append({"source": "domain_review", "call": f"review:{Path(f).stem}", "split": "test", "rows": rows})
    return calls


def walking(node) -> bool:
    return bool(node) and not node.startswith(NOT_WALKING)


def pick_items(calls, tree, rnd: random.Random, quota: dict, limit: int | None):
    """Sample per head x source x split. Scripts are clean and many: sampled. Live and review lines are all offered."""
    pools = defaultdict(list)
    for c in calls:
        rows = c["rows"]
        for i, r in enumerate(rows):
            n = len(r["rep"].split())
            base = {"source": c["source"], "call": c["call"], "split": c["split"], "turn": i}
            if walking(r["node"]) and n >= 5:                                   # reflect runs on replies of >= 5 words
                pools[("reflect", c["source"], c["split"])].append({**base, "head": "reflect", "node": r["node"],
                                                                    "words": r["rep"]})
            node = tree.node(r["node"]) if walking(r["node"]) else None
            if node is not None and n >= RECAP_MIN_WORDS:
                pools[("summarise", c["source"], c["split"])].append({**base, "head": "summarise", "node": r["node"],
                                                                      "topic": node.topic, "words": r["rep"]})
            # the memory: the conversation through this reply, one of the NEXT three questions (the rep ahead of the bot)
            if walking(r["node"]) and n >= 12:
                for d in (1, 2, 3):
                    if i + d < len(rows) and walking(rows[i + d]["node"]) and tree.asks_for(rows[i + d]["node"]):
                        pools[("restated", c["source"], c["split"])].append({**base, "head": "restated",
                            "node": rows[i + d]["node"], "question": rows[i + d]["bot"], "convo": r["convo"], "ahead": d})
    items = []
    for (head, source, split), pool in sorted(pools.items()):
        rnd.shuffle(pool)
        if head == "summarise":                  # the opener dominates long answers: at most a third of the draw
            n = quota.get((head, source, split), len(pool))
            ob = [p for p in pool if p["node"] == "opener_broad"]
            rest = [p for p in pool if p["node"] != "opener_broad"]
            k = max(n // 3, n - len(rest))
            pool = ob[:k] + rest + ob[k:]
        if head == "restated":                  # one position per call turn: no near-duplicate conversations
            seen, uniq = set(), []
            for p in pool:
                if (p["call"], p["turn"]) not in seen:
                    seen.add((p["call"], p["turn"]))
                    uniq.append(p)
            pool = uniq
        # never two identical inputs within a head
        seen, uniq = set(), []
        for p in pool:
            key = p["words"] if head != "restated" else (p["call"], p["turn"], p["node"])
            if key not in seen:
                seen.add(key)
                uniq.append(p)
        n = quota.get((head, source, split), len(uniq))
        if limit is not None:
            n = min(n, limit)
        items.extend(uniq[:n])
    return items


# ---------------------------------------------------------------- the gates (mirror of Comprehender._speakable)
_NAME = re.compile(r"\b(?:Dr|Doctor|Mr|Mrs|Ms|Miss)\.?\s*[A-Z][a-z]+")
_LEAD = re.compile(r"^\s*(?:noted|got it)\s*[-–—:,.]\s*", re.I)
_CONTENT = re.compile(r"[a-z0-9]+")
_STOP = set("the a an and or but of to in on at for with is are was were be been it that this he she they his her their "
            "them you your we our there so as by from not no yet still just also has have had do does did will would can "
            "could may might one".split())


def clean(text: str, head: str) -> str:
    text = (text or "").strip().strip('"').strip()
    if head == "reflect":
        text = _LEAD.sub("", text)
    text = re.sub(r"\s*(\.\.\.|…)\s*", ", and ", text).rstrip(".").strip()
    if text and head != "summarise":                               # a clause spliced after 'Got it - ' / 'You mentioned'
        first = text.split()[0]
        if not (first.isupper() and len(first) > 1) and first != "I":
            text = text[0].lower() + text[1:]
    return text


def overlap(cand: str, words: str) -> float:
    c = [w for w in _CONTENT.findall(cand.lower()) if w not in _STOP]
    src = set(_CONTENT.findall(words.lower()))
    return sum(1 for w in c if w in src) / max(1, len(c))


class Gate:
    def __init__(self, comp, guard, meter):
        self.comp, self.guard, self.meter = comp, guard, meter

    def __call__(self, head: str, words: str, raw: str) -> dict:
        """-> {text, ok, reason, differs, lead_in, failed}. The rule gates first (free), then the faithfulness check."""
        from callbot.debrief.comprehend import _attributes
        text = clean(raw, head)
        out = {"text": text, "raw": raw, "ok": False, "reason": "", "differs": "", "lead_in": "", "failed": False}
        if not text:
            out["reason"] = "empty"
        elif "?" in text:
            out["reason"] = "question"
        elif len(text.split()) > LIMITS[head]:
            out["reason"] = f"too_long_{len(text.split())}w"
        elif head != "summarise" and _attributes(text):
            out["reason"] = "attribution_regex"
        elif _NAME.search(text):
            out["reason"] = "names_a_person"
        elif self.guard is not None and self.guard(text) != text:
            out["reason"] = "compliance_guard"
        if out["reason"]:
            return out
        if not self.meter.room("teacher", 1):
            out["reason"], out["failed"] = "budget", True
            return out
        _TL.failed = False
        got = self.comp._check(words, text, self.comp._memory)
        if getattr(_TL, "failed", False) or not (got.outcome or "").strip():
            out["reason"], out["failed"] = "check_failed_call", True
            return out
        out["differs"], out["lead_in"] = (got.differs or "").strip(), (got.lead_in or "").strip()
        if out["lead_in"]:
            out["reason"] = "attributes_lead_in"
        elif got.outcome.strip().upper() != "FAITHFUL":
            out["reason"] = "unfaithful"
        else:
            out["ok"] = True
        return out


# ---------------------------------------------------------------- the three heads
class Builder:
    def __init__(self, args):
        from callbot.config import Settings
        from callbot.container import build_system
        from callbot.debrief.comprehend import Comprehender
        from callbot.debrief.tree import DebriefTree
        from callbot.llm.factory import build_llm_from_settings
        st = Settings()
        self.meter = Meter(args.budget, args.gen_budget)
        self.tree = DebriefTree.load()
        self.small = Counted(build_llm_from_settings(st, "small"), "teacher", self.meter)
        self.cls = Counted(build_llm_from_settings(st, "classifier"), "teacher", self.meter)
        self.mem = Counted(build_llm_from_settings(st, "memory"), "teacher", self.meter)
        self.large = Counted(build_llm_from_settings(st, "large"), "gen", self.meter)
        self.guard = build_system(st).compliance.guard_output
        self.comp = Comprehender(self.cls, self.tree, cache_path=str(CACHE / "readings.jsonl"), speaker=self.small,
                                 guard=self.guard, memory=self.mem)
        self.gen = GenCache(CACHE / "gen.jsonl")
        self.gate = Gate(self.comp, self.guard, self.meter)
        self.models = {"small": st.model_for("small"), "classifier": st.model_for("classifier"),
                       "memory": st.model_for("memory"), "large": st.model_for("large")}
        self._sum_prompts: dict[str, str] = {}

    # the prompt `summarise` builds, captured from the method itself (no copy of it lives here)
    def summarise_system(self, topic: str) -> str:
        if topic not in self._sum_prompts:
            from callbot.debrief import comprehend as C

            class Grab:
                model_id = "grab"
                system = ""

                def complete(self, system="", **kw):
                    Grab.system = system
                    raise RuntimeError("captured")
            before = dict(C.FAILURES)
            C.Comprehender(Grab(), self.tree, cache_path=None).summarise(topic, "x")
            C.FAILURES.update(before)                           # the capture is not a failed model call
            self._sum_prompts[topic] = Grab.system
        return self._sum_prompts[topic]

    def candidates(self, it: dict, use_large: bool) -> list[dict]:
        """Generate and gate the candidates for one item. Returns [{generator, attempt, gate..., words}]"""
        head, out = it["head"], []
        if head == "reflect":
            user = f"The rep said: \"{it['words']}\""
            gens = [("primary", self.small, 0)] + ([("large", self.large, 0)] if use_large else [])
            for tag, llm, att in gens:
                kind = "gen" if tag == "large" else "teacher"
                if not self.meter.room(kind, 1):
                    continue
                raw = self.gen.get(llm, self.comp._reflect_system, user)
                if raw is None:
                    out.append({"generator": llm.model_id, "attempt": att, "failed": True, "reason": "gen_failed_call"})
                    continue
                out.append({"generator": llm.model_id, "attempt": att, "words": it["words"], **self.gate(head, it["words"], raw)})
        elif head == "summarise":
            system = self.summarise_system(it["topic"])
            user = f"The rep said: \"{it['words']}\""
            for att in range(2):                                   # production: a second try only when the first fails
                if not self.meter.room("teacher", 2):
                    break
                raw = self.gen.get(self.cls, system, user, salt=f"attempt{att}:")
                if raw is None:
                    out.append({"generator": self.cls.model_id, "attempt": att, "failed": True, "reason": "gen_failed_call"})
                    break
                g = {"generator": self.cls.model_id, "attempt": att, "words": it["words"], **self.gate(head, it["words"], raw)}
                out.append(g)
                if g["ok"] or g.get("failed"):
                    break
            if use_large and self.meter.room("gen", 1):
                raw = self.gen.get(self.large, system, user)
                if raw is None:
                    out.append({"generator": self.large.model_id, "attempt": 0, "failed": True, "reason": "gen_failed_call"})
                else:
                    out.append({"generator": self.large.model_id, "attempt": 0, "words": it["words"],
                                **self.gate(head, it["words"], raw)})
        else:
            out.extend(self.heard(it, self.mem, "teacher"))
            if use_large:
                out.extend(self.heard(it, self.large, "gen"))
        return out

    def heard(self, it: dict, llm, kind: str) -> list[dict]:
        """HEARD_SYSTEM exactly as `hear` asks it; rep_words must be the rep's own (production's proof), then `restated`
        through the `_speakable` gates. The M8 input is the proved rep_words (+ the topic)."""
        from callbot.debrief.comprehend import HEARD_SYSTEM, _all_in
        from callbot.debrief.record import HeardReading
        if not self.meter.room(kind, 1):
            return []
        node_id = it["node"]
        node, parts = self.tree.node(node_id), self.tree.parts(node_id)
        about = (f"Conversation so far:\n" + "\n".join(it["convo"]) + f"\n\nThe question is about: {node.topic if node else ''}\n"
                 f"As worded: \"{it['question']}\"\nWhat it asks for: {self.tree.asks_for(node_id)}")
        if parts:
            about += ("\nIts PARTS (still_missing = the ids of the parts the rep has NOT given yet, e.g. 'site'):\n"
                      + "\n".join(f"  {pid}: {p.get('asks_for', '')}" for pid, p in parts.items()))
        user = about + "\n\nReturn the JSON."
        if llm is self.mem:
            _TL.failed = False
            got = self.comp._call(HEARD_SYSTEM, user, HeardReading, self.mem)
            if getattr(_TL, "failed", False):
                return [{"generator": llm.model_id, "attempt": 0, "failed": True, "reason": "gen_failed_call"}]
            got = got.model_dump()
        else:
            got = self.gen.get(llm, HEARD_SYSTEM, user, HeardReading)
            if got is None:
                return [{"generator": llm.model_id, "attempt": 0, "failed": True, "reason": "gen_failed_call"}]
        rep_said = " ".join(line[4:] for line in it["convo"] if line.startswith("REP:"))
        words, gives = (got.get("rep_words") or "").strip(), (got.get("gives") or "").strip().upper()
        if not words or gives not in ("PART", "ALL"):
            return [{"generator": llm.model_id, "attempt": 0, "nothing_heard": True}]
        if not _all_in(words, rep_said):
            return [{"generator": llm.model_id, "attempt": 0, "words": words, "text": got.get("restated", ""),
                     "raw": got.get("restated", ""), "ok": False, "reason": "rep_words_not_proved", "differs": "",
                     "lead_in": "", "failed": False}]
        return [{"generator": llm.model_id, "attempt": 0, "words": words, "gives": gives,
                 **self.gate("restated", words, got.get("restated", ""))}]


def model_input(it: dict, words: str) -> dict:
    if it["head"] == "reflect":
        return {"task": "reflect", "words": words}
    return {"task": it["head"], "topic": it.get("topic") or "", "words": words}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--limit", type=int, default=None, help="at most N items per head x source x split (quick run)")
    ap.add_argument("--budget", type=int, default=2900, help="teacher calls (gpt-5.4-mini / -nano)")
    ap.add_argument("--gen-budget", type=int, default=290, help="gpt-5.4 calls")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--seed", type=int, default=8)
    args = ap.parse_args()

    from callbot.debrief import comprehend as C
    from callbot.debrief.inventory import Inventory
    b = Builder(args)
    calls = load_sources(b.tree, Inventory.load())
    quota = {
        ("reflect", "domain_script", "train"): 230, ("reflect", "domain_script", "val"): 30, ("reflect", "domain_script", "test"): 50,
        ("reflect", "live_dev", "train"): 70, ("reflect", "live_dev", "test"): 25, ("reflect", "domain_review", "test"): 30,
        ("summarise", "domain_script", "train"): 200, ("summarise", "domain_script", "val"): 25, ("summarise", "domain_script", "test"): 45,
        ("summarise", "live_dev", "train"): 35, ("summarise", "live_dev", "test"): 12, ("summarise", "domain_review", "test"): 10,
        ("restated", "domain_script", "train"): 230, ("restated", "domain_script", "val"): 25, ("restated", "domain_script", "test"): 45,
        ("restated", "live_dev", "train"): 50, ("restated", "live_dev", "test"): 18, ("restated", "domain_review", "test"): 20,
    }
    rnd = random.Random(args.seed)
    items = pick_items(calls, b.tree, rnd, quota, args.limit)
    for k, it in enumerate(items):
        it["id"] = f"m8-{it['head']}-{k:05d}"
    # gpt-5.4 second candidates: spread over heads and splits, off-script sources first
    order = sorted(range(len(items)), key=lambda k: (items[k]["source"] == "domain_script", rnd.random()))
    n_large = args.gen_budget
    large_ids = set(order[:n_large])
    print(f"{len(items)} items: {Counter(it['head'] for it in items)}; gpt-5.4 candidates for up to {len(large_ids)}")

    done = [0]
    lock = threading.Lock()

    def work(k):
        it = items[k]
        try:
            res = b.candidates(it, k in large_ids)
        except Exception as exc:                                  # never let one item stop the run
            res = [{"generator": "?", "failed": True, "reason": f"error:{type(exc).__name__}"}]
        with lock:
            done[0] += 1
            if done[0] % 50 == 0:
                print(f"  {done[0]}/{len(items)}  calls {dict(b.meter.n)}  failed {dict(b.meter.failed)}", flush=True)
        return res

    with ThreadPoolExecutor(args.workers) as pool:
        results = list(pool.map(work, range(len(items))))

    rows, rejected, review = [], [], []
    stats = {"per_split_head_label": Counter(), "per_source": Counter(), "per_label_source": Counter(),
             "reject_reasons": Counter(), "candidates": Counter(), "accepted_candidates": Counter()}
    rare = Counter()
    for it, res in zip(items, results):
        kept_texts = set()
        for g in res:
            if g.get("failed"):
                stats["reject_reasons"]["dropped_failed_call:" + g.get("reason", "")] += 1
                continue
            if g.get("nothing_heard"):
                stats["reject_reasons"]["heard_nothing"] += 1
                continue
            stats["candidates"][(it["head"], g["generator"])] += 1
            inp = model_input(it, g["words"])
            base = {"model": MODEL, "head": it["head"], "input": inp, "source": it["source"],
                    "source_id": f"{it['call']}#t{it['turn']}" + (f"->{it['node']}" if it["head"] == "restated" else ""),
                    "split": it["split"]}
            if g["ok"]:
                if g["text"].lower() in kept_texts:
                    continue
                kept_texts.add(g["text"].lower())
                stats["accepted_candidates"][(it["head"], g["generator"])] += 1
                row = {"id": f"{it['id']}-{len(kept_texts)}", **base, "label": g["text"],
                       "label_source": f"teacher_{g['generator']}+gate_{b.models['memory']}_check",
                       "meta": {"node": it["node"], "generator": g["generator"], "attempt": g["attempt"],
                                **({"ahead": it["ahead"], "gives": g.get("gives")} if it["head"] == "restated" else {})}}
                rows.append(row)
                n_words = len(g["text"].split())
                stats["per_split_head_label"][f"{it['split']}|{it['head']}|{'<=7w' if n_words <= 7 else '8-14w' if n_words <= 14 else '15-20w'}"] += 1
                stats["per_source"][f"{it['source']}|{it['split']}"] += 1
                stats["per_label_source"][row["label_source"]] += 1
                if it["source"] != "domain_script":
                    rare[f"accepted_off_script|{it['head']}"] += 1
                for tag, rx in RARE.items():
                    if rx.search(g["words"]):
                        rare[f"accepted_input_{tag}|{it['head']}"] += 1
            else:
                stats["reject_reasons"][re.sub(r"_\d+w$", "", g["reason"])] += 1
                rejected.append({"id": f"{it['id']}-x{len(rejected)}", **base, "candidate": g["text"], "raw": g.get("raw", ""),
                                 "generator": g["generator"], "attempt": g.get("attempt", 0), "reason": g["reason"],
                                 "differs": g.get("differs", ""), "lead_in": g.get("lead_in", ""), "node": it["node"]})
                ov = overlap(g["text"], g["words"])
                borderline = ((g["reason"] == "unfaithful" and ov >= 0.8)
                              or (g["reason"] == "attribution_regex" and g["text"].lower().startswith("you "))
                              or (g["reason"].startswith("too_long") and len(g["text"].split()) <= LIMITS[it["head"]] + 4))
                if borderline:
                    review.append({"id": rejected[-1]["id"], "head": it["head"], "split": it["split"],
                                   "input_summary": (f"[{it.get('topic', '')}] " if it["head"] != "reflect" else "") + g["words"][:300],
                                   "rule_label": "REJECT:" + g["reason"], "teacher_label": g["text"],
                                   "why": (f"faithfulness check said '{g['differs'][:160]}' but {ov:.0%} of the content words are the rep's own"
                                           if g["reason"] == "unfaithful" else
                                           "HEARD_SYSTEM's own example starts with 'you' ('you are not sure of the date'); the attribution regex drops it"
                                           if g["reason"] == "attribution_regex" else
                                           "only a few words over the M8 limit; production allows more")})
        src_words = it.get("words") or " ".join(x[4:] for x in it.get("convo", []) if x.startswith("REP:"))
        for tag, rx in RARE.items():
            if rx.search(src_words):
                rare[f"sampled_input_{tag}|{it['head']}"] += 1

    OUT.mkdir(parents=True, exist_ok=True)
    for split in ("train", "val", "test"):
        with (OUT / f"{split}.jsonl").open("w", encoding="utf-8") as f:
            for r in rows:
                if r["split"] == split:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")
    with (OUT / "rejected.jsonl").open("w", encoding="utf-8") as f:
        for r in rejected:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    with (OUT / "review.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["id", "head", "split", "input_summary", "rule_label", "teacher_label", "why"])
        w.writeheader()
        w.writerows(review)

    n_cand = sum(stats["candidates"].values())
    n_acc = sum(stats["accepted_candidates"].values())
    acc = {f"{h}|{g}": f"{stats['accepted_candidates'][(h, g)]}/{n}" for (h, g), n in sorted(stats["candidates"].items())}
    summary = {
        "items_sampled": len(items), "items_by_head": dict(Counter(it["head"] for it in items)),
        "rows": {s: sum(1 for r in rows if r["split"] == s) for s in ("train", "val", "test")},
        "rows_by_split_head": dict(Counter(f"{r['split']}|{r['head']}" for r in rows)),
        "per_split_head_label": dict(sorted(stats["per_split_head_label"].items())),
        "per_source": dict(stats["per_source"]), "per_label_source": dict(stats["per_label_source"]),
        "acceptance": {"all": f"{n_acc}/{n_cand} = {100 * n_acc / max(1, n_cand):.1f}%", **acc},
        "reject_reasons": dict(stats["reject_reasons"].most_common()),
        "rejected_rows": len(rejected), "review_rows": len(review), "rare": dict(rare),
        "teacher_calls_used": b.meter.n["teacher"], "generation_calls_used": b.meter.n["gen"],
        "failed_calls": dict(b.meter.failed), "comprehend_FAILURES": {k: C.FAILURES[k] for k in ("n", "calls")},
        "models": b.models, "budget": {"teacher": args.budget, "gen": args.gen_budget},
    }
    (OUT / "stats.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, indent=1, ensure_ascii=False))
    print(C.failure_report(), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
