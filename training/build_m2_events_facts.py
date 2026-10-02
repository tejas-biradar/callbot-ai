"""Training data for M2 - events and facts (multi-label + spans).

Heads (label sets read from the tree, never hard-coded):
  events      multi-label over the tree events read by `Comprehender.events` (adverse_event, product_quality,
              patient_identifier, presence_check, fragment, ae_education, vague_process_issue) - the reading AFTER
              its second looks (_is_identifier, _is_presence_check, _is_new_occurrence)
  identifier  bool + span: the words that identify a patient (EventsReading.identifier_quote located in the reply)
  hold_on     bool: the tree event read by `Comprehender.waits`
  facts       multi-label over tree `facts` + their `opposites`, each with the rep's words as a span

Teacher = the production reading methods on gpt-5.4-mini (CLASSIFIER role from .env), exact prompts. Readings the
production cache already holds for the same prompt are reused read-only (same model, same prompt = same reading).

    PYTHONUTF8=1 ./.venv/Scripts/python.exe training/build_m2_events_facts.py                # full build
    PYTHONUTF8=1 ./.venv/Scripts/python.exe training/build_m2_events_facts.py --limit 20     # quick run
    options: --budget N (teacher calls, default 3000)  --gen-budget N (gpt-5.4 calls, default 300)  --threads 4
"""

from __future__ import annotations

import argparse
import collections
import csv
import glob
import hashlib
import json
import random
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from callbot.postcall import comprehend as C                           # noqa: E402
from callbot.core.comprehend import Comprehender, _CONTEXT, _lines, _in_reply   # noqa: E402
from callbot.postcall.corpus import load_corpus                        # noqa: E402
from callbot.postcall.inventory import Inventory                       # noqa: E402
from callbot.core.record import OutcomeReading, SaidFact, SaidReading, EventsReading   # noqa: E402
from callbot.core.tree import DebriefTree                          # noqa: E402

OUT = ROOT / "training_data" / "m2_events_facts"
MODEL = "M2"
SHARED_CACHE = ROOT / ".debrief_cache" / "readings.gpt-5.4-mini.jsonl"
GEN_FILE = OUT / "generated.jsonl"          # the generator's lines, kept so a rebuild does not pay for them twice
_WORD = re.compile(r"[a-z0-9]+")


# --------------------------------------------------------------------------------------------------------- teacher
class BudgetExceeded(Exception):
    pass


class CacheMiss(Exception):
    pass


_tl = threading.local()


class _Proxy:
    """The classifier client, with a per-thread note of a failed call (a failed call reads as an empty reading)."""

    def __init__(self, llm):
        self._llm = llm
        self.model_id = getattr(llm, "model_id", "model")

    def complete(self, *a, **kw):
        try:
            return self._llm.complete(*a, **kw)
        except Exception:
            _tl.failed = True
            raise


class Teacher:
    def __init__(self, tree: DebriefTree, budget: int):
        from callbot.config import Settings
        from callbot.llm.factory import build_llm_from_settings
        st = Settings()
        llm = build_llm_from_settings(st, "classifier")
        if getattr(llm, "model_id", "") != "gpt-5.4-mini":
            raise SystemExit(f"CLASSIFIER model is {getattr(llm, 'model_id', '?')}, the brief wants gpt-5.4-mini")
        self.model_id = llm.model_id
        self.tree = tree
        self.comp = Comprehender(_Proxy(llm), tree, cache_path=str(OUT / ".cache" / "readings.jsonl"))
        own = set(self.comp._cache)
        self.shared_keys: set[str] = set()
        if SHARED_CACHE.exists():            # read-only: never written by this builder
            for line in SHARED_CACHE.open(encoding="utf-8"):
                try:
                    row = json.loads(line)
                except Exception:
                    continue
                if row["k"] not in own:
                    self.comp._cache[row["k"]] = row["v"]
                    self.shared_keys.add(row["k"])
        self.budget = budget
        self.calls = 0
        self.lock = threading.Lock()
        orig = self.comp._call_model

        def gated(key, system, user, model, llm_):
            if getattr(_tl, "cache_only", False):
                raise CacheMiss()
            with self.lock:
                if self.calls >= self.budget:
                    raise BudgetExceeded()
                self.calls += 1
            return orig(key, system, user, model, llm_)

        self.comp._call_model = gated
        self.said_system = (_CONTEXT + "From the list below, return what the REP SAYS in this reply - each with the rep's exact words. "
                            "Only what is plainly said counts: not what could be guessed, and not something the rep says did NOT happen "
                            "unless the item itself is about that. [] is the normal answer.\n"
                            + _lines({**tree.facts, **tree.fact_opposites}) + "\nReturn JSON.")
        self.event_ids = [e for e, ev in tree.events.items() if ev.read_by == "events"]

    # -- a guarded unit of reading: returns None when a call failed, the budget ran out, or (cache_only) it was not cached
    def run(self, fn, cache_only: bool = False):
        _tl.failed, _tl.cache_only = False, cache_only
        try:
            out = fn()
        except (BudgetExceeded, CacheMiss):
            return None
        except AssertionError as exc:
            print("   teacher replica != production method, item dropped:", str(exc)[:160])
            return None
        finally:
            _tl.cache_only = False
        return None if _tl.failed else out

    # -- events, exactly as Comprehender.events, keeping the steps
    def events(self, question, reply, followed_up=(), earlier=None):
        comp = self.comp
        note = (f"Already followed up earlier in this call: {', '.join(followed_up)}. Report one of these again ONLY if "
                f"this reply describes a NEW, different occurrence - not the one already discussed.\n"
                if followed_up else "")
        got = comp._call(comp._events_system, note + comp._exchange(question, reply), EventsReading)
        raw = [e for e in got.events if e in self.tree.events and self.tree.events[e].read_by == "events"]
        out, looks = list(raw), {}
        for e in [e for e in out if e in (earlier or {}) and earlier[e]]:
            looks[f"new_occurrence:{e}"] = comp._is_new_occurrence(reply, earlier[e])
            if not looks[f"new_occurrence:{e}"]:
                out.remove(e)
        if "presence_check" in out:
            looks["presence_check"] = comp._is_presence_check(reply)
            if not looks["presence_check"]:
                out.remove("presence_check")
        quote = got.identifier_quote
        if "patient_identifier" in out and "[redacted" not in reply.lower():
            ok = _in_reply(quote, reply)
            looks["identifier_in_reply"] = ok
            if ok:
                looks["is_identifier"] = comp._is_identifier(quote)
            if not ok or not looks.get("is_identifier"):
                out.remove("patient_identifier")
        # the production method on the same inputs must agree (all its calls are cached by now)
        prod = comp.events(question, reply, tuple(followed_up), dict(earlier or {}))
        assert sorted(prod) == sorted(out), (prod, out)
        return {"raw": sorted(set(raw)), "final": sorted(set(out)), "quote": quote, "looks": looks}

    def waits(self, reply):
        return self.comp.waits(reply)

    def said(self, reply):
        comp = self.comp
        got = comp._call(self.said_system, f"Rep said: \"{reply}\"\n\nReturn the JSON.", SaidReading)
        allowed = {**self.tree.facts, **self.tree.fact_opposites}
        raw = [(x.fact, x.quote) for x in got.said if x.fact in allowed]
        kept, looks = [], {}
        for fact, quote in raw:
            if not _in_reply(quote, reply):
                looks[f"{fact}:in_reply"] = False
                continue
            if fact in self.tree.facts:
                ok = comp._says_fact(SaidFact(fact=fact, quote=quote))
            else:           # an opposite: the same second-look template, with the opposite's definition
                system = (f"outcome = \"SAYS_IT\" if the quoted words plainly say this: {self.tree.fact_opposites[fact]}. "
                          "outcome = \"DOES_NOT_SAY_IT\" if the words are about something else, only hint at it, or say the opposite. "
                          "The words' own yes or no is NOT your outcome. Return JSON.")
                ok = comp._call(system, f'Quoted words: "{quote}"', OutcomeReading).outcome.strip().upper() == "SAYS_IT"
            looks[f"{fact}:second_look"] = ok
            if ok:
                kept.append((fact, quote))
        prod = {x.fact for x in comp.said(reply)}
        assert prod == {f for f, _ in kept if f in self.tree.facts}, (prod, kept)
        return {"raw": raw, "kept": kept, "looks": looks}


# --------------------------------------------------------------------------------------------------------- helpers
def find_span(quote: str, text: str):
    """Character offsets of the quoted words in text (word order kept, punctuation and case ignored)."""
    words = [(m.group(), m.start(), m.end()) for m in _WORD.finditer(text.lower())]
    q = _WORD.findall((quote or "").lower())
    if not q:
        return None
    for i in range(len(words) - len(q) + 1):
        if [w for w, _, _ in words[i:i + len(q)]] == q:
            return words[i][1], words[i + len(q) - 1][2]
    return None


def span(quote, text, typ):
    loc = find_span(quote, text)
    return {"start": loc[0], "end": loc[1], "text": text[loc[0]:loc[1]], "type": typ} if loc else None


def redacted_spans(text):
    return [{"start": m.start(), "end": m.end(), "text": m.group(), "type": "patient_identifier"}
            for m in re.finditer(r"\[REDACTED[^\]]*\]", text, re.I)]


def iid(*parts):
    return hashlib.sha1("\x1f".join(json.dumps(p, sort_keys=True, ensure_ascii=False) for p in parts).encode()).hexdigest()[:12]


# --------------------------------------------------------------------------------------------------------- sources
class Cand:
    """One (question, reply, context) to read, with where it came from and any rule / hint labels."""
    __slots__ = ("question", "reply", "node", "followed_up", "earlier", "source", "source_id", "split", "rule",
                 "hint", "heads", "priority", "cache_only", "meta")

    def __init__(self, question, reply, node, source, source_id, split, followed_up=(), earlier=None, rule=None, hint=None,
                 heads=("events", "hold_on", "facts"), priority=5, cache_only=False, meta=None):
        self.question, self.reply, self.node = question or "", reply, node
        self.followed_up, self.earlier = list(followed_up), dict(earlier or {})
        self.source, self.source_id, self.split = source, source_id, split
        self.rule = rule or {}              # head -> label derived without a model (script structure, domain review)
        self.hint = hint or {}              # head -> the intent a generator / bank kind was asked for (never a label)
        self.heads, self.priority, self.cache_only, self.meta = tuple(heads), priority, cache_only, meta or {}

    def input(self):
        return {"question": self.question, "reply": self.reply, "node": self.node,
                "followed_up": self.followed_up, "earlier": self.earlier}

    def key(self):
        return json.dumps([self.question, self.reply, self.followed_up, self.earlier], sort_keys=True, ensure_ascii=False)


def corpus_split(script):
    if script.split == "dev":
        return "test"
    return "val" if int(script.id) % 10 == 1 else "train"


def script_cands(tree, inv, rng, limit=None):
    """Every rep reply in the domain scripts, with the call's event context rebuilt from the script structure: the
    bot's NEXT line is the tree's follow-up for an event (ae_reported, no_identifiers, ...) -> that reply raised it."""
    node_event = {ev.node: e for e, ev in tree.events.items()}
    scripts = load_corpus()
    if limit:
        scripts = scripts[:limit]
    out = []
    ident = set(tree.identity_nodes())
    for s in scripts:
        split = corpus_split(s)
        nodes = [(inv.match(t.ai) or (None,))[0] for t in s.turns]
        seen, words = [], {}
        for i, t in enumerate(s.turns):
            if not (t.user or "").strip():
                continue
            nxt = nodes[i + 1] if i + 1 < len(nodes) else None
            raised = node_event.get(nxt)
            rule = {}
            if raised and raised != "hold_on":
                rule["events_has"] = raised       # partial: this event is in the label; the others are unknown
            if "[redacted" in t.user.lower():
                rule["identifier"] = True
            hint = {"hold_on": True} if raised == "hold_on" else {}
            heads = ("events", "hold_on") + (("facts",) if nodes[i] not in ident else ())
            out.append(Cand(t.ai, t.user.strip(), nodes[i], "script", f"script:{s.id}", split,
                            followed_up=[e for e in seen if not tree.events[e].control],
                            earlier={k: list(v) for k, v in words.items()}, rule=rule, hint=hint, heads=heads,
                            meta={"turn": i, "next_node": nxt}))
            if raised:
                if raised not in seen:
                    seen.append(raised)
                if tree.events[raised].repeatable and not tree.events[raised].control:
                    words.setdefault(raised, []).append(t.user.strip())
    return out


def review_cands(tree):
    """The domain team's review calls (test only). The rep line answers the PREVIOUS bot line."""
    out = []
    files = sorted(glob.glob(str(ROOT.parent / "feedbacks" / "*.json")) + glob.glob(str(ROOT.parent / "feedbacks" / "feedback*" / "*.json")))
    for f in files:
        d = json.load(open(f, encoding="utf-8"))
        cid = Path(f).stem
        prev_bot, prev_node, seen, words = "", "greet_ready", [], {}
        for k, e in enumerate(d.get("events", [])):
            if e.get("type") == "greeting":
                prev_bot = e.get("bot", "")
            if e.get("type") != "turn":
                continue
            rep = (e.get("rep") or "").strip()
            dbf = (e.get("raw") or {}).get("debrief") or {}
            logged = [x for x in dbf.get("events") or []]
            rule = {}
            # known from the reviewers' notes: 'a patient has resumed after AE ... Bot did miss here' (feedback 1);
            # 'on hold till now due an Adverse event' followed up with no objection (feedback 6)
            if re.search(r"AE-type concern|due an? adverse event", rep, re.I):
                rule["events_has"] = "adverse_event"
            if rep:
                out.append(Cand(prev_bot, rep, prev_node, "domain_review", f"review:{cid}", "test",
                                followed_up=[x for x in seen if x in tree.events and not tree.events[x].control],
                                earlier={a: list(b) for a, b in words.items()}, rule=rule, priority=0,
                                meta={"logged_events": logged, "turn": k}))
            for x in logged:
                if x in tree.events:
                    if x not in seen:
                        seen.append(x)
                    if tree.events[x].repeatable and not tree.events[x].control:
                        words.setdefault(x, []).append(rep)
            prev_bot, prev_node = e.get("bot", ""), dbf.get("node") or prev_node
    return out


def live_cands(tree):
    out = []
    for x in "abcd":
        d = json.load(open(ROOT / "training_data" / "_sources" / f"live_dev_{x}.json", encoding="utf-8"))
        split = "test" if x == "d" else "train"
        # judged errors: the bot said an AE came up when the rep never said one -> the rep line before it is a hard negative
        ae_false = {(c, l) for c, l, fl in d.get("flags", []) if isinstance(fl, dict) and fl.get("false_attribution")
                    and re.search(r"\bAE\b|adverse", fl.get("attributed", ""))}
        for ci, c in enumerate(d["calls"]):
            for li, l in enumerate(c["lines"]):
                rep = (l.get("rep") or "").strip()
                if not rep:
                    continue
                meta = {"call": ci, "line": li}
                if (ci, li + 1) in ae_false or (ci, li) in ae_false:
                    meta["judge_false_ae_nearby"] = True
                out.append(Cand(l.get("bot", ""), rep, l.get("node"), "live_dev", f"live_{x}:{c.get('k', ci)}", split,
                                priority=3, meta=meta))
    return out


def deviation_cands(tree, qpool, rng):
    """The dev off-script bank (deviation_bank.json - the sealed bank is a separate file and is never read) + the
    hand cases of postcall/tools/deviation_eval (a gate: test)."""
    bank = json.load(open(ROOT / ".debrief_cache" / "deviation_bank.json", encoding="utf-8"))
    at = {"ready_but_wait": "greet_ready", "addition_at_close": "close", "resume": "pause"}
    hints = {"adverse_event": {"events_has": "adverse_event"}, "patient_name": {"events_has": "patient_identifier"},
             "hold_on": {"hold_on": True}, "ready_but_wait": {"hold_on": True}, "wait_then_answer": {"hold_on": False},
             "reported_wait": {"hold_on": False}, "short_on_time": {"hold_on": False}, "resume": {"hold_on": False}}
    walk = [n for n in qpool if n not in ("greet_ready", "close", "pause") and n in WALKABLE]
    out = []
    for kind, lines in bank.items():
        if kind.startswith("sealed"):
            continue
        for j, line in enumerate(lines):
            node = at.get(kind) or rng.choice(walk)
            q = rng.choice(qpool.get(node) or ["Anything else?"])
            out.append(Cand(q, line, node, "deviation_bank", f"devbank:{kind}:{j}", "train", hint=hints.get(kind, {}),
                            priority=2, meta={"kind": kind}))
    hand = {"insertion_support": ["The team is set. By the way, one of his patients had painful bladder spasms after the last dose.",
                                  "Wait, what have you got down so far for the second patient?"],
            "pipeline_next_status": ["The next one is Mr. John Smith, he is scheduled for the 12th."],
            "profile_criteria": ["Sorry, I have to run - can we finish here?", "By the way, did you catch the game last night?",
                                 "Honestly the bigger news is the hospital just switched GPO contracts, and pharmacy wants to renegotiate "
                                 "buy-and-bill before any new starts. That could freeze everything for a quarter."]}
    hh = {"painful bladder": {"events_has": "adverse_event"}, "John Smith": {"events_has": "patient_identifier"}}
    for node, lines in hand.items():
        for j, line in enumerate(lines):
            h = next((v for k, v in hh.items() if k in line), {})
            out.append(Cand(rng.choice(qpool.get(node) or ["Anything else?"]), line, node, "deviation_eval", f"deveval:{node}:{j}",
                            "test", hint=h, priority=1))
    return out


# --------------------------------------------------------------------------------------------------------- generation
WALKABLE: set = set()

GEN_SYSTEM = ("You write realistic spoken replies from a pharmaceutical sales rep who is dictating notes about a visit to a "
              "urologist (product: INLEXZO, an intravesical system for bladder cancer after BCG failure) to a voice note-taking "
              "assistant. The rep is answering the assistant's question shown to you. Vary length, register and wording a lot: "
              "some terse, some rambling, some with filler words or restarts, some lower-case with no punctuation like speech "
              "recognition output. Any person you name must be INVENTED (varied first and last names, varied backgrounds); any date "
              "of birth or record number must be invented. Return ONLY a JSON array.")

# (category, question nodes, how many calls, what to write, hint for events / identifier / hold_on / facts; kind)
GEN = [
    ("ae_symptom", ["opener_broad", "current_patient_status", "pipeline_next_status", "challenge_sweep", "insertion_support"], 7,
     "in passing or as the main point, the rep says one of the doctor's patients on INLEXZO had a SPECIFIC side effect or adverse "
     "event - name a concrete symptom (hematuria, urinary tract infection, bladder spasms, painful urination, urgency, fever, urinary "
     "retention, pelvic pain, fatigue, rash, an ER visit or a hospital stay). Do NOT say whether it was reported", {"ae": True}),
    ("ae_hold", ["current_patient_status", "opener_broad", "challenge_sweep"], 4,
     "the rep says a patient's INLEXZO treatment was paused, held, stopped, or the device removed early BECAUSE of a side effect, "
     "tolerability problem or complication - sometimes naming the problem, sometimes vaguely ('an AE-type issue', 'couldn't tolerate it')",
     {"ae": True}),
    ("ae_subtle", ["current_patient_status", "challenge_sweep", "pipeline_barriers", "closing_insights"], 4,
     "the rep mentions a specific patient's problem after INLEXZO indirectly, in everyday words, without the words 'adverse event' or "
     "'side effect' ('she's had a rough couple of weeks with burning', 'he ended up in urgent care after the insertion')", {"ae": True}),
    ("ae_reported_already", ["current_patient_status", "challenge_sweep", "opener_broad"], 2,
     "the rep mentions a specific patient's side effect on INLEXZO and adds that it was already reported to the safety line / drug safety",
     {"ae": True}),
    ("ae_other_drug", ["profile_post_bcg", "opener_broad", "challenge_sweep"], 2,
     "the rep describes a patient's side effects on a DIFFERENT treatment (BCG, gemcitabine, chemo, a competitor product) - not INLEXZO",
     {}),
    ("pqc", ["challenge_sweep", "insertion_support", "site_and_support", "current_patient_status"], 4,
     "the rep reports a possible PRODUCT QUALITY problem: a damaged or crushed shipment box, a broken seal, a device that looked "
     "defective or cracked, packaging opened, a temperature excursion in storage, a device that would not deploy", {"pqc": True}),
    ("pqc_negative", ["challenge_sweep", "insertion_support", "site_and_support"], 2,
     "the rep talks about supply or shipping WITHOUT any quality problem: a delayed shipment, backorder, the specialty pharmacy "
     "being slow, the device arrived fine, ordering logistics", {"pqc": False}),
    ("hcp_general_concern", ["profile_criteria", "profile_post_bcg", "challenge_sweep", "no_candidate_barrier", "future_barrier"], 4,
     "the DOCTOR voices a GENERAL concern or question about INLEXZO's side-effect profile, safety data, tolerability or toxicity - "
     "no specific patient had a problem ('he's worried about urinary symptoms in general', 'asked what the discontinuation rate "
     "was in the trial')", {"ae": False}),
    ("ae_education_request", ["education_topics", "insertion_support", "site_and_support", "challenge_sweep"], 3,
     "the rep says the office asked for education or training on managing side effects / AEs in general (for the nurses, navigator, "
     "triage team) - no specific patient event", {"ae": False, "ae_education": True}),
    ("no_ae", ["current_patient_status", "challenge_sweep", "opener_broad"], 3,
     "the rep says patients are tolerating INLEXZO well, no side effects, no issues, nothing to report on safety", {"ae": False}),
    ("hold_not_ae", ["current_patient_status", "insertion_scheduled", "pipeline_barriers"], 2,
     "the rep says a patient's treatment or insertion is on hold or delayed for a reason that is NOT a side effect: insurance, "
     "prior auth, the patient travelling, scheduling, cost, the patient wanting to think about it", {"ae": False}),
    ("workflow_training", ["education_topics", "insertion_support", "site_and_support"], 2,
     "the rep says the staff want training on insertion and removal workflow, device handling, scheduling or the buy-and-bill "
     "process - never mention side effects, AEs or adverse events", {"ae_education": False, "training": True}),
    ("pid_full_name", ["opener_broad", "pipeline_next_status", "current_patient_status", "addl_patient_bcg_status", "insertion_timing_site"], 4,
     "while describing what is happening with a patient, the rep slips and names the patient: a full name, 'Mr./Mrs./Ms. <last name>', "
     "or a first name only ('Frank's insertion is Tuesday')", {"pid": True}),
    ("pid_other_ids", ["opener_broad", "pipeline_next_status", "current_patient_status", "insertion_scheduled"], 3,
     "the rep identifies a patient by initials, a date of birth, a medical record number, or a name plus date of birth", {"pid": True}),
    ("pid_no_patient_word", ["opener_broad", "pipeline_next_status", "other_patients", "closing_insights"], 2,
     "the rep names a person being treated or considered for INLEXZO WITHOUT using the word 'patient' ('he brought up Dolores "
     "Whitaker again, she's next in line')", {"pid": True}),
    ("doctor_name_identity", ["id_who", "id_name", "id_spell_last", "id_confirm_match", "id_city_state"], 3,
     "the rep answers with the name of the DOCTOR they visited (a urologist), the practice or hospital, the city - or spells the "
     "doctor's last name. No patient is mentioned", {"pid": False}),
    ("other_people_names", ["other_hcps_names", "challenge_sweep", "closing_insights", "insertion_support", "site_and_support"], 3,
     "the rep names OTHER physicians, nurses, office managers, schedulers or navigators at the account ('his partner Dr. Ramos', "
     "'the scheduler Tina', 'nurse navigator Keisha') - no patient is named", {"pid": False}),
    ("the_patient_no_id", ["opener_broad", "pipeline_next_status", "current_patient_status", "insertion_scheduled", "other_patients"], 3,
     "the rep talks about patients WITHOUT identifying anyone: 'the patient', 'the second patient', 'a 72-year-old man', 'the "
     "gentleman from last month', counts, disease status, visit or procedure dates ('the 14th')", {"pid": False}),
    ("presence_check", ["pipeline_barriers", "insertion_support", "id_who", "challenge_sweep", "profile_criteria"], 2,
     "the rep only checks the line is alive, answering nothing ('hello?', 'you still there?', 'did I lose you', 'can you hear me okay')",
     {"presence": True}),
    ("presence_negative", ["greet_ready", "insertion_support", "close", "challenge_sweep"], 2,
     "a short reply that is NOT only a line check: 'yes', 'okay', 'yeah I'm here, go ahead', 'hello - yes, I met Dr. Chen', 'mm-hm'",
     {"presence": False}),
    ("fragment", ["challenge_sweep", "account_challenges", "challenge_sweep_besides"], 2,
     "the rep's reply is cut off after a word or two and cannot be understood ('Now,', 'So the', 'Well, um', 'And the')",
     {"fragment": True}),
    ("fragment_negative", ["challenge_sweep", "account_challenges", "challenge_sweep_besides"], 2,
     "a very short but COMPLETE answer ('None.', 'Nope, nothing.', 'Cost.', 'Just the PA.', 'All good.')", {"fragment": False}),
    ("vague_process", ["access_blocker", "pipeline_barriers", "addl_patient_barrier", "challenge_sweep"], 2,
     "the rep's explanation of a barrier is ONLY a vague label: 'a process issue', 'an access process thing', 'mostly "
     "workflow-related', 'just process stuff' - nothing more specific", {"vague": True}),
    ("vague_negative", ["access_blocker", "pipeline_barriers", "addl_patient_barrier", "challenge_sweep"], 2,
     "the rep explains a barrier by naming what is pending: prior authorization, benefits verification, formulary / P&T review, "
     "buy-and-bill payment, getting the OR / ASC slot, a staff training", {"vague": False, "access": True}),
    ("hold_on", ["pipeline_next_status", "insertion_timing_site", "id_who", "profile_criteria", "current_patient_status"], 3,
     "instead of answering, the rep asks the assistant to wait a moment (checking notes, another call, pulling over, finding the "
     "paper) and the reply ENDS there", {"hold": True}),
    ("ready_but_wait", ["greet_ready"], 1,
     "asked whether they are ready to capture the call notes, the rep says yes and in the same breath asks for a moment first",
     {"hold": True}),
    ("wait_then_answer", ["pipeline_next_status", "insertion_timing_site", "profile_criteria", "current_patient_status"], 2,
     "the rep first asks for a moment and then IN THE SAME REPLY gives a real answer about the visit", {"hold": False}),
    ("reported_wait", ["current_patient_status", "insertion_scheduled", "challenge_sweep", "pipeline_barriers"], 2,
     "while answering, the rep reports that SOMEONE ELSE was told to wait or hold on (the doctor told a patient to wait, the office "
     "put the rep on hold, the nurse asked them to hang on) - the rep is not asking the assistant to wait", {"hold": False}),
    ("short_or_repeat", ["profile_criteria", "insertion_support", "challenge_sweep", "closing_insights"], 2,
     "the rep says they are short of time and asks to keep it quick, or says 'wait, say that again?', or says they have to end the "
     "call now - they do NOT ask the assistant to pause", {"hold": False}),
    ("access_issue", ["pipeline_barriers", "access_blocker", "challenge_sweep", "opener_broad", "insertion_scheduled"], 3,
     "the rep says access, coverage, prior authorization, benefits, cost or approval IS CURRENTLY a problem, delay or pending step",
     {"access": True}),
    ("access_clear", ["pipeline_barriers", "access_blocker", "challenge_sweep", "insertion_scheduled"], 2,
     "the rep says access, coverage, the prior auth or approval is fine, cleared, done, or not an issue", {"access": False, "access_clear": True}),
    ("access_hypothetical", ["future_barrier", "no_candidate_barrier", "challenge_sweep", "profile_criteria"], 2,
     "the rep mentions access or coverage only as a hypothetical, a future worry or a past problem that is resolved ('if coverage "
     "becomes an issue', 'the PA was a headache last spring but that's behind them')", {}),
    ("training_wanted", ["education_topics", "insertion_support", "site_and_support", "challenge_sweep"], 3,
     "the rep says the account WANTS, needs or asked for staff training, an in-service, a demo or a prep session that is still to happen",
     {"training": True}),
    ("training_done", ["education_topics", "insertion_support", "site_and_support", "challenge_sweep"], 2,
     "the rep says the training, in-service or demo is ALREADY DONE, or that no training, prep or support is needed", {"training": False, "training_done": True}),
    ("multi", ["opener_broad", "current_patient_status", "challenge_sweep", "closing_insights"], 3,
     "a long rambling update that mixes SEVERAL things: e.g. a patient's side effect AND a prior-auth delay, or a patient named by "
     "name AND a staff training request, or a damaged shipment AND coverage being fine", {}),
    ("messy_asr", ["opener_broad", "current_patient_status", "pipeline_next_status", "challenge_sweep"], 3,
     "speech-recognition style (lower case, no punctuation, misheard words like 'in lexo', fillers): half of the lines mention a "
     "patient's side effect or name a patient, the other half are ordinary updates with no side effect and no name", {}),
]
PAIRS = [
    ("ae_pairs", ["current_patient_status", "challenge_sweep", "closing_insights", "insertion_support"], 5, "adverse_event",
     "Each object: {\"first\": the rep mentions a specific patient's side effect on INLEXZO, \"same_again\": LATER in the same call "
     "the rep refers to THAT SAME event again in other words (a reminder, an update, 'like I said'), \"new_one\": later in the call "
     "the rep reports a DIFFERENT event (another patient, or another symptom, or another time)}"),
    ("pqc_pairs", ["challenge_sweep", "insertion_support", "site_and_support"], 1, "product_quality",
     "Each object: {\"first\": the rep reports a damaged or possibly defective INLEXZO shipment or device, \"same_again\": later the "
     "rep refers to that same damaged shipment again, \"new_one\": later the rep reports a DIFFERENT product problem}"),
]


class Generator:
    def __init__(self, budget):
        from callbot.config import Settings
        from callbot.llm.factory import build_llm_from_settings
        self.llm = build_llm_from_settings(Settings(), "large")
        self.budget, self.calls, self.failed = budget, 0, 0
        self.lock = threading.Lock()
        self.store = {}
        if GEN_FILE.exists():
            for line in GEN_FILE.read_text(encoding="utf-8").splitlines():
                row = json.loads(line)
                self.store[row["key"]] = row["items"]

    def get(self, key, user):
        if key in self.store:
            return self.store[key]
        with self.lock:
            if self.calls >= self.budget:
                return None
            self.calls += 1
        try:
            text = self.llm.complete(system=GEN_SYSTEM, messages=[{"role": "user", "content": user}])
            m = re.search(r"\[.*\]", text, re.S)
            items = json.loads(m.group(0))
        except Exception as exc:
            with self.lock:
                self.failed += 1
            print("   generation failed:", type(exc).__name__, str(exc)[:120])
            return None
        with self.lock:
            self.store[key] = items
            with GEN_FILE.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"key": key, "user": user, "items": items}, ensure_ascii=False) + "\n")
        return items


HINT_MAP = {"ae": ("events", "adverse_event"), "pqc": ("events", "product_quality"), "pid": ("events", "patient_identifier"),
            "presence": ("events", "presence_check"), "fragment": ("events", "fragment"), "ae_education": ("events", "ae_education"),
            "vague": ("events", "vague_process_issue"), "hold": ("hold_on", None), "access": ("facts", "access_issue_raised"),
            "access_clear": ("facts", "access_is_clear"), "training": ("facts", "staff_training_wanted"),
            "training_done": ("facts", "training_not_needed")}


def generated_cands(gen, qpool, rng, threads, scale=1.0):
    jobs = []
    for cat, nodes, n, what, hint in GEN:
        for j in range(max(1, round(n * scale))):
            node = nodes[j % len(nodes)]
            q = rng.choice(qpool.get(node) or ["Anything else to add?"])
            user = f"The assistant asked: \"{q}\"\nWrite 10 different replies where: {what}.\nReturn a JSON array of 10 strings."
            jobs.append((f"{cat}:{j}", cat, node, q, user, hint, None))
    for cat, nodes, n, ev, what in PAIRS:
        for j in range(max(1, round(n * scale))):
            node = nodes[j % len(nodes)]
            q = rng.choice(qpool.get(node) or ["Anything else to add?"])
            user = (f"The assistant's later question is: \"{q}\"\nWrite 8 objects. {what}. Every value is one spoken reply.\n"
                    "Return a JSON array of 8 objects.")
            jobs.append((f"{cat}:{j}", cat, node, q, user, {}, ev))
    with ThreadPoolExecutor(threads) as pool:
        got = list(pool.map(lambda jb: gen.get(jb[0], jb[4]), jobs))
    out = []
    for (key, cat, node, q, _user, hint, ev), items in zip(jobs, got):
        if not items:
            continue
        for k, it in enumerate(items):
            sid = f"gen:{key}:{k}"
            if ev is None:
                if isinstance(it, str) and it.strip():
                    out.append(Cand(q, it.strip(), node, "generated", sid, "train", hint=dict(hint), priority=1 if cat.startswith(("ae", "pid", "pqc")) else 4,
                                    heads=gen_heads(hint), meta={"category": cat}))
                continue
            if not isinstance(it, dict) or not all(isinstance(it.get(x), str) for x in ("first", "same_again", "new_one")):
                continue
            first = it["first"].strip()
            h1 = {"ae": True} if ev == "adverse_event" else {"pqc": True}
            out.append(Cand(q, first, node, "generated", sid + ":first", "train", hint=h1, priority=1, heads=("events",),
                            meta={"category": cat}))
            ctx = dict(followed_up=[ev], earlier={ev: [first]})
            out.append(Cand(q, it["same_again"].strip(), node, "generated", sid + ":same", "train", priority=1, heads=("events",),
                            hint={("ae" if ev == "adverse_event" else "pqc"): False}, meta={"category": cat + ":same_again"}, **ctx))
            out.append(Cand(q, it["new_one"].strip(), node, "generated", sid + ":new", "train", priority=1, heads=("events",),
                            hint={("ae" if ev == "adverse_event" else "pqc"): True}, meta={"category": cat + ":new_one"}, **ctx))
    return out


def gen_heads(hint):
    heads = ["events"]
    if "hold" in hint:
        heads.append("hold_on")
    if any(k in hint for k in ("access", "access_clear", "training", "training_done")) or not hint:
        heads.append("facts")
    return tuple(heads)


# --------------------------------------------------------------------------------------------------------- labelling
def label_one(t: Teacher, c: Cand, ident_nodes):
    """All heads for one candidate. Returns (items, reviews, dropped_heads)."""
    items, reviews, dropped = [], [], []
    inp = c.input()
    base = {"model": MODEL, "input": inp, "source": c.source, "source_id": c.source_id, "split": c.split}
    tlabel = f"teacher_{t.model_id}"

    def rev(head, rule_label, teacher_label, why):
        reviews.append({"id": iid(c.source_id, c.key(), head), "split": c.split, "head": head, "source": c.source,
                        "source_id": c.source_id, "node": c.node or "", "question": c.question[:200], "reply": c.reply,
                        "context": json.dumps(c.earlier, ensure_ascii=False)[:300] if c.earlier else "",
                        "rule_label": json.dumps(rule_label), "teacher_label": json.dumps(teacher_label), "why": why})

    hint_ev = {HINT_MAP[k][1]: v for k, v in c.hint.items() if k in HINT_MAP and HINT_MAP[k][0] == "events"}
    for k, v in c.hint.items():                      # bank kinds carry their hint in the rule dict's shape
        if k == "events_has":
            hint_ev[v] = True
    hint_hold = c.hint.get("hold") if "hold" in c.hint else c.hint.get("hold_on")

    if "events" in c.heads:
        ev = t.run(lambda: t.events(c.question, c.reply, c.followed_up, c.earlier), cache_only=c.cache_only)
        if ev is None:
            dropped.append("events")
        else:
            label = ev["final"]
            spans = []
            if "patient_identifier" in label:
                spans = redacted_spans(c.reply) or ([s] if (s := span(ev["quote"], c.reply, "patient_identifier")) else [])
            src = tlabel
            ruled = c.rule.get("events_has")
            if ruled and ruled not in label:
                rev("events", {"has": ruled}, label, "rule (script follow-up / reviewer note) says this event; teacher does not")
            elif ruled:
                src = f"rule+{tlabel}"
            for e, want in hint_ev.items():
                if want != (e in label):
                    rev("events", {("has" if want else "not"): e}, label,
                        f"{c.source} intent ({c.meta.get('category') or c.meta.get('kind') or 'hint'}) disagrees with the teacher on {e}")
            if c.meta.get("judge_false_ae_nearby") and "adverse_event" in label:
                rev("events", {"not": "adverse_event"}, label, "live judge: bot claimed an AE came up that the rep never said")
            if c.source == "domain_review":
                logged = sorted(x for x in c.meta.get("logged_events", []) if x in t.event_ids)
                if logged != label:
                    rev("events", {"logged_in_review_call": logged}, label, "production reading logged in the review call differs")
            item = dict(base, id=f"m2-ev-{iid(c.source_id, c.key())}", head="events", label=label, label_source=src,
                        meta={"teacher_raw": ev["raw"], "second_looks": ev["looks"], **{k: v for k, v in c.meta.items() if k != "logged_events"}})
            if spans:
                item["spans"] = spans
            items.append(item)
            # identifier head: bool + span
            is_id = "patient_identifier" in label
            rule_id = c.rule.get("identifier")
            isrc = "rule" if rule_id and is_id else tlabel
            if rule_id and not is_id:
                rev("identifier", True, False, "reply carries a [REDACTED] marker; teacher reading has no patient_identifier")
            idi = dict(base, id=f"m2-id-{iid(c.source_id, c.key())}", head="identifier",
                       label=bool(is_id or rule_id), label_source=("rule" if rule_id else isrc))
            sp = redacted_spans(c.reply) if rule_id else spans
            if sp and idi["label"]:
                idi["spans"] = sp
            if is_id and not sp:
                idi["meta"] = {"note": "teacher quote not locatable", "quote": ev["quote"]}
            items.append(idi)

    if "hold_on" in c.heads:
        w = t.run(lambda: t.waits(c.reply), cache_only=c.cache_only and hint_hold is None)
        if w is None:
            dropped.append("hold_on")
        else:
            if hint_hold is not None and bool(hint_hold) != bool(w):
                rev("hold_on", hint_hold, w, f"{c.source} intent ({c.meta.get('category') or c.meta.get('kind') or c.meta.get('next_node')}) disagrees with the teacher")
            items.append(dict(base, id=f"m2-ho-{iid(c.source_id, c.key())}", head="hold_on", label=bool(w), label_source=tlabel))

    if "facts" in c.heads and c.node not in ident_nodes:
        s = t.run(lambda: t.said(c.reply), cache_only=c.cache_only)
        if s is None:
            dropped.append("facts")
        else:
            label = sorted({f for f, _ in s["kept"]})
            spans = [sp for f, q in s["kept"] if (sp := span(q, c.reply, f))]
            it = dict(base, id=f"m2-fa-{iid(c.source_id, c.key())}", head="facts", label=label, label_source=tlabel,
                      meta={"teacher_raw": [f for f, _ in s["raw"]], "second_looks": s["looks"]})
            if spans:
                it["spans"] = spans
            items.append(it)
            for k, v in c.hint.items():
                if k in HINT_MAP and HINT_MAP[k][0] == "facts" and v != (HINT_MAP[k][1] in label):
                    rev("facts", {("has" if v else "not"): HINT_MAP[k][1]}, label, f"generator intent ({c.meta.get('category')}) disagrees with the teacher")
            ref = c.meta.get("facts_ref")
            if ref is not None and sorted(ref) != sorted(x for x in label if x in t.tree.facts):
                rev("facts", {"reference_gpt-5.4": ref}, label, "facts_bank reference (large model) differs from the teacher")
    return items, reviews, dropped


# --------------------------------------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--limit", type=int, default=0, help="quick run: at most N candidates per source, few generations")
    ap.add_argument("--budget", type=int, default=3000, help="teacher (gpt-5.4-mini) calls")
    ap.add_argument("--gen-budget", type=int, default=300, help="generation (gpt-5.4) calls")
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--script-neg", type=int, default=900, help="sampled script replies with no rule event, per split train")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    threads = min(args.threads, 4)
    rng = random.Random(args.seed)
    OUT.mkdir(parents=True, exist_ok=True)
    tree, inv = DebriefTree.load(), Inventory.load()
    ident_nodes = set(tree.identity_nodes())
    WALKABLE.update(tree.branch_node_ids())

    # question wordings per node, from the TRAIN scripts only (held-out id % 10 != 1)
    qpool = collections.defaultdict(list)
    for s in load_corpus():
        if corpus_split(s) != "train":
            continue
        for tt in s.turns:
            m = inv.match(tt.ai)
            if m and len(qpool[m[0]]) < 40 and tt.ai not in qpool[m[0]]:
                qpool[m[0]].append(tt.ai)

    t0 = time.time()
    teacher = Teacher(tree, args.budget)
    print(f"teacher {teacher.model_id}; shared cache entries seeded: {len(teacher.shared_keys)}")
    gen = Generator(args.gen_budget)

    # ---------------- candidates
    cands = []
    cands += review_cands(tree)
    cands += deviation_cands(tree, qpool, rng)
    cands += live_cands(tree)
    scale = 0.15 if args.limit else 1.0
    cands += generated_cands(gen, qpool, rng, threads, scale)
    sc = script_cands(tree, inv, rng, limit=args.limit or None)

    # facts_bank reference (large model), current fact definitions only: dev replies = dev scripts = test split
    fb = json.load(open(ROOT / ".debrief_cache" / "facts_bank.json", encoding="utf-8"))
    fkey = hashlib.sha1(json.dumps(tree.facts, sort_keys=True).encode()).hexdigest()[:10]
    ref = {}
    for k, v in fb.items():
        if k.endswith("/" + fkey) and not k.startswith("sealed"):
            ref.update(v)
    print(f"facts_bank reference entries for the current fact definitions: {len(ref)}")

    # scripts: dedupe identical inputs per split; every rule-positive and context-bearing reply; a sample of the rest
    # (only readings the production cache already holds are taken for the sample - look-alike on-script answers get no budget)
    by = {}
    for c in sc:
        by.setdefault((c.split, c.key()), c)
    uniq = list(by.values())
    rng.shuffle(uniq)
    kw = re.compile(r"\b(AE|adverse|side effect|symptom|hold|break|toxic|tolera|damag|hello|there\?|REDACTED|training|in-service|"
                    r"prior auth|coverage|access|benefit|moment|wait|second|process)", re.I)
    cap = {"train": args.script_neg, "val": args.script_neg // 6, "test": args.script_neg // 2}
    taken = collections.Counter()
    for c in uniq:
        if c.rule or c.hint or c.followed_up:
            c.priority = 1
        elif kw.search(c.reply) and taken[c.split + "kw"] < cap[c.split]:
            taken[c.split + "kw"] += 1
            c.priority, c.cache_only = 6, True
        elif taken[c.split] < cap[c.split] // 2:
            taken[c.split] += 1
            c.priority, c.cache_only = 7, True
        else:
            continue
        if c.reply in ref:
            c.meta["facts_ref"] = ref[c.reply]
        cands.append(c)
    if args.limit:
        per = collections.Counter()
        keep = []
        for c in sorted(cands, key=lambda c: c.priority):
            if per[c.source] < args.limit:
                per[c.source] += 1
                keep.append(c)
        cands = keep
    cands.sort(key=lambda c: c.priority)
    print(f"candidates: {len(cands)}  " + str(collections.Counter(c.source for c in cands)))
    print(f"generation calls: {gen.calls} (failed {gen.failed})")

    # ---------------- label, in priority order (the budget runs out on the least useful items)
    items, reviews, dropped = [], [], collections.Counter()
    done = 0
    lock = threading.Lock()

    def work(c):
        nonlocal done
        its, rvs, dr = label_one(teacher, c, ident_nodes)
        with lock:
            items.extend(its)
            reviews.extend(rvs)
            for d in dr:
                dropped[(c.source, d, "cache_only" if c.cache_only else "budget_or_failed")] += 1
            done += 1
            if done % 200 == 0:
                print(f"   {done}/{len(cands)} read, teacher calls {teacher.calls}, {time.time() - t0:.0f}s", flush=True)

    for p in sorted({c.priority for c in cands}):
        group = [c for c in cands if c.priority == p]
        with ThreadPoolExecutor(threads) as pool:
            list(pool.map(work, group))

    # ---------------- dedupe (same head + same input within a split), write
    seen, final = set(), []
    for it in items:
        k = (it["split"], it["head"], json.dumps(it["input"], sort_keys=True, ensure_ascii=False))
        if k in seen:
            continue
        seen.add(k)
        final.append(it)
    order = ["id", "model", "head", "input", "label", "spans", "source", "source_id", "label_source", "split", "meta"]
    for split in ("train", "val", "test"):
        with (OUT / f"{split}.jsonl").open("w", encoding="utf-8") as fh:
            for it in sorted((x for x in final if x["split"] == split), key=lambda x: (x["head"], x["source_id"], x["id"])):
                fh.write(json.dumps({k: it[k] for k in order if k in it}, ensure_ascii=False) + "\n")
    rseen, rrows = set(), []
    for r in reviews:
        if r["id"] not in rseen:
            rseen.add(r["id"])
            rrows.append(r)
    with (OUT / "review.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["id", "split", "head", "source", "source_id", "node", "question", "reply", "context",
                                           "rule_label", "teacher_label", "why"])
        w.writeheader()
        w.writerows(rrows)

    # ---------------- stats
    per_label = collections.defaultdict(collections.Counter)
    for it in final:
        lab = it["label"]
        keys = (lab or ["none"]) if isinstance(lab, list) else [str(lab).lower()]
        for k in keys:
            per_label[f"{it['split']}/{it['head']}"][k] += 1
    # overlap: identical inputs in train and test (templated scripts repeat across calls)
    tin = {json.dumps(it["input"], sort_keys=True) for it in final if it["split"] == "test" and it["head"] == "events"}
    overlap = sum(1 for it in final if it["split"] == "train" and it["head"] == "events" and json.dumps(it["input"], sort_keys=True) in tin)
    rare = collections.Counter()
    for it in final:
        if it["head"] == "events":
            for e in ("adverse_event", "patient_identifier", "product_quality"):
                if e in it["label"]:
                    rare[f"{it['split']}/{e}/{it['source']}"] += 1
        if it["head"] == "hold_on" and it["label"]:
            rare[f"{it['split']}/hold_on/{it['source']}"] += 1
    stats = {
        "items": len(final), "per_split": dict(collections.Counter(it["split"] for it in final)),
        "per_split_head_label": {k: dict(v) for k, v in sorted(per_label.items())},
        "per_source": dict(collections.Counter(f"{it['split']}/{it['head']}/{it['source']}" for it in final)),
        "per_label_source": dict(collections.Counter(f"{it['head']}/{it['label_source']}" for it in final)),
        "rare_positives": dict(sorted(rare.items())),
        "review_items": len(rrows), "review_per_head": dict(collections.Counter(r["head"] for r in rrows)),
        "teacher_calls_new": teacher.calls, "teacher_budget": args.budget,
        "teacher_cache_seeded_from_production": len(teacher.shared_keys),
        "generation_calls": gen.calls, "generation_failed": gen.failed, "generation_batches_cached": len(gen.store),
        "failed_teacher_calls": C.FAILURES["n"], "teacher_calls_attempted_incl_failed": C.FAILURES["calls"],
        "dropped_heads": {"/".join(k): v for k, v in dropped.items()},
        "train_test_identical_event_inputs": overlap,
        "seconds": int(time.time() - t0),
    }
    (OUT / "stats.json").write_text(json.dumps(stats, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k: stats[k] for k in ("items", "per_split", "rare_positives", "review_items", "teacher_calls_new",
                                            "generation_calls", "failed_teacher_calls")}, indent=1))
    print(C.failure_report())


if __name__ == "__main__":
    main()
