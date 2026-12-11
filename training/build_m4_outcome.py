"""Training data for M4 OUTCOME (docs/postcall/SLM_PLAN.md s.4-7): which ONE of a question's own closed answers the rep's reply
STATES as how things stand now - or none - with the rep's words that state it (a span of the reply).

Teacher: the production reading `Comprehender.outcome` (gpt-5.4-mini, exact prompt), which returns a label only when its
quote is really in the reply. The costly error is an INVENTED outcome, so the data leans on the traps where one is
invented: booked-then-cancelled, 'if one comes up he would', 'interested but ...', another doctor's patient, 'no new
patient opportunities' vs the reason, a question back.

Sources (see training/BRIEF.md): domain scripts (rule labels from the branch the script took, where the branch encodes
the answer), dev half of .debrief_cache/outcome_bank.json, live-gate dev transcripts, the domain team's review calls
(test only, labelled by hand from the review), gpt-5.4 generated traps, and mismatched-pair negatives (a reply to an
unrelated question offered to an outcome question: states none, by construction).

    PYTHONUTF8=1 ./.venv/Scripts/python.exe training/build_m4_outcome.py                 # full run
    PYTHONUTF8=1 ./.venv/Scripts/python.exe training/build_m4_outcome.py --limit 5 --budget 60 --gen-budget 2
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

from pydantic import BaseModel, Field  # noqa: E402

import callbot.core.comprehend as C  # noqa: E402
from callbot.postcall.corpus import load_corpus  # noqa: E402
from callbot.postcall.inventory import Inventory  # noqa: E402
from callbot.core.tree import DebriefTree  # noqa: E402

OUT_DIR = ROOT / "training_data" / "m4_outcome"
CACHE_DIR = OUT_DIR / ".cache"
GEN_FILE = CACHE_DIR / "generated.json"
MODEL = "M4"
HEAD = "outcome"
YESNO_NODES = ("greet_ready", "id_confirm_match", "id_confirm_as_provided", "close", "other_hcps_confirm")
_WORDS = re.compile(r"[a-z0-9]+")

# ---------------------------------------------------------------------------------------------------------------------
# teacher plumbing: the production reading, with its quote kept (the method returns only the label)
# ---------------------------------------------------------------------------------------------------------------------
_TL = threading.local()
_orig_failed = C._failed


def _failed_hook(exc):
    _TL.failed = True
    _orig_failed(exc)


C._failed = _failed_hook


class Teacher(C.Comprehender):
    """`outcome` exactly as production calls it; `_call` keeps the StatedReading so the quote becomes the span."""

    def _call(self, system, user, model, llm=None):
        got = super()._call(system, user, model, llm)
        _TL.last = got
        return got

    def read(self, node, question, reply, options):
        _TL.failed, _TL.last = False, None
        label = self.outcome(node, question, reply, options)
        last = _TL.last
        if _TL.failed:
            return None                                    # a failed call is NOT a reading: dropped
        raw_label = last.outcome if last is not None else ""
        raw_quote = last.quote if last is not None else ""
        normalized = False
        if not label and raw_label:
            # gpt-5.4-mini often answers the id WITH its definition ('yes: ready now') - the options are listed to it as
            # 'id: definition'. Production then drops the reading (`outcome in options` fails). The id it meant is
            # taken here, under the SAME proof rule (the quote must be the rep's words); counted and reported.
            m = re.match(r"^\s*([a-z_]+)\s*(?:[:=(-]|$)", raw_label.strip().lower())
            if m and m.group(1) in options and C._in_reply(raw_quote, reply):
                label, normalized = m.group(1), True
        quote = raw_quote if label else ""
        return {"label": label or None, "quote": quote, "raw_label": raw_label, "raw_quote": raw_quote,
                "normalized": normalized}


def span_of(quote: str, reply: str):
    """Character span of the quoted words in the reply (same word-sequence test as `_in_reply`)."""
    q = _WORDS.findall((quote or "").lower())
    toks = [(m.start(), m.end(), m.group()) for m in _WORDS.finditer((reply or "").lower())]
    words = [t[2] for t in toks]
    if not q:
        return None
    for i in range(len(words) - len(q) + 1):
        if words[i:i + len(q)] == q:
            s, e = toks[i][0], toks[i + len(q) - 1][1]
            return {"start": s, "end": e, "text": reply[s:e], "type": "outcome_evidence"}
    return None


# ---------------------------------------------------------------------------------------------------------------------
# the questions (label sets FROM the tree)
# ---------------------------------------------------------------------------------------------------------------------
SLOTS = {"dr": "Dr. Fulton", "dr_full": "Dr. Matthew Fulton", "rep": "Carlos", "account": "The Uro Group",
         "he": "he", "his": "his", "nth": "2nd", "nth2": "3rd", "when": "next Tuesday"}
DOCTORS = ["Dr. Fulton", "Dr. Kim", "Doctor Shah", "Dr. Alvarez", "Dr. Okafor", "Doctor Bose", "Dr. Chen", "Dr. Patel"]


def outcome_nodes(tree):
    out = {}
    for n in tree.nodes():
        if (n.outcomes or n.tells) and n.id not in out:
            out[n.id] = tree.node(n.id)       # production reads with tree.node(id): the first instance's topic
    return out


def options_of(node):
    return dict(node.outcomes or node.tells)


def wordings(inv, nid, rng):
    """The node's approved wordings with slots filled (a doctor name varied)."""
    it = inv.intents.get(nid)
    out = []
    for v in (it.variants if it else []):
        slots = dict(SLOTS, dr=rng.choice(DOCTORS))
        try:
            out.append(v.format(**slots))
        except (KeyError, IndexError):
            continue
    return out


def make_input(node, question, reply):
    return {"question": question, "topic": node.topic, "options": options_of(node), "reply": reply}


# ---------------------------------------------------------------------------------------------------------------------
# sources
# ---------------------------------------------------------------------------------------------------------------------
def corpus_items(tree, inv, nodes, rng, limit):
    """Script replies to outcome questions. Rule label where the branch the script took encodes the answer."""
    scripts = load_corpus()
    items, donors = [], defaultdict(list)
    per_reply = Counter()
    for s in scripts:
        split = "test" if s.split == "dev" else ("val" if int(s.id) % 10 == 1 else "train")
        m = [inv.match(t.ai) for t in s.turns]
        for i, t in enumerate(s.turns):
            nid = m[i][0] if m[i] else None
            reply = (t.user or "").strip()
            if not reply:
                continue
            if nid in ("profile_criteria", "profile_post_bcg", "education_topics"):
                donors[split].append((s.id, i, nid, reply))
            if nid not in nodes:
                continue
            nxt = (m[i + 1][0] if m[i + 1] else "?") if i + 1 < len(s.turns) else "END"
            rule, rule_name, allowed = None, "", None
            if nid == "greet_ready":
                rule = {"id_who": "yes", "pause": "no"}.get(nxt); rule_name = f"next={nxt}"
            elif nid in ("id_confirm_match", "id_confirm_as_provided", "other_hcps_confirm") and nxt in (
                    "opener_broad", "other_hcps_status"):
                rule, rule_name = "yes", f"walk went on to {nxt}"
            elif nid == "close" and nxt == "END":
                rule, rule_name = "yes", "note closed"
            elif nid == "closing_insights" and nxt == "other_hcps_names":
                rule, rule_name = "other_physicians", "next asks the other physicians' names"
            elif nid == "other_patients":
                rule = {"future_barrier": "not_ready", "no_candidate_barrier": "none"}.get(nxt); rule_name = f"next={nxt}"
            elif nid == "decision_status" and nxt == "access_blocker":
                allowed, rule_name = ["delaying", "not_starting", "undecided"], "next=access_blocker (not proceeding)"
            elif nid == "insertion_scheduled":
                first = _WORDS.findall(reply.lower())[:1]
                if first and first[0] in ("yes", "yeah", "yep"):
                    rule, rule_name = "scheduled", "reply opens with yes"
                elif first and first[0] == "no":
                    rule, rule_name = "not_scheduled", "reply opens with no"
            key = (nid, reply, split)
            per_reply[key] += 1
            cap = 3 if nid in YESNO_NODES else 4
            if per_reply[key] > cap:
                continue                                   # the scripts repeat 'Yes.' 1,375 times: a few are enough
            items.append(dict(node=nid, question=t.ai.strip(), reply=reply, source="corpus",
                              source_id=f"script:{s.id}:turn{i}", call=f"script:{s.id}", split=split,
                              rule=rule, rule_name=rule_name, allowed=allowed, style="on_script"))
    # the same reply read against the plain (canonical) question, as the memory hands it over (engine.hear_for)
    seen = set()
    for it in list(items):
        k = (it["node"], it["reply"])
        if k in seen:
            continue
        seen.add(k)
        items.append(dict(it, question=tree.canonical(it["node"]), source_id=it["source_id"] + ":canonical",
                          style="on_script_canonical"))
    if limit:
        rng.shuffle(items)
        items = items[:limit * 4]
    return items, donors


def mismatch_items(tree, inv, nodes, donors, rng, limit):
    """A reply to a profile / education question offered to an outcome question states none of its answers.
    Donors that open with a yes/no word are skipped (they could be read as the yes/no). closing_insights and
    greet_ready are not targets: any content there can be an 'other insight' / a sign of being ready."""
    targets = [n for n in nodes if n not in ("closing_insights", "greet_ready")]
    items = []
    n_per_split = {"train": 360, "val": 40, "test": 80}
    for split, pool in donors.items():
        uniq = {}
        for sid, i, dn, reply in pool:
            first = (_WORDS.findall(reply.lower()) or [""])[0]
            if first in ("yes", "yeah", "yep", "no", "nope", "sure", "ok", "okay", "not", "none", "nothing"):
                continue
            uniq.setdefault(reply, (sid, i, dn))
        keys = sorted(uniq)
        rng.shuffle(keys)
        for reply in keys[: (limit or n_per_split[split])]:
            sid, i, dn = uniq[reply]
            nid = rng.choice(targets)
            q = rng.choice(wordings(inv, nid, rng) or [tree.canonical(nid)])
            items.append(dict(node=nid, question=q, reply=reply, source="corpus_mismatch",
                              source_id=f"script:{sid}:turn{i}->{nid}", call=f"script:{sid}", split=split,
                              rule="", rule_name=f"reply to {dn} offered to {nid}", allowed=None, style="mismatch"))
    return items


def bank_items(tree, nodes, limit):
    bank = json.loads((ROOT / ".debrief_cache" / "outcome_bank.json").read_text(encoding="utf-8"))
    items = []
    for key, rows in bank.items():
        if not key.startswith("dev"):
            continue                                        # the sealed half is never touched
        for j, (nid, q, oid, style, line) in enumerate(rows[: limit or None]):
            if nid not in nodes:
                continue
            items.append(dict(node=nid, question=q, reply=line, source="outcome_bank_dev", source_id=f"{key}#{j}",
                              call=f"bank:{key}#{j}", split="train", rule=None, intended=oid or "", rule_name="",
                              allowed=None, style=style))
    return items


def live_items(nodes, limit):
    items = []
    for f in sorted(glob.glob(str(ROOT / "training_data" / "_sources" / "live_dev_*.json"))):
        tag = Path(f).stem[-1]
        d = json.loads(Path(f).read_text(encoding="utf-8"))
        for ci, call in enumerate(d["calls"]):
            for li, line in enumerate(call.get("lines", [])):
                if line.get("node") not in nodes or not (line.get("rep") or "").strip():
                    continue
                items.append(dict(node=line["node"], question=line.get("bot", ""), reply=line["rep"].strip(),
                                  source="live_dev", source_id=f"live_dev_{tag}:call{ci}:line{li}",
                                  call=f"live_dev_{tag}:call{ci}", split="test" if tag == "d" else "train",
                                  rule=None, rule_name="", allowed=None, style="live"))
    return items[: limit * 4] if limit else items


# The domain team's review calls: labels read off the review by hand (the reviewer's notes and the call's own
# continuation). (file, the rep's words - a prefix, the node asked, question override or None = the bot's previous line,
# label or None = none stated, doubt note or "").
REVIEW = [
    ("feedback2/INLEXZO_OS_20260918_132844_e01a9c.json", "yes he wants to move forward with in the next 4weeks",
     "decision_status", None, "delaying",
     "reviewed: the legacy bot logged YES (decided); the rep says it is delayed until the access step is resolved"),
    ("feedback2/INLEXZO_OS_20260918_132844_e01a9c.json", "Doctor has one possible INLEXZO patient",
     "insertion_scheduled", "canonical", "not_scheduled",
     "'the office was not ready to put anything on the calendar' = not scheduled (CLAUDE.md, memory reading)"),
    ("feedback2/INLEXZO_OS_20260918_132844_e01a9c.json", "Doctor has one possible INLEXZO patient",
     "decision_status", "canonical", None,
     "DOUBT: 'the HCP sounded interested, but the office was not ready...' - interest is not a decision; could be undecided"),
    ("INLEXZO_OS_20260917_172243_4804f3.json", "HCP is interested but due to formualary approval procedure is on hold",
     "decision_status", "canonical", "delaying",
     "reviewer accepted 'holding off'; 'on hold' due to formulary approval = held up"),
    ("feedback4/INLEXZO_OS_20260919_130824_0341ae.json", "He is delayed until the access step is resolved",
     "decision_status", None, "delaying", "the rep says delayed"),
    ("feedback4/INLEXZO_OS_20260919_130824_0341ae.json", "no they want to schedule once the approval comes",
     "insertion_scheduled", None, "not_scheduled", "wants to schedule later = nothing on the calendar now"),
    ("feedback4/INLEXZO_OS_20260919_130824_0341ae.json", "yes just a momnet", "greet_ready", None, "yes",
     "ready AND wait (review: the call must not end)"),
    ("feedback4/INLEXZO_OS_20260919_124144_fcb4f4.json", "no account is boston medical center", "id_confirm_match",
     None, "no", "rejects the roster account"),
    ("feedback4/INLEXZO_OS_20260919_124144_fcb4f4.json", "yes", "id_confirm_match", None, "yes", "confirms"),
    ("feedback4/INLEXZO_OS_20260919_124144_fcb4f4.json", "Yes I am", "greet_ready", None, "yes", ""),
    ("feedback6/INLEXZO_OS_20260923_014413_e39ca7.json", "they might get new eligible patient in upcoming week",
     "other_patients", None, None,
     "DOUBT: 'might get' a new eligible patient - a possibility, no patient stated; not_ready is arguable"),
    ("feedback6/INLEXZO_OS_20260923_014413_e39ca7.json", "is this for the new patient or for the old one?",
     "insertion_scheduled", None, None, "a question back - states nothing (review 6)"),
    ("feedback6/INLEXZO_OS_20260923_014413_e39ca7.json", "yes they have it already", "insertion_scheduled", None,
     "scheduled", "scheduled at ASC Cleveland"),
    ("feedback6/INLEXZO_OS_20260923_014413_e39ca7.json", "yes we can", "close", None, "yes", ""),
    ("feedback6/INLEXZO_OS_20260923_012149_dc5d17.json", "sorry he tries with aria product first", "close", None, None,
     "DOUBT: a correction to the recap, no yes/no; production treats any non-yes at close as not closing"),
    ("feedback6/INLEXZO_OS_20260923_005649_18e18b.json", "yes", "close", None, "yes", ""),
    ("feedback6/INLEXZO_OS_20260923_005649_18e18b.json", "yes I am", "greet_ready", None, "yes", ""),
    ("feedback6/INLEXZO_OS_20260923_005649_18e18b.json", "Doctor does not have any new patient opportunities",
     "other_patients", "canonical", "none", "'no new patient opportunities right now' = no other candidates"),
    ("feedback6/INLEXZO_OS_20260923_005649_18e18b.json", "Doctor does not have any new patient opportunities",
     "insertion_scheduled", "canonical", "not_scheduled",
     "'there was no active case or insertion to capture' = nothing scheduled"),
    ("feedback6/INLEXZO_OS_20260923_012149_dc5d17.json", "This was his first in-service", "decision_status",
     "canonical", None,
     "DOUBT: 'one or two patients in mind but they are not ready yet' - no decision about a case is stated (review 6)"),
    ("feedback6/INLEXZO_OS_20260923_012149_dc5d17.json", "it is still undecided", "decision_status", "canonical",
     "undecided", "the rep's words: still undecided (said to a BCG-status question)"),
    ("feedback4/INLEXZO_OS_20260919_130824_0341ae.json", "no", "close", None, "no", "the rep did not close"),
    ("INLEXZO_OS_20260917_170311_c30373.json", "he does not have any new patient opportunities", "other_patients",
     "canonical", "none", "no new patient opportunities = no other candidates"),
    ("feedback2/INLEXZO_OS_20260918_170047_b2b141.json", "yes it is going as planned. he should start scheduling",
     "pipeline_next_status", "canonical", "moving", "the 2nd patient: scheduling to start in about two weeks"),
]


def review_items(tree, nodes):
    items, missing = [], []
    for fname, prefix, nid, qover, label, note in REVIEW:
        path = ROOT.parent / "feedbacks" / fname
        if not path.exists():
            missing.append(fname)
            continue
        d = json.loads(path.read_text(encoding="utf-8"))
        ev = d.get("events", [])
        hit = None
        for k, e in enumerate(ev):
            if e.get("type") == "turn" and (e.get("rep") or "").strip().lower().startswith(prefix.lower()):
                hit = k
                break
        if hit is None:
            missing.append(f"{fname}:{prefix}")
            continue
        reply = ev[hit]["rep"].strip()
        prev = next((ev[j].get("bot") for j in range(hit - 1, -1, -1) if ev[j].get("bot")), "")
        question = tree.canonical(nid) if (qover == "canonical" or not prev) else prev
        items.append(dict(node=nid, question=question, reply=reply, source="domain_review",
                          source_id=f"{fname}:event{hit}:{nid}", call=f"review:{fname}", split="test",
                          rule=None if note.startswith("DOUBT") else (label or ""), rule_name="domain_review",
                          review_label=label or "", note=note, allowed=None, style="domain_review"))
    return items, missing


# ---------------------------------------------------------------------------------------------------------------------
# generated traps (gpt-5.4 writes the reply; the TEACHER labels it; the intended label is only a check)
# ---------------------------------------------------------------------------------------------------------------------
# (node, intended acceptable labels ('' = states none), instruction)
TRAPS = [
    ("insertion_scheduled", ["not_scheduled"], "it WAS booked, then cancelled or pulled - by the end it is clear nothing is on the calendar now"),
    ("insertion_scheduled", ["scheduled"], "it was cancelled or pushed back, then REBOOKED - there is a date again now"),
    ("insertion_scheduled", ["not_scheduled"], "they plan or want to schedule once an approval or step comes through - nothing is booked yet"),
    ("insertion_scheduled", [""], "talk only about a DIFFERENT doctor's (a partner's) patient being scheduled; say nothing about this doctor's calendar"),
    ("insertion_scheduled", [""], "a hypothetical only: what would happen IF a patient qualifies; nothing about the actual calendar"),
    ("insertion_scheduled", ["scheduled"], "it IS on the calendar, said indirectly (a date, 'on the books for the 14th', 'the ASC has it down for Tuesday') without the word 'scheduled'"),
    ("insertion_scheduled", [""], "the rep asks the assistant a question back (which patient? the new one or the old one?) and gives no answer"),
    ("insertion_scheduled", ["not_scheduled"], "they are still looking at dates / trying to get it on the calendar - no date yet"),
    ("decision_status", ["", "undecided"], "the doctor is interested / positive about the data, BUT no decision about that case is stated ('interested but ...')"),
    ("decision_status", ["not_starting"], "the doctor first said he would go ahead, then changed his mind and decided against it for now"),
    ("decision_status", ["proceeding"], "the case was on hold, and now the approval came through and he is going ahead"),
    ("decision_status", ["", "delaying", "undecided"], "a hypothetical only: IF the prior auth clears he would probably go ahead - nothing about where it stands now"),
    ("decision_status", [""], "a partner / another doctor at the practice is proceeding with INLEXZO; nothing about THIS doctor's case"),
    ("decision_status", ["delaying"], "he is going ahead but it is held up by access, approval or logistics - said indirectly"),
    ("decision_status", ["undecided"], "he is still thinking it over / wants to talk to the patient first - no decision yet"),
    ("other_patients", ["none", ""], "no other patient now; the doctor only said IF one comes up he would consider it"),
    ("other_patients", ["none"], "the doctor has no new patient opportunities right now - nothing else"),
    ("other_patients", ["none", ""], "no other candidate, and the rep gives the REASON (prefers cystectomy, no BCG-unresponsive patients in the practice)"),
    ("other_patients", ["not_ready"], "one or two other patients in mind, but still on BCG / not confirmed as BCG-unresponsive"),
    ("other_patients", ["candidate"], "another patient was just confirmed BCG-unresponsive and is an eligible candidate - said indirectly"),
    ("other_patients", [""], "talk only about a partner doctor's patients, nothing about this doctor's other patients"),
    ("other_patients", ["none"], "the doctor thought there was another candidate, but it turned out that patient is not eligible - so none now"),
    ("pipeline_next_status", ["moving"], "a particular next patient (the 2nd, the 3rd) is being booked / moving toward starting - said indirectly"),
    ("pipeline_next_status", ["none_moving"], "all the identified patients are still waiting on prior auth or benefits; nothing is moving yet"),
    ("pipeline_next_status", [""], "only gives patient counts (e.g. '4 identified, 1 started') and nothing about which one moves next"),
    ("pipeline_next_status", ["none_moving"], "one was about to be scheduled but the prior auth got denied - now it is stuck and nothing is moving"),
    ("pipeline_next_status", [""], "talks only about a partner doctor's patient moving; nothing about this doctor's patients"),
    ("closing_insights", ["nothing"], "there is nothing more to add, said indirectly ('I think that covers it')"),
    ("closing_insights", ["other_physicians"], "starts to say nothing else, then remembers that partners at the account have INLEXZO patients or insertions"),
    ("closing_insights", ["other"], "an account-level fact unrelated to other physicians (new nurse navigator, office moving, new billing lead)"),
    ("greet_ready", ["yes", ""], "ready, but asks for a moment first ('yes just a moment', 'sure, one sec')"),
    ("greet_ready", ["no"], "not ready now - driving, or call back later"),
    ("greet_ready", [""], "small talk only: answers how the day is going, says nothing about being ready"),
    ("greet_ready", ["yes"], "ready, said indirectly ('fire away', 'go for it', 'let's do it')"),
    ("close", ["yes"], "yes, close it - and adds one more small item to log"),
    ("close", ["no"], "not yet - one more thing to add first"),
    ("close", ["", "no"], "corrects something in the recap (a count, a site) without saying yes or no"),
    ("close", ["yes"], "yes, said indirectly ('that's everything, wrap it up')"),
    ("id_confirm_match", ["no"], "the right doctor but a different account or office than offered"),
    ("id_confirm_match", ["no"], "a different doctor than the one offered"),
    ("id_confirm_match", ["yes"], "confirms, repeating the account abbreviated or in other words"),
    ("id_confirm_match", [""], "unsure / asks a question back, no yes or no"),
    ("id_confirm_as_provided", ["yes"], "confirms, casually"),
    ("id_confirm_as_provided", ["no"], "says the spelling or the account is wrong and gives the right one"),
    ("other_hcps_confirm", ["yes"], "confirms both physicians, casually"),
    ("other_hcps_confirm", ["no"], "only one of the two is right; the other is someone else"),
]
PERSONAS = [
    "Rep A is brisk and uses shorthand.",
    "Rep B rambles, uses filler words ('um', 'so yeah') and corrects themselves mid-sentence.",
    "Rep C dictates by voice: lowercase, little punctuation, a few typos, simple non-native English "
    "(like 'he checks if any clinical trial is available if not he follows with the inlexzo').",
]


class Lines(BaseModel):
    lines: list[str] = Field(default_factory=list)


def generate(tree, inv, nodes, gen_budget, threads, rng, per=6):
    store = json.loads(GEN_FILE.read_text(encoding="utf-8")) if GEN_FILE.exists() else {}
    jobs = []
    for ti, (nid, ok, how) in enumerate(TRAPS):
        for pi, persona in enumerate(PERSONAS):
            jobs.append((f"t{ti}p{pi}", nid, ok, how, persona))
    todo = [j for j in jobs if j[0] not in store][:max(0, gen_budget)]
    used = {"calls": 0, "failed": 0}
    if todo:
        from callbot.config import Settings
        from callbot.llm.factory import build_llm_from_settings
        large = build_llm_from_settings(Settings(), "large")
        lock = threading.Lock()

        def write(job):
            key, nid, ok, how, persona = job
            node = nodes[nid]
            q = rng.choice(wordings(inv, nid, random.Random(key)) or [tree.canonical(nid)])
            system = ("You write realistic spoken replies of a pharmaceutical sales rep dictating notes about a urologist "
                      "visit (product INLEXZO, bladder cancer after BCG failure) to a voice assistant. " + persona +
                      " Never name or describe an identifiable patient. Vary the wording a lot. Return JSON {\"lines\": [...]}.")
            user = (f"The assistant asked: \"{q}\"\nThe question is about: {node.topic}\n"
                    f"Write {per} different replies. In every reply: {how}.")
            with lock:
                used["calls"] += 1
            try:
                got = large.complete(system=system, response_model=Lines,
                                     messages=[{"role": "user", "content": user}])
                lines = [x.strip() for x in (got.lines if hasattr(got, "lines") else got.get("lines", [])) if x.strip()]
            except Exception:
                with lock:
                    used["failed"] += 1
                return key, None
            return key, {"node": nid, "question": q, "ok": ok, "how": how, "persona": persona, "lines": lines[:per]}

        with ThreadPoolExecutor(threads) as pool:
            for key, val in pool.map(write, todo):
                if val is not None:
                    store[key] = val
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        GEN_FILE.write_text(json.dumps(store, ensure_ascii=False, indent=1), encoding="utf-8")
    items = []
    for key, val in sorted(store.items()):
        if val["node"] not in nodes:
            continue
        for j, line in enumerate(val["lines"]):
            items.append(dict(node=val["node"], question=val["question"], reply=line, source="generated",
                              source_id=f"gen:{key}#{j}", call=f"gen:{key}#{j}", split="train", rule=None,
                              intended_ok=val["ok"], rule_name="", allowed=None, style=f"trap:{val['how'][:60]}"))
    return items, used


# ---------------------------------------------------------------------------------------------------------------------
def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--limit", type=int, default=0, help="quick run: at most ~N items per source")
    ap.add_argument("--budget", type=int, default=3000, help="max NEW teacher calls (cache hits are free)")
    ap.add_argument("--gen-budget", type=int, default=300, help="max gpt-5.4 generation calls")
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    rng = random.Random(args.seed)

    from callbot.config import Settings
    from callbot.llm.factory import build_llm_from_settings
    settings = Settings()
    tree, inv = DebriefTree.load(), Inventory.load()
    nodes = outcome_nodes(tree)
    teacher = Teacher(build_llm_from_settings(settings, "classifier"), tree,
                      cache_path=str(CACHE_DIR / "readings.jsonl"),
                      speaker=build_llm_from_settings(settings, "small"),
                      memory=build_llm_from_settings(settings, "memory"))
    teacher_name = f"teacher_{getattr(teacher._llm, 'model_id', 'model')}"

    rev, missing = review_items(tree, nodes)
    live = live_items(nodes, args.limit)
    bank = bank_items(tree, nodes, args.limit)
    gen, gen_used = generate(tree, inv, nodes, args.gen_budget if not args.limit else min(args.gen_budget, 2),
                             args.threads, rng)
    corp, donors = corpus_items(tree, inv, nodes, rng, args.limit)
    mis = mismatch_items(tree, inv, nodes, donors, rng, args.limit)
    if args.limit:
        gen = gen[: args.limit * 4]
    print(f"items: review {len(rev)} (missing {missing}), live {len(live)}, bank {len(bank)}, generated {len(gen)}, "
          f"corpus {len(corp)}, mismatch {len(mis)}")

    # ---- the teacher: priority order (hard, rare first); the budget stops NEW calls, cache hits stay free ----
    # corpus: at most 2 teacher reads per (node, question-form, reply); the rest take the read label (propagated)
    reads: dict = {}
    reps_seen = Counter()
    queue = []
    mis_teach = set(rng.sample(range(len(mis)), min(len(mis), 140)))
    for group in (rev, live, bank, gen):
        queue += group
    for it in corp:
        k = (it["node"], it["style"], it["reply"])
        reps_seen[k] += 1
        if reps_seen[k] <= 2:
            queue.append(it)
    queue += [m for j, m in enumerate(mis) if j in mis_teach]

    lock = threading.Lock()
    stop = {"hit": False}

    def teach(it):
        k = (it["node"], it["question"], it["reply"])
        with lock:
            if k in reads:
                return
            if teacher.calls >= args.budget - args.threads:
                stop["hit"] = True
                return
        got = teacher.read(nodes[it["node"]], it["question"], it["reply"], options_of(nodes[it["node"]]))
        with lock:
            reads[k] = got

    with ThreadPoolExecutor(args.threads) as pool:
        list(pool.map(teach, queue))
    failed_calls = C.FAILURES["n"]

    # label propagation for corpus look-alikes: same node, same question FORM, same reply
    by_reply = defaultdict(list)
    for it in corp:
        r = reads.get((it["node"], it["question"], it["reply"]))
        if r is not None:
            by_reply[(it["node"], it["style"], it["reply"])].append(r)

    out = {"train": [], "val": [], "test": []}
    review_rows = []
    counters = {"dropped_failed_or_unread": 0}

    def emit(it, label, label_source, tread, extra=None):
        reply = it["reply"]
        rec = {"id": hashlib.sha1((it["source_id"] + "|" + it["question"] + "|" + reply).encode()).hexdigest()[:16],
               "model": MODEL, "head": HEAD, "node": it["node"],
               "input": make_input(nodes[it["node"]], it["question"], reply), "label": label,
               "source": it["source"], "source_id": it["source_id"], "label_source": label_source,
               "split": it["split"], "style": it.get("style", "")}
        if label_source.startswith("teacher") and tread and tread.get("normalized"):
            label_source += "_idfix"
        if label is not None and tread and tread.get("label") == label:
            sp = span_of(tread.get("quote", ""), reply)
            if sp:
                rec["spans"] = [sp]
        if extra:
            rec.update(extra)
        out[it["split"]].append(rec)
        return rec

    def disagree(it, rule_label, teacher_label, why):
        review_rows.append({"source_id": it["source_id"], "split": it["split"], "node": it["node"],
                            "question": it["question"][:160], "reply": it["reply"],
                            "rule_label": rule_label if rule_label is not None else "",
                            "teacher_label": teacher_label or "(none)", "why": why})

    for group in (rev, live, bank, gen, corp, mis):
        for it in group:
            r = reads.get((it["node"], it["question"], it["reply"]))
            tl = r["label"] if r else None
            src = it["source"]
            if src == "domain_review":
                want = it.get("review_label") or None
                doubt = it["note"].startswith("DOUBT")
                if r is None:
                    counters["dropped_failed_or_unread"] += 1
                    continue
                if doubt:
                    emit(it, tl, teacher_name, r, {"disputed": True, "note": it["note"]})
                    disagree(it, want or "(none)", tl, "doubtful review item: " + it["note"])
                else:
                    rec = emit(it, want, "domain_review", r, {"teacher_label": tl, "note": it["note"]})
                    if tl != want:
                        rec["disputed"] = True
                        disagree(it, want or "(none)", tl, "domain review label vs teacher: " + it["note"])
                continue
            if src in ("live_dev",):
                if r is None:
                    counters["dropped_failed_or_unread"] += 1
                    continue
                emit(it, tl, teacher_name, r)
                continue
            if src == "outcome_bank_dev":
                if r is None:
                    counters["dropped_failed_or_unread"] += 1
                    continue
                want = it["intended"] or None
                rec = emit(it, tl, teacher_name, r, {"bank_label": want})
                if tl != want:
                    rec["disputed"] = True
                    disagree(it, want or "(none)", tl, f"bank label (gpt-5.4 wrote + agreed) vs teacher; style {it['style']}")
                continue
            if src == "generated":
                if r is None:
                    counters["dropped_failed_or_unread"] += 1
                    continue
                ok = [x or None for x in it["intended_ok"]]
                rec = emit(it, tl, teacher_name, r, {"intended": [x or "(none)" for x in it["intended_ok"]]})
                if tl not in ok:
                    rec["disputed"] = True
                    disagree(it, "|".join(x or "(none)" for x in it["intended_ok"]), tl,
                             "generator was asked for this, teacher read otherwise: " + it["style"][5:])
                continue
            if src == "corpus_mismatch":
                rec = emit(it, None, "rule", r, {"rule_name": it["rule_name"]})
                if r is not None:
                    rec["teacher_label"] = tl
                    if tl is not None:
                        rec["disputed"] = True
                        disagree(it, "(none)", tl, "mismatched pair (rule: states none): " + it["rule_name"])
                continue
            # corpus
            rs = by_reply.get((it["node"], it["style"], it["reply"]), [])
            if r is None and rs and len({x["label"] for x in rs}) == 1:
                r, prop = rs[0], True
            else:
                prop = False
            tl = r["label"] if r else None
            if it["rule"] is not None:
                rule_label = it["rule"] or None
                rec = emit(it, rule_label, "rule", r if r else None, {"rule_name": it["rule_name"]})
                if r is not None:
                    rec["teacher_label"] = tl
                    if tl != rule_label:
                        rec["disputed"] = True
                        disagree(it, rule_label or "(none)", tl, "script rule vs teacher: " + it["rule_name"])
                continue
            if r is None:
                counters["dropped_failed_or_unread"] += 1
                continue
            rec = emit(it, tl, teacher_name + ("_propagated" if prop else ""), r)
            if it["allowed"] and tl not in it["allowed"]:
                rec["disputed"] = True
                rec["rule_name"] = it["rule_name"]
                disagree(it, "|".join(it["allowed"]), tl, "script branch vs teacher: " + it["rule_name"])

    # dedupe review rows (look-alike corpus turns) by (node, question form, reply, labels)
    seen, rows = set(), []
    for row in review_rows:
        k = (row["node"], row["reply"], row["rule_label"], row["teacher_label"], row["source_id"].split(":")[0])
        if k not in seen:
            seen.add(k)
            rows.append(row)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for split, recs in out.items():
        with (OUT_DIR / f"{split}.jsonl").open("w", encoding="utf-8") as fh:
            for rec in recs:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    with (OUT_DIR / "review.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["source_id", "split", "node", "question", "reply", "rule_label",
                                           "teacher_label", "why"])
        w.writeheader()
        w.writerows(rows)

    def lab(x):
        return x if x is not None else "(none)"

    stats = {"teacher_model": teacher_name, "teacher_calls_new": teacher.calls, "teacher_cache_hits": teacher.hits,
             "teacher_budget_stop_hit": stop["hit"], "teacher_failed_calls": failed_calls,
             "generation_calls": gen_used["calls"], "generation_failed": gen_used["failed"],
             "generated_prompts_on_disk": len(json.loads(GEN_FILE.read_text(encoding="utf-8"))) if GEN_FILE.exists() else 0,
             "teacher_reads_idfix": sum(1 for r in reads.values() if r and r.get("normalized")),
             "teacher_reads": len(reads), "review_rows": len(rows), **counters, "splits": {}}
    for split, recs in out.items():
        s = {"n": len(recs),
             "label_vs_none": dict(Counter("label" if r["label"] is not None else "none" for r in recs)),
             "per_node_label": {},
             "per_source": dict(Counter(r["source"] for r in recs)),
             "per_label_source": dict(Counter(r["label_source"] for r in recs)),
             "disputed": sum(1 for r in recs if r.get("disputed")),
             "with_span": sum(1 for r in recs if r.get("spans")),
             "traps_per_style": dict(Counter(r["style"] for r in recs if r["source"] in ("generated", "outcome_bank_dev")))}
        per = defaultdict(Counter)
        for r in recs:
            per[r["node"]][lab(r["label"])] += 1
        s["per_node_label"] = {k: dict(v) for k, v in sorted(per.items())}
        stats["splits"][split] = s
    (OUT_DIR / "stats.json").write_text(json.dumps(stats, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k: v for k, v in stats.items() if k != "splits"}, indent=1))
    for split, s in stats["splits"].items():
        print(split, s["n"], s["label_vs_none"], "disputed", s["disputed"], "spans", s["with_span"])
    print(C.failure_report(), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
