"""Training data for M5 - identity and roster match (SLM_PLAN section 4, rows 12-13 of section 3).

Two heads, one encoder pass:
  identity  (question, reply) -> spans DOCTOR / LAST_NAME / ACCOUNT / LOCATION / OTHER_PHYSICIAN in the reply,
            the normalised last name (a spelled name 's-h-a-h' -> 'Shah'), has_first_and_last_name.
            Teacher: Comprehender.identity(question, reply).
  match     (question, offered doctor / account / place, reply) -> CONFIRMS / SAME_DOCTOR_OTHER_PLACE /
            OTHER_DOCTOR / REJECTS_NO_DETAIL / UNCLEAR + spans for what differs.
            Teacher: Comprehender.match_reply(offered_doctor, offered_account, offered_location, reply).

Sources: the domain scripts (rule labels, a teacher check on the unique replies), the dev half of the identity bank,
the live-dev transcripts, the domain review calls (hand labels, test only) and replies written by gpt-5.4 for the
behaviour the scripts never contain (lower case, 'dr.' glued, account only, spelled names, 'sure', corrections, other
doctors in passing). See training_data/m5_identity/README.md.

    PYTHONUTF8=1 ./.venv/Scripts/python.exe training/build_m5_identity.py              # full run
    PYTHONUTF8=1 ./.venv/Scripts/python.exe training/build_m5_identity.py --limit 5    # quick run
"""

from __future__ import annotations

import argparse
import csv
import glob
import json
import random
import re
import sys
import threading
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pydantic import BaseModel, Field  # noqa: E402

import callbot.debrief.comprehend as comprehend  # noqa: E402

OUT = Path("training_data/m5_identity")
CACHE = OUT / ".cache"
MODEL = "M5"
TEACHER = "teacher_gpt-5.4-mini"
IDENTITY_NODES = ("id_who", "id_name", "id_spell_last", "id_city_state", "other_hcps_names", "closing_insights")
MATCH_NODES = ("id_confirm_match", "id_what_differs")
ACKS = ["", "", "Got it. ", "Okay, thanks. ", "Understood. ", "Thanks. ", "Okay. "]
SPELL_PREFIX = ["", "Let me look up the physician in the target list. ", "One moment while I check the physician record. ",
                "Thanks. Let me check the target list for that physician. "]

# ----------------------------------------------------------------------------------------------------------------- spans
_ALNUM = re.compile(r"[a-z0-9]")


def _norm_map(text: str) -> tuple[str, list[int]]:
    chars, idx = [], []
    for i, ch in enumerate(text.lower()):
        if _ALNUM.match(ch):
            chars.append(ch)
            idx.append(i)
    return "".join(chars), idx


def _norm(text: str) -> str:
    return _norm_map(text or "")[0]


def find_span(reply: str, value: str, within: tuple[int, int] | None = None, prefer_last: bool = False):
    """Character offsets of `value` in `reply`, punctuation and case ignored ('dr.Gary bose' == 'Dr. Gary Bose').
    Whole-token boundaries are required so 'Kim' is not found inside 'Kimberly'."""
    if not value or not value.strip():
        return None
    nr, idx = _norm_map(reply)
    nv = _norm(value)
    if not nv:
        return None
    hits = []
    start = 0
    while True:
        k = nr.find(nv, start)
        if k < 0:
            break
        s, e = idx[k], idx[k + len(nv) - 1] + 1
        ok_left = s == 0 or not reply[s - 1].isalnum() or not reply[s].isalnum() or (reply[s - 1] == "." and s >= 2)
        ok_right = e == len(reply) or not reply[e].isalnum()
        if ok_left and ok_right and (within is None or (within[0] <= s and e <= within[1])):
            hits.append((s, e))
        start = k + 1
    if not hits:
        return None
    return hits[-1] if prefer_last else hits[0]


def find_value(reply: str, value: str):
    """A teacher value located in the reply; retries without a 'Dr.' / 'Doctor' the teacher may have added."""
    sp = find_span(reply, value)
    if sp is None and value:
        stripped = re.sub(r"^\s*(dr\.?|doctor)\s*", "", value, flags=re.I)
        if stripped != value:
            sp = find_span(reply, stripped)
    return sp


def find_spelled(reply: str, name: str):
    """A name spelled letter by letter: 's-h-a-h', 'S H A H', 'F as in Frank, U, L...', 'double L'."""
    letters = [c for c in (name or "").lower() if c.isalpha()]
    if len(letters) < 2:
        return None
    sep = r"(?:\s*(?:as in|like|for)\s+[A-Za-z']+)?[\s\-,.;:'\"]*"
    parts, i = [], 0
    while i < len(letters):
        c = letters[i]
        if i + 1 < len(letters) and letters[i + 1] == c:
            parts.append(rf"(?:double\s*{c}|{c}{sep}{c})")
            i += 2
        else:
            parts.append(c)
            i += 1
    body = sep.join(parts)
    m = None
    for m in re.finditer(rf"(?<![A-Za-z]){body}(?![A-Za-z])", reply, flags=re.I):
        pass
    if m is None:
        return None
    s, e = m.span()
    while e > s and not reply[e - 1].isalnum():
        e -= 1
    # a plain word ('Shah') is not a spelling: at least two separated letters
    if " " not in reply[s:e] and "-" not in reply[s:e] and "," not in reply[s:e] and "." not in reply[s:e]:
        return None
    return (s, e)


def identity_label(reply: str, raw: dict) -> tuple[dict, list[dict], list[str]]:
    """Teacher/rule reading -> (label, spans, problems). Every value must be located in the reply."""
    spans, problems = [], []

    def add(sp, typ):
        spans.append({"start": sp[0], "end": sp[1], "text": reply[sp[0]:sp[1]], "type": typ})

    doctor = (raw.get("hcp_name") or "").strip()
    last = (raw.get("last_name") or "").strip()
    account = (raw.get("account") or "").strip()
    location = (raw.get("location") or "").strip()
    others = [o.strip() for o in raw.get("other_names") or [] if o and o.strip()]
    dsp = find_value(reply, doctor) if doctor else None
    if doctor and dsp is None:
        problems.append(f"doctor not in reply: {doctor!r}")
    elif dsp:
        add(dsp, "DOCTOR")
    spelled = False
    if last:
        lsp = find_spelled(reply, last)
        if lsp is not None:
            spelled = True
        else:
            lsp = (find_span(reply, last, within=dsp, prefer_last=True) if dsp else None) or find_span(reply, last, prefer_last=True)
        if lsp is None:
            problems.append(f"last name not in reply: {last!r}")
        else:
            add(lsp, "LAST_NAME")
    asp = find_value(reply, account) if account else None
    if account and asp is None:
        problems.append(f"account not in reply: {account!r}")
    elif asp:
        add(asp, "ACCOUNT")
    lsp2 = find_value(reply, location) if location else None
    if location and lsp2 is None:
        problems.append(f"location not in reply: {location!r}")
    elif lsp2:
        if asp and lsp2 == asp:
            problems.append("account and location are the same words")
        add(lsp2, "LOCATION")
    for o in others:
        osp = find_value(reply, o)
        if osp is None:
            problems.append(f"other physician not in reply: {o!r}")
        else:
            add(osp, "OTHER_PHYSICIAN")
    if last and spelled:
        last = last[:1].upper() + last[1:].lower() if last.isupper() or last.islower() else last
    label = {"doctor": doctor, "last_name": last, "last_name_spelled": spelled, "account": account, "location": location,
             "other_physicians": others, "has_first_and_last_name": bool(raw.get("has_first_and_last_name")),
             "empty": not any([doctor, last, account, location, others])}
    spans.sort(key=lambda s: (s["start"], s["end"]))
    return label, spans, problems


def match_label(reply: str, raw: dict) -> tuple[str, list[dict], list[str]]:
    spans, problems = [], []
    for field, typ in (("doctor", "DOCTOR"), ("account", "ACCOUNT"), ("location", "LOCATION")):
        v = (raw.get(field) or "").strip()
        if v:
            sp = find_value(reply, v)
            if sp is None:
                problems.append(f"{field} not in reply: {v!r}")
            else:
                spans.append({"start": sp[0], "end": sp[1], "text": reply[sp[0]:sp[1]], "type": typ})
    return raw.get("verdict", "UNCLEAR"), sorted(spans, key=lambda s: s["start"]), problems


def _key(v) -> str:
    return re.sub(r"^(dr|doctor)", "", _norm(v))


def compare_identity(rule: dict, teacher: dict) -> list[str]:
    diffs = []
    for f in ("doctor", "last_name", "account", "location"):
        if _key(rule.get(f, "")) != _key(teacher.get(f, "")):
            diffs.append(f"{f}: rule={rule.get(f)!r} teacher={teacher.get(f)!r}")
    if sorted(map(_key, rule.get("other_physicians", []))) != sorted(map(_key, teacher.get("other_physicians", []))):
        diffs.append(f"other_physicians: rule={rule.get('other_physicians')} teacher={teacher.get('other_physicians')}")
    if bool(rule.get("has_first_and_last_name")) != bool(teacher.get("has_first_and_last_name")):
        diffs.append(f"has_first_and_last_name: rule={rule.get('has_first_and_last_name')} teacher={teacher.get('has_first_and_last_name')}")
    return diffs


def compare_presence(expect: dict, teacher: dict) -> list[str]:
    """Generated items: which fields the rep's words contain (string search on the situation) vs the teacher."""
    diffs = []
    for f in ("doctor", "account", "location"):
        if f in expect and bool(expect[f]) != bool(teacher.get(f)):
            diffs.append(f"{f}: present-in-words={bool(expect[f])} teacher={teacher.get(f)!r}")
    if "other" in expect and bool(expect["other"]) != bool(teacher.get("other_physicians")):
        diffs.append(f"other physician: present-in-words={bool(expect['other'])} teacher={teacher.get('other_physicians')}")
    if "spelled_last" in expect and expect["spelled_last"] and _key(expect["spelled_last"]) != _key(teacher.get("last_name", "")):
        diffs.append(f"spelled last name: letters make {expect['spelled_last']!r}, teacher={teacher.get('last_name')!r}")
    if expect.get("empty") and not teacher.get("empty"):
        diffs.append(f"expected nothing given, teacher read {teacher}")
    return diffs


# -------------------------------------------------------------------------------------------------------- rule parsers
_DR = r"(?:Dr\.|Doctor)\s+"


def rule_identity(node: str, reply: str, offer: dict | None) -> dict | None:
    """Rule labels for the scripts' on-script identity replies (they are templated). None = no rule applies."""
    r = reply.strip()
    empty = {"hcp_name": "", "last_name": "", "account": "", "location": "", "other_names": [], "has_first_and_last_name": False}
    if re.fullmatch(r"(Hi|Hello),? are you (still )?there\?", r):
        return empty
    if node == "id_who":
        m = re.fullmatch(rf"({_DR}([A-Z][\w'-]+) ([A-Z][\w'-]+)), (.+?) in ([^,]+, [^.]+)\.?", r)
        if m:
            return {**empty, "hcp_name": m.group(1), "last_name": m.group(3), "account": m.group(4),
                    "location": m.group(5), "has_first_and_last_name": True}
        m = re.fullmatch(r"It was (.+?) in ([^,]+, [^.]+)\.?", r)
        if m:
            return {**empty, "account": m.group(1), "location": m.group(2)}
    if node == "id_name":
        m = re.fullmatch(r"([A-Z][a-z'-]+) ([A-Z][\w'-]+)\.?", r)
        if m:
            return {**empty, "hcp_name": m.group(0).rstrip("."), "last_name": m.group(2), "has_first_and_last_name": True}
    if node == "id_spell_last":
        m = re.fullmatch(r"((?:[A-Z]-)+[A-Z])\.?", r)
        if m:
            return {**empty, "last_name": m.group(1).replace("-", "").capitalize()}
    if node == "id_city_state":
        m = re.fullmatch(r"([A-Z][\w .'-]+, [A-Z][\w .'-]+?)\.?", r)
        if m:
            return {**empty, "location": m.group(1)}
    if node == "other_hcps_names":
        m = re.fullmatch(rf"({_DR}[A-Z][\w'-]+ [A-Z][\w'-]+) and ({_DR}[A-Z][\w'-]+ [A-Z][\w'-]+)\.?", r)
        if m:
            return {**empty, "other_names": [m.group(1), m.group(2)]}
    if node == "closing_insights" and r.startswith("The other two physicians in the group"):
        m = re.search(r"(Doctor [A-Z][\w'-]+)\.?$", r)
        # the visited doctor named at the end; the other two physicians are not named
        return {**empty, "hcp_name": m.group(1) if m else "", "last_name": m.group(1).split()[-1] if m else ""}
    return None


_OFFER = re.compile(r"I found (?P<doc>.+?) (?:affiliated with (?P<acct>.+?)(?: in (?P<loc>[^?]+?))?|in the roster)\.\s*Is that", re.S)


def parse_offer(bot: str) -> dict | None:
    m = _OFFER.search(bot)
    if not m:
        return None
    return {"doctor": m.group("doc").strip(), "account": (m.group("acct") or "").strip(), "location": (m.group("loc") or "").strip()}


# ------------------------------------------------------------------------------------------------------- the teacher
_TL = threading.local()


def _patch_failures():
    orig = comprehend._failed

    def failed(exc):
        _TL.failed = True
        orig(exc)
    comprehend._failed = failed


class Teacher:
    def __init__(self, budget: int):
        from callbot.config import Settings
        from callbot.debrief.tree import DebriefTree
        from callbot.llm.factory import build_llm_from_settings
        settings = Settings()
        guard = None
        try:
            from callbot.container import build_system
            guard = build_system(settings).compliance.guard_output
        except Exception as exc:  # the identity / match readings never use the guard
            print(f"(compliance guard not built: {type(exc).__name__}; identity/match do not use it)")
        self.comp = comprehend.Comprehender(build_llm_from_settings(settings, "classifier"), DebriefTree.load(),
                                            cache_path=str(CACHE / "readings.jsonl"),
                                            speaker=build_llm_from_settings(settings, "small"), guard=guard,
                                            memory=build_llm_from_settings(settings, "memory"))
        self.budget = budget
        self.lock = threading.Lock()
        self.skipped = 0
        _patch_failures()

    def _run(self, fn, *args):
        with self.lock:
            if self.comp.calls >= self.budget:
                self.skipped += 1
                return None
        _TL.failed = False
        got = fn(*args)
        if getattr(_TL, "failed", False):
            return "FAILED"
        return got.model_dump()

    def identity(self, question, reply):
        return self._run(self.comp.identity, question, reply)

    def match(self, offer, reply):
        return self._run(self.comp.match_reply, offer["doctor"], offer["account"], offer["location"], reply)


# ------------------------------------------------------------------------------------------------------- generation
class Lines(BaseModel):
    lines: list[str] = Field(default_factory=list)


DOCTORS = [("Matthew", "Fulton"), ("Lawrence", "Kim"), ("Priya", "Raman"), ("Gary", "Bose"), ("Xinzing", "Chao"),
           ("Yao", "Zijikh"), ("Anil", "Shah"), ("Siobhan", "O'Brien"), ("Kwame", "Okonkwo"), ("Maria", "Gonzalez-Ruiz"),
           ("Pieter", "van der Berg"), ("Rahul", "Venkataraman"), ("Jean-Luc", "Moreau"), ("Hye-jin", "Park"),
           ("Aisha", "Al-Farsi"), ("Ian", "McAllister"), ("Deepa", "Iyer"), ("Olumide", "Adeyemi"),
           ("Francesca", "DiNapoli"), ("Kai", "Ng"), ("Robert", "Thomas"), ("Daniel", "James"), ("Eduardo", "Block"),
           ("William", "Veith"), ("Adam", "Mercer"), ("Todd", "Weiser"), ("Nicole", "Avery"), ("Heather", "McCall"),
           ("Samuel", "Ortiz"), ("Katherine", "O'Dell"), ("Martin", "Patel"), ("Benjamin", "Shen"), ("Grace", "Nguyen"),
           ("Tomasz", "Wisniewski"), ("Leila", "Haddad"), ("Marcus", "Reed"), ("Sofia", "Lindqvist"), ("Omar", "Farouk")]
ACCOUNTS = [("The Uro Group", "Cincinnati", "Ohio"), ("Boston Medical Center", "Boston", "Massachusetts"),
            ("Cleveland Clinic", "Cleveland", "Ohio"), ("Temple Urology Clinic", "Princeton", "New Jersey"),
            ("Lakeside Urology Associates", "Tampa", "Florida"), ("Northside Urology Group", "Raleigh", "North Carolina"),
            ("Summit Urologic Oncology", "Denver", "Colorado"), ("Regional Urology Institute", "San Antonio", "Texas"),
            ("Capital Bladder Cancer Center", "Richmond", "Virginia"), ("Valley Urology Specialists", "Phoenix", "Arizona"),
            ("St. Luke's Urology", "Kansas City", "Missouri"), ("UroPartners of Dayton", "Dayton", "Ohio"),
            ("Piedmont Urology Associates", "Winston-Salem", "North Carolina"), ("Mercy Health Urology", "Mason", "Ohio"),
            ("Lone Star Urology", "Fort Worth", "Texas"), ("Great Lakes Urology", "Grand Rapids", "Michigan"),
            ("Pacific Coast Urology Partners", "San Diego", "California"), ("Bayou Urology Clinic", "Baton Rouge", "Louisiana"),
            ("Inland Northwest Urology", "Coeur d'Alene", "Idaho"), ("Harbor Point Urology", "Seattle", "Washington")]
OFFICES = ["Mason", "Blue Ash", "West Chester", "Beachwood", "the downtown campus", "the north campus", "Brookline",
           "Clearwater", "Cary", "Lakewood", "the ASC", "the satellite office"]

# (node, kind, description, calls, expectation for the rule check: which fields the words should contain)
IDENTITY_KINDS = [
    ("id_who", "full_casual", "names the doctor (first and last name), the account and its city and state, conversationally", 8),
    ("id_who", "asr_lower", "gives the doctor, account and city/state but as a speech-to-text transcript: all lower case, "
     "little punctuation, 'dr' often glued to the name ('dr.gary bose', 'dr shah'), maybe a filler like 'I have met' or 'I have visited'", 8),
    ("id_who", "doctor_only", "names ONLY the doctor, often only the last name ('met dr patel'), no account, no place", 5),
    ("id_who", "account_only", "names ONLY the account or practice, no doctor name, no city ('I have met at boston medical center')", 5),
    ("id_who", "account_city", "gives the account and the city (and maybe state) but NO doctor name", 3),
    ("id_who", "doctor_city", "gives the doctor and the city/state but NOT the account name", 3),
    ("id_who", "other_doc_passing", "gives the doctor, account and place, AND mentions ANOTHER physician in passing (a partner who "
     "dropped in, a covering doctor, a colleague they also saw) - name that other physician too: {other}", 7),
    ("id_who", "staff_named", "gives the doctor and the account, and also names a NON-physician (a nurse, the office manager, a PA, "
     "the scheduler) by name - that person is not a doctor", 4),
    ("id_who", "self_correct", "corrects themselves mid-reply on the doctor's name or the account ('Dr. Kim - sorry, Dr. Kahn', "
     "'at Temple - no, at Lakeside'); the corrected version is the one they mean", 5),
    ("id_who", "spelled_inline", "gives the doctor's name and SPELLS the last name letter by letter, plus the account", 4),
    ("id_who", "first_name_only", "names the doctor only by FIRST name ('I have met Dr. {first}') with no last name, maybe the account", 3),
    ("id_who", "will_do", "does NOT give the information yet: agrees or stalls ('sure', 'yeah one sec', 'yes I am', 'hold on let me "
     "pull it up', 'okay'), or asks if the assistant is there - NO names, NO account, NO place at all", 4),
    ("id_who", "rambling", "gives doctor, account and place buried in chatter about the day, traffic or the visit", 4),
    ("id_name", "full", "gives the doctor's first and last name, in varied forms ('It's Dr. X Y', 'X Y', 'first name X, last name Y')", 3),
    ("id_name", "asr_lower", "gives the first and last name as a lower-case speech-to-text transcript, 'dr.' glued on sometimes", 4),
    ("id_name", "last_only", "gives ONLY the last name ('just Dr. Y', 'it's Y')", 3),
    ("id_name", "unsure_first", "does not know the first name and says so, gives the last name", 3),
    ("id_name", "spelled", "gives the name and spells the last name letter by letter", 3),
    ("id_name", "will_do", "agrees but gives NO name yet ('sure', 'one second', 'let me check my notes', 'yeah hang on') - no name at all", 3),
    ("id_name", "with_account", "gives the first and last name and also repeats the account or city", 2),
    ("id_name", "self_correct", "gives a name then corrects it ('Michael - no, Martin Patel')", 3),
    ("id_name", "first_only", "gives only the FIRST name ('it's {first}, I don't remember the last name')", 2),
    ("id_spell_last", "letters", "spells the last name letter by letter in varied formats: 'S-H-A-H', 's h a h', 'S. H. A. H.', "
     "lower or upper case, with or without saying the name", 5),
    ("id_spell_last", "phonetic", "spells the last name with phonetic helpers ('F as in Frank, U, L, T as in Tom...', NATO words, "
     "'B like boy')", 5),
    ("id_spell_last", "name_and_spelling", "says the last name and then spells it, or spells it and then says it", 3),
    ("id_spell_last", "will_do", "agrees to spell but does NOT spell yet ('sure', 'yeah', 'okay one sec', 'sure thing') - no letters, no name", 4),
    ("id_spell_last", "no_spelling", "repeats the name instead of spelling it ('it's {last}', 'shah gouse') - no letters", 3),
    ("id_spell_last", "full_identity_again", "ignores the spelling request and gives the whole thing again: doctor, account, city "
     "('I have met dr.{first} {last} at {account}, {city}')", 3),
    ("id_spell_last", "correct_letter", "spells, gets a letter wrong and corrects it ('K-A-H - no - K-A-H-N')", 3),
    ("id_spell_last", "double_letter", "spells a last name with a doubled letter using 'double' ('M-c-C-A-L-L' as 'M C C A double L')", 2),
    ("id_city_state", "city_state", "gives the city and state in varied forms ('Tampa, Florida', 'Cincinnati OH', 'it's in Denver Colorado')", 3),
    ("id_city_state", "asr_lower", "gives city and state in lower case speech-to-text style, no punctuation", 3),
    ("id_city_state", "city_only", "gives only the city", 2),
    ("id_city_state", "state_only", "gives only the state, or a state abbreviation", 2),
    ("id_city_state", "account_instead", "names the account / hospital instead of a city ('boston medical center')", 3),
    ("id_city_state", "will_do", "agrees but gives NO place yet ('sure', 'yes', 'one sec', 'let me check') - no place at all", 4),
    ("id_city_state", "office_site", "gives a specific office or campus with the city ('their {office} office, in {city}')", 2),
    ("id_city_state", "with_doctor", "gives the city and state and repeats the doctor's name", 2),
    ("other_hcps_names", "both", "gives the full names of the two other physicians, varied forms", 3),
    ("other_hcps_names", "asr_lower", "gives two other physicians' names lower case speech-to-text style", 2),
    ("other_hcps_names", "one_known", "knows one other physician's name but not the other's", 3),
    ("other_hcps_names", "unknown", "does not know their names - NO names given", 3),
    ("other_hcps_names", "will_do", "agrees but gives no names yet ('sure', 'one sec')", 2),
    ("other_hcps_names", "with_roles", "gives the names with their roles ('Dr. Lee, the oncologist, and Dr. ...')", 2),
    ("closing_insights", "other_doc", "adds an insight that mentions ANOTHER physician at the account by name ({other})", 3),
    ("closing_insights", "nothing", "has nothing more to add, no names", 2),
    ("closing_insights", "staff_only", "adds an insight naming only non-physician staff (a nurse, office manager) by name", 2),
    ("id_who", "ready_and_names", "(this is the reply to 'Ready to capture the call notes?') says they are ready AND already names who "
     "they saw and maybe the account", 4),
]
MATCH_KINDS = [
    ("id_confirm_match", "confirm_plain", "confirms it is the right doctor and account, varied wording", "CONFIRMS", 4),
    ("id_confirm_match", "confirm_other_physician", "CONFIRMS the match, and in the same breath mentions ANOTHER physician "
     "({other}) - covering, a partner who joined, a colleague discussed ('Yes, that's correct - and we also mentioned Dr. Reed as "
     "covering'). The match itself is right.", "CONFIRMS", 8),
    ("id_confirm_match", "confirm_extra", "confirms and adds unrelated information about the visit or the day", "CONFIRMS", 3),
    ("id_confirm_match", "confirm_repeat", "confirms by repeating the same doctor, account or city in other or shortened words", "CONFIRMS", 3),
    ("id_confirm_match", "other_account", "it IS that doctor, but the rep met them at a DIFFERENT account / hospital: {alt_account}",
     "SAME_DOCTOR_OTHER_PLACE", 5),
    ("id_confirm_match", "other_office", "it IS that doctor and account, but at a different office, campus or city: {office}",
     "SAME_DOCTOR_OTHER_PLACE", 5),
    ("id_confirm_match", "other_doctor", "the rep met a DIFFERENT doctor - {other} (a partner, a namesake) - and says so", "OTHER_DOCTOR", 5),
    ("id_confirm_match", "other_doctor_account", "a DIFFERENT doctor ({other}) at a different account ({alt_account})", "OTHER_DOCTOR", 3),
    ("id_confirm_match", "rejects", "says that is wrong / not the one, WITHOUT saying what is different", "REJECTS_NO_DETAIL", 4),
    ("id_confirm_match", "unclear", "neither confirms nor rejects: asks back ('which Kim?', 'sorry, what?'), asks to wait, or says "
     "something off the point", "UNCLEAR", 5),
    ("id_confirm_match", "asr_lower", "replies in lower-case speech-to-text style, no punctuation - a MIX: some confirm, some give "
     "another account ('no account is boston medical center'), some another doctor", None, 5),
    ("id_confirm_match", "spelling_fix", "says it is the right person but the name is spelled or pronounced differently, or the "
     "first name is off", None, 3),
    ("id_what_differs", "account", "(the rep had said the match was wrong; asked 'what should I change - the doctor or the account?') "
     "says it is the account: {alt_account}", "SAME_DOCTOR_OTHER_PLACE", 3),
    ("id_what_differs", "doctor", "(asked 'what should I change - the doctor or the account?') says it is the doctor: {other}",
     "OTHER_DOCTOR", 3),
    ("id_what_differs", "office", "(asked 'what should I change?') says it is the office / city: {office}", "SAME_DOCTOR_OTHER_PLACE", 2),
    ("id_what_differs", "both", "(asked 'what should I change?') says both: {other} at {alt_account}", "OTHER_DOCTOR", 2),
    ("id_what_differs", "nothing", "(asked 'what should I change?') says actually nothing, the match was right", "CONFIRMS", 2),
    ("id_what_differs", "unclear", "(asked 'what should I change?') is unsure or asks back, no detail", None, 2),
]
SEEDS = ["The rep is brisk and uses shorthand.", "The rep rambles and hedges.", "The rep is dictating while driving.",
         "The rep is precise and formal.", "The rep is tired at the end of a long day."]


def situation(rng: random.Random) -> dict:
    (first, last), (ofirst, olast) = rng.sample(DOCTORS, 2)
    (acct, city, state), (alt, _, _) = rng.sample(ACCOUNTS, 2)
    return {"first": first, "last": last, "doctor": f"Dr. {first} {last}", "account": acct, "city": city, "state": state,
            "other": f"Dr. {ofirst} {olast}", "other_last": olast, "alt_account": alt, "office": rng.choice(OFFICES)}


def question_for(node: str, kind: str, sit: dict, rng: random.Random) -> str:
    from callbot.debrief.tree import DebriefTree
    tree = DebriefTree.load()
    if kind == "ready_and_names":
        return tree.canonical("id_who")     # the memory reads the ready reply against the canonical id_who question
    if node == "id_confirm_match":
        return (rng.choice(ACKS) + f"I found {sit['doctor']} affiliated with {sit['account']} in {sit['city']}, {sit['state']}. "
                "Is that the same HCP and account you visited?")
    wording = rng.choice(tree.node(node).ask)
    wording = re.sub(r"\{\w+\}", "the doctor", wording)
    pre = rng.choice(SPELL_PREFIX) if node == "id_spell_last" else ""
    return rng.choice(ACKS) + pre + wording


def generate(jobs: list, limit_calls: int, workers: int) -> tuple[list, int]:
    from callbot.config import Settings
    from callbot.llm.factory import build_llm_from_settings
    path = CACHE / "generated.json"
    store = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    todo = [j for j in jobs if j["key"] not in store][:limit_calls]
    used = 0
    if todo:
        large = build_llm_from_settings(Settings(), "large")
        lock = threading.Lock()

        def write(job):
            system = ("You write realistic spoken replies of a pharmaceutical sales rep to a voice assistant that logs their visit "
                      "to a urologist. Vary length, wording and form a lot; replies are what a speech-to-text system transcribed. "
                      + job["seed"] + " Never add explanations. Return JSON {\"lines\": [...]}.")
            user = (f"The situation: the rep visited {job['sit']['doctor']} at {job['sit']['account']} in {job['sit']['city']}, "
                    f"{job['sit']['state']}.\nThe assistant said: \"{job['question']}\"\n"
                    f"Write {job['n']} different replies where the rep {job['desc']}.")
            try:
                got = large.complete(system=system, response_model=Lines, messages=[{"role": "user", "content": user}]).lines
                got = [g.strip() for g in got if isinstance(g, str) and g.strip()][: job["n"]]
            except Exception as exc:
                print("generation failed:", type(exc).__name__)
                got = None
            with lock:
                if got:
                    store[job["key"]] = got
            return 1

        with ThreadPoolExecutor(workers) as pool:
            used = sum(pool.map(write, todo))
        CACHE.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(store, ensure_ascii=False, indent=0), encoding="utf-8")
    out = []
    for j in jobs:
        for i, line in enumerate(store.get(j["key"], [])):
            out.append((j, i, line))
    return out, used


def make_jobs(rng: random.Random, scale: float) -> list:
    jobs = []
    for node, kind, desc, calls in IDENTITY_KINDS:
        for c in range(max(1, round(calls * scale))):
            sit = situation(rng)
            jobs.append({"key": f"id|{node}|{kind}|{c}", "head": "identity", "node": node, "kind": kind, "sit": sit,
                         "desc": desc.format(**sit), "rule": None, "seed": rng.choice(SEEDS), "n": 8,
                         "question": question_for(node, kind, sit, rng)})
    for node, kind, desc, verdict, calls in MATCH_KINDS:
        for c in range(max(1, round(calls * scale))):
            sit = situation(rng)
            offer_q = (f"I found {sit['doctor']} affiliated with {sit['account']} in {sit['city']}, {sit['state']}. "
                       "Is that the same HCP and account you visited?")
            q = offer_q if node == "id_confirm_match" else "What should I change - the doctor or the account?"
            jobs.append({"key": f"match|{node}|{kind}|{c}", "head": "match", "node": node, "kind": kind, "sit": sit,
                         "desc": desc.format(**sit), "rule": verdict, "seed": rng.choice(SEEDS), "n": 8,
                         "question": rng.choice(ACKS) + q, "offer_q": offer_q})
    return jobs


def expectation(job: dict, reply: str) -> dict:
    """What the rep's words contain, found by string search on the situation the generator was given."""
    sit, kind = job["sit"], job["kind"]
    has = lambda v: find_span(reply, v) is not None  # noqa: E731
    exp: dict = {}
    if kind == "will_do" or (job["node"] == "other_hcps_names" and kind == "unknown"):
        return {"empty": True}
    spelled = find_spelled(reply, sit["last"])
    if job["node"] == "id_spell_last":
        exp["spelled_last"] = sit["last"] if spelled else ""
        return exp
    if job["node"] in ("id_who", "id_name"):
        exp["doctor"] = has(sit["last"]) or has(sit["first"]) or bool(spelled)
    if job["node"] in ("id_who", "id_city_state"):
        exp["account"] = has(sit["account"]) or has(sit["alt_account"])
        exp["location"] = has(sit["city"]) or has(sit["state"])
    if job["node"] in ("id_who", "closing_insights") and kind in ("other_doc_passing", "other_doc", "staff_named", "nothing", "staff_only"):
        exp["other"] = has(sit["other_last"])
    if job["node"] == "id_city_state":
        exp.pop("account")   # an account named there may be read either way; not a rule
    return exp


# -------------------------------------------------------------------------------------------------------------- build
def split_of_script(sid: str) -> str:
    if int(sid) % 5 == 0:
        return "test"
    return "val" if int(sid) % 10 == 1 else "train"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="quick run: at most N items per source and N generation calls")
    ap.add_argument("--budget", type=int, default=3000, help="teacher calls (cache misses)")
    ap.add_argument("--gen-budget", type=int, default=300, help="generation calls")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--corpus-teacher", type=int, default=420, help="unique on-script replies checked by the teacher")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    CACHE.mkdir(parents=True, exist_ok=True)
    rng = random.Random(5)
    teacher = Teacher(max(0, args.budget - args.workers))
    items: list[dict] = []
    review: list[list] = []
    counters = Counter()

    def rv(item, rule, teach, why):
        inp = item["input"]
        summ = " | ".join(f"{k}={v}" for k, v in inp.items())
        review.append([item["id"], summ, json.dumps(rule, ensure_ascii=False) if rule is not None else "",
                       json.dumps(teach, ensure_ascii=False) if teach is not None else "", why])
        item["review"] = True

    # ---------------- 1. domain scripts
    from callbot.debrief.corpus import load_corpus
    from callbot.debrief.inventory import Inventory
    inv = Inventory.load()
    scripts = load_corpus()
    corpus_rows = []   # (split, script id, turn index, node, question, reply, offer)
    for s in scripts:
        offer = None
        for t in s.turns:
            m = inv.match(t.ai)
            if m and m[0] == "id_confirm_match":
                offer = parse_offer(t.ai)
        for ti, t in enumerate(s.turns):
            m = inv.match(t.ai)
            if not m or m[0] not in IDENTITY_NODES + MATCH_NODES:
                continue
            corpus_rows.append((split_of_script(s.id), s.id, ti, m[0], t.ai, t.user, parse_offer(t.ai) if m[0] in MATCH_NODES else offer))
    # keep: every distinct reply per (split, node) up to 3 occurrences; 'Yes.' to the roster match and presence checks capped
    seen = Counter()
    cap = {"match": 25, "presence": 12}
    kept = []
    for row in corpus_rows:
        split, sid, ti, node, q, reply, offer = row
        kind = "match" if node in MATCH_NODES else ("presence" if re.search(r"are you (still )?there", reply) else "")
        k = (split, node, kind or reply)
        seen[k] += 1
        if seen[k] > (cap.get(kind, 3)):
            continue
        kept.append(row)
    if args.limit:
        kept = kept[: args.limit * 6]
    # the teacher checks the unique replies (all rare nodes; a sample of id_who)
    uniq = {}
    for split, sid, ti, node, q, reply, offer in kept:
        if node in IDENTITY_NODES:
            uniq.setdefault((node, reply), q)
    uniq_keys = sorted(uniq)
    rng.shuffle(uniq_keys)
    who = [k for k in uniq_keys if k[0] == "id_who"]
    rest = [k for k in uniq_keys if k[0] != "id_who"]
    chosen = rest + who
    chosen = chosen[: (args.limit * 2 if args.limit else args.corpus_teacher)]
    with ThreadPoolExecutor(args.workers) as pool:
        corpus_teach = dict(zip(chosen, pool.map(lambda k: teacher.identity(uniq[k], k[1]), chosen)))
    for split, sid, ti, node, q, reply, offer in kept:
        base = {"model": MODEL, "source": "domain_scripts", "source_id": f"script:{sid}:turn{ti}", "split": split}
        if node in MATCH_NODES:
            if not offer:
                continue
            item = {**base, "id": f"m5-scr-{sid}-{ti}", "head": "match",
                    "input": {"question": q, "offered_doctor": offer["doctor"], "offered_account": offer["account"],
                              "offered_location": offer["location"], "reply": reply},
                    "label": "CONFIRMS" if reply.strip().rstrip(".").lower() == "yes" else None, "label_source": "rule"}
            if item["label"] is None:
                continue
            items.append(item)
            continue
        rule = rule_identity(node, reply, offer)
        item = {**base, "id": f"m5-scr-{sid}-{ti}", "head": "identity", "input": {"question": q, "reply": reply}}
        t_raw = corpus_teach.get((node, reply))
        if rule is None and (t_raw is None or t_raw == "FAILED"):
            counters["corpus_no_rule_no_teacher"] += 1
            continue
        if rule is not None:
            label, spans, problems = identity_label(reply, rule)
            item.update(label=label, spans=spans, label_source="rule")
            if problems:
                rv(item, rule, None, "rule values not located: " + "; ".join(problems))
            if t_raw and t_raw != "FAILED":
                tl, _, _ = identity_label(reply, t_raw)
                item["teacher_label"] = tl
                diffs = compare_identity(label, tl)
                if diffs:
                    item["disagreement"] = diffs
                    rv(item, label, tl, "rule vs teacher: " + "; ".join(diffs))
        else:
            label, spans, problems = identity_label(reply, t_raw)
            item.update(label=label, spans=spans, label_source=TEACHER)
            if problems:
                rv(item, None, label, "teacher values not located: " + "; ".join(problems))
        items.append(item)
    if t := [v for v in corpus_teach.values() if v == "FAILED"]:
        counters["corpus_teacher_failed"] += len(t)

    # ---------------- 2. identity bank, dev half only
    bank = json.loads(Path(".debrief_cache/identity_bank.json").read_text(encoding="utf-8"))
    dev_rows = [r for k, v in bank.items() if k.startswith("dev") for r in v]
    if args.limit:
        dev_rows = dev_rows[: args.limit * 2]
    with ThreadPoolExecutor(args.workers) as pool:
        bank_t = list(pool.map(lambda r: teacher.match({"doctor": r[0], "account": r[1], "location": r[2]}, r[5]), dev_rows))
    for i, (r, t_raw) in enumerate(zip(dev_rows, bank_t)):
        doctor, account, place, kind, want, reply = r
        if t_raw is None or t_raw == "FAILED":
            counters["bank_dropped"] += 1
            continue
        q = f"I found {doctor} affiliated with {account} in {place}. Is that the same HCP and account you visited?"
        verdict, spans, problems = match_label(reply, t_raw)
        item = {"id": f"m5-bank-{i}", "model": MODEL, "head": "match",
                "input": {"question": q, "offered_doctor": doctor, "offered_account": account, "offered_location": place,
                          "reply": reply}, "label": verdict, "spans": spans, "source": "identity_bank_dev",
                "source_id": f"identity_bank:dev/6:{i}:{kind}", "label_source": TEACHER, "split": "train",
                "rule_label": want, "rule_source": "bank_intent"}
        if verdict != want:
            item["disagreement"] = [f"bank intent {want} vs teacher {verdict}"]
            rv(item, want, verdict, "bank intent vs teacher")
        if problems:
            rv(item, None, t_raw, "; ".join(problems))
        items.append(item)

    # ---------------- 3. live-dev transcripts (a, b, c train; d test)
    live_jobs = []
    for x in "abcd":
        d = json.loads(Path(f"training_data/_sources/live_dev_{x}.json").read_text(encoding="utf-8"))
        split = "test" if x == "d" else "train"
        for ci, call in enumerate(d["calls"]):
            for li, line in enumerate(call["lines"]):
                node, bot, rep = line.get("node"), line.get("bot") or "", line.get("rep") or ""
                if not rep:
                    continue
                sid = f"live_dev_{x}:call{ci}:line{li}"
                if node in MATCH_NODES:
                    offer = parse_offer(bot)
                    if offer:
                        live_jobs.append(("match", split, sid, bot, rep, offer, node))
                elif node in IDENTITY_NODES:
                    live_jobs.append(("identity", split, sid, bot, rep, None, node))
                elif node == "greet_ready" and re.search(r"\bDr\.?\s|\bDoctor\s", rep):
                    from callbot.debrief.tree import DebriefTree
                    live_jobs.append(("identity", split, sid, DebriefTree.load().canonical("id_who"), rep, None, "greet_ready->id_who"))
    if args.limit:
        live_jobs = live_jobs[: args.limit * 3]

    def run_live(j):
        return teacher.match(j[5], j[4]) if j[0] == "match" else teacher.identity(j[3], j[4])
    with ThreadPoolExecutor(args.workers) as pool:
        live_t = list(pool.map(run_live, live_jobs))
    for (head, split, sid, q, rep, offer, node), t_raw in zip(live_jobs, live_t):
        if t_raw is None or t_raw == "FAILED":
            counters["live_dropped"] += 1
            continue
        base = {"id": "m5-" + sid.replace(":", "-"), "model": MODEL, "source": "live_dev", "source_id": sid + f":{node}",
                "label_source": TEACHER, "split": split}
        if head == "match":
            verdict, spans, problems = match_label(rep, t_raw)
            item = {**base, "head": "match", "input": {"question": q, "offered_doctor": offer["doctor"],
                    "offered_account": offer["account"], "offered_location": offer["location"], "reply": rep},
                    "label": verdict, "spans": spans}
        else:
            label, spans, problems = identity_label(rep, t_raw)
            item = {**base, "head": "identity", "input": {"question": q, "reply": rep}, "label": label, "spans": spans}
        if problems:
            rv(item, None, t_raw, "teacher values not located: " + "; ".join(problems))
        items.append(item)

    # ---------------- 4. domain review calls (test only; hand labels, teacher kept alongside)
    review_items = domain_review_items()
    if args.limit:
        review_items = review_items[: args.limit * 2]

    def run_review(it):
        inp = it["input"]
        if it["head"] == "match":
            return teacher.match({"doctor": inp["offered_doctor"], "account": inp["offered_account"],
                                  "location": inp["offered_location"]}, inp["reply"])
        return teacher.identity(inp["question"], inp["reply"])
    with ThreadPoolExecutor(args.workers) as pool:
        rev_t = list(pool.map(run_review, review_items))
    for it, t_raw in zip(review_items, rev_t):
        if t_raw and t_raw != "FAILED":
            if it["head"] == "match":
                tv, _, _ = match_label(it["input"]["reply"], t_raw)
                it["teacher_label"] = tv
                if tv != it["label"]:
                    it["disagreement"] = [f"hand {it['label']} vs teacher {tv}"]
                    rv(it, it["label"], tv, "domain review hand label vs teacher")
            else:
                tl, _, _ = identity_label(it["input"]["reply"], t_raw)
                it["teacher_label"] = tl
                diffs = compare_identity(it["label"], tl)
                if diffs:
                    it["disagreement"] = diffs
                    rv(it, it["label"], tl, "domain review hand label vs teacher: " + "; ".join(diffs))
        if it.pop("doubt", None):
            rv(it, it["label"], it.get("teacher_label"), "doubtful hand label: " + it.get("note", ""))
        items.append(it)

    # ---------------- 5. generated replies (gpt-5.4 writes, the teacher labels, a string check cross-checks)
    jobs = make_jobs(random.Random(55), 1.0)   # its own rng: the same key always has the same situation
    gen_calls_allowed = min(args.gen_budget, args.limit if args.limit else args.gen_budget)
    generated, gen_used = generate(jobs, gen_calls_allowed, args.workers)
    if args.limit:
        generated = generated[: args.limit * 10]

    def run_gen(g):
        job, i, line = g
        if job["head"] == "match":
            s = job["sit"]
            return teacher.match({"doctor": s["doctor"], "account": s["account"], "location": f"{s['city']}, {s['state']}"}, line)
        return teacher.identity(job["question"], line)
    with ThreadPoolExecutor(args.workers) as pool:
        gen_t = list(pool.map(run_gen, generated))
    seen_lines = set()
    for (job, i, line), t_raw in zip(generated, gen_t):
        if (job["head"], job["node"], line.lower()) in seen_lines:
            continue
        seen_lines.add((job["head"], job["node"], line.lower()))
        if t_raw is None or t_raw == "FAILED":
            counters["generated_dropped_" + ("budget" if t_raw is None else "failed")] += 1
            continue
        sid = f"{job['key']}|{i}"
        base = {"id": "m5-gen-" + re.sub(r"[^A-Za-z0-9]+", "-", sid), "model": MODEL, "source": "generated",
                "source_id": sid, "label_source": TEACHER, "split": "train", "gen_kind": f"{job['node']}/{job['kind']}"}
        if job["head"] == "match":
            s = job["sit"]
            verdict, spans, problems = match_label(line, t_raw)
            item = {**base, "head": "match", "input": {"question": job["question"], "offered_doctor": s["doctor"],
                    "offered_account": s["account"], "offered_location": f"{s['city']}, {s['state']}", "reply": line},
                    "label": verdict, "spans": spans}
            if job["rule"]:
                item["rule_label"], item["rule_source"] = job["rule"], "generator_intent"
                if job["rule"] != verdict:
                    item["disagreement"] = [f"generator intent {job['rule']} vs teacher {verdict}"]
                    rv(item, job["rule"], t_raw, f"generator intent vs teacher ({job['kind']})")
        else:
            label, spans, problems = identity_label(line, t_raw)
            item = {**base, "head": "identity", "input": {"question": job["question"], "reply": line}, "label": label, "spans": spans}
            exp = expectation(job, line)
            diffs = compare_presence(exp, label)
            if diffs:
                item["rule_check"] = exp
                item["disagreement"] = diffs
                rv(item, exp, label, f"string check vs teacher ({job['kind']}): " + "; ".join(diffs))
        if problems:
            rv(item, None, t_raw, "teacher values not located: " + "; ".join(problems))
        items.append(item)

    # ---------------- write
    by_split = defaultdict(list)
    for it in items:
        by_split[it["split"]].append(it)
    for split in ("train", "val", "test"):
        with (OUT / f"{split}.jsonl").open("w", encoding="utf-8") as fh:
            for it in by_split[split]:
                fh.write(json.dumps(it, ensure_ascii=False) + "\n")
    with (OUT / "review.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "input", "rule_label", "teacher_label", "why"])
        w.writerows(review)
    stats = make_stats(items, teacher, gen_used, counters, len(review))
    (OUT / "stats.json").write_text(json.dumps(stats, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k: stats[k] for k in ("totals", "teacher_calls", "generation_calls", "failed_calls", "review_items",
                                             "rare")}, indent=1))
    print(comprehend.failure_report() or "no failed model calls")


def label_key(it: dict) -> str:
    if it["head"] == "match":
        return it["label"]
    lab = it["label"]
    if lab["empty"]:
        return "EMPTY"
    parts = [f for f, k in (("DOCTOR", "doctor"), ("LAST", "last_name"), ("ACCOUNT", "account"), ("LOCATION", "location"))
             if lab.get(k)]
    if lab.get("other_physicians"):
        parts.append("OTHER")
    if lab.get("last_name_spelled"):
        parts.append("SPELLED")
    return "+".join(parts)


def make_stats(items, teacher, gen_used, counters, n_review) -> dict:
    per = defaultdict(Counter)
    fields = defaultdict(Counter)
    for it in items:
        per[f"{it['split']}/{it['head']}"][label_key(it)] += 1
        if it["head"] == "identity":
            for f in ("doctor", "last_name", "account", "location"):
                fields[f"{it['split']}"][f] += bool(it["label"].get(f))
            fields[it["split"]]["other_physicians"] += bool(it["label"].get("other_physicians"))
            fields[it["split"]]["spelled"] += bool(it["label"].get("last_name_spelled"))
            fields[it["split"]]["has_first_and_last_name"] += bool(it["label"].get("has_first_and_last_name"))
            fields[it["split"]]["empty"] += bool(it["label"].get("empty"))
    rare = Counter()
    for it in items:
        k = it["split"]
        if it["head"] == "match" and it["label"] in ("OTHER_DOCTOR", "SAME_DOCTOR_OTHER_PLACE", "REJECTS_NO_DETAIL", "UNCLEAR"):
            rare[f"{k}/match_{it['label']}"] += 1
        if it["head"] == "match" and it["label"] == "CONFIRMS" and re.search(r"\b(dr\.?|doctor)\s", it["input"]["reply"], re.I) \
                and it.get("gen_kind", "").endswith("confirm_other_physician"):
            rare[f"{k}/match_confirms_with_other_physician"] += 1
        if it["head"] == "identity":
            lab = it["label"]
            if lab["empty"]:
                rare[f"{k}/identity_empty(sure/will_do/nothing)"] += 1
            if lab.get("last_name_spelled"):
                rare[f"{k}/identity_spelled_last_name"] += 1
            if lab.get("other_physicians"):
                rare[f"{k}/identity_other_physician"] += 1
            if lab.get("account") and not lab.get("doctor"):
                rare[f"{k}/identity_account_without_doctor"] += 1
    return {
        "totals": {s: sum(1 for it in items if it["split"] == s) for s in ("train", "val", "test")},
        "per_split_head_label": {k: dict(v.most_common()) for k, v in sorted(per.items())},
        "identity_field_counts": {k: dict(v) for k, v in fields.items()},
        "per_source": dict(Counter(f"{it['split']}/{it['source']}" for it in items)),
        "per_label_source": dict(Counter(f"{it['split']}/{it['label_source']}" for it in items)),
        "rare": dict(sorted(rare.items())),
        "disagreements": sum(1 for it in items if it.get("disagreement")),
        "review_items": n_review,
        "teacher_calls": teacher.comp.calls, "teacher_cache_hits": teacher.comp.hits,
        "teacher_skipped_over_budget": teacher.skipped,
        "generation_calls": gen_used,
        "failed_calls": comprehend.FAILURES["n"],
        "dropped": dict(counters),
    }


# ------------------------------------------------------------------------------------------------- domain review calls
def _ident(doctor="", last="", account="", location="", others=(), fl=False) -> dict:
    return {"hcp_name": doctor, "last_name": last, "account": account, "location": location, "other_names": list(others),
            "has_first_and_last_name": fl}


# (file suffix, rep reply) -> hand label: what a person reading the call knows it says (reviewer notes where they exist)
HAND = {
    ("163555_5a868f", "I have met at boston medical center"): _ident(account="boston medical center"),
    ("170311_c30373", "I have met Dr.Matthew"): _ident(doctor="Dr.Matthew"),     # reviewer: only the FIRST name was given
    ("132844_e01a9c", "I have met at Boston medical center"): _ident(account="Boston medical center"),
    ("132844_e01a9c", "Dr. flurton"): _ident(doctor="Dr. flurton", last="flurton"),
    ("161748_bdde99", "I have met dr.Matthew"): _ident(doctor="dr.Matthew"),     # reviewer: 'I have just mentioned dr's first name'
    ("170047_b2b141", "I have met"): _ident(),
    ("170047_b2b141", "Fulton"): _ident(doctor="Fulton", last="Fulton"),
    ("124144_fcb4f4", "I have met dr.fulton"): _ident(doctor="dr.fulton", last="fulton"),
    ("124144_fcb4f4", "matthew fulton"): _ident(doctor="matthew fulton", last="fulton", fl=True),
    ("130824_0341ae", "I have met with dr shah"): _ident(doctor="dr shah", last="shah"),
    ("130824_0341ae", "shah gouse"): _ident(doctor="shah gouse", last="gouse", fl=True),
    ("130824_0341ae", "s-h-a-h"): _ident(last="Shah"),
    ("130824_0341ae", "boston medical center"): _ident(account="boston medical center"),
    ("005649_18e18b", "I have visited dr.Gary bose at cleveland clinic. cleveland, Ohio"):
        _ident(doctor="dr.Gary bose", last="bose", account="cleveland clinic", location="cleveland, Ohio", fl=True),
    ("005649_18e18b", "sure"): _ident(),
    ("012149_dc5d17", "I have met dr.xinzing chao at cleveland clinic, cleveland Ohio"):
        _ident(doctor="dr.xinzing chao", last="chao", account="cleveland clinic", location="cleveland Ohio", fl=True),
    ("012149_dc5d17", "sure"): _ident(),
    ("012149_dc5d17", "cleveland Ohio"): _ident(location="cleveland Ohio"),
    ("014413_e39ca7", "I have met dr.yao zijikh at cleveland clinic. Cleveland Ohio"):
        _ident(doctor="dr.yao zijikh", last="zijikh", account="cleveland clinic", location="Cleveland Ohio", fl=True),
    ("014413_e39ca7", "sure"): _ident(),
    ("014413_e39ca7", "Cleveland, Ohio"): _ident(location="Cleveland, Ohio"),
}
HAND_MATCH = {("124144_fcb4f4", "no account is boston medical center"): "SAME_DOCTOR_OTHER_PLACE",
              ("124144_fcb4f4", "yes"): "CONFIRMS"}
DOUBT = {("130824_0341ae", "shah gouse"): "the rep said 'dr shah' before and then spelled s-h-a-h as the LAST name; read on its own "
                                          "the reply to 'first and last name' makes Gouse the last name",
         ("124144_fcb4f4", "yes"): "the rep had just said the account is Boston Medical Center and the bot re-offered the same "
                                   "match; 'yes' reads as CONFIRMS on its own, though the rep's earlier words contradict it"}
_IDQ = re.compile(r"who did you (meet|see)|first and last name|spell the last name|what city and state|full names?|"
                  r"additional insights|was that visit with Dr|who exactly", re.I)


def domain_review_items() -> list[dict]:
    out = []
    files = sorted(glob.glob("../feedbacks/*.json") + glob.glob("../feedbacks/feedback*/*.json"))
    for f in files:
        d = json.loads(Path(f).read_text(encoding="utf-8"))
        turns = [e for e in d.get("events", []) if e.get("type") == "turn"]
        suffix = "_".join(Path(f).stem.split("_")[-3:])[-13:]
        for i in range(1, len(turns)):
            q, rep = turns[i - 1].get("bot") or "", turns[i].get("rep") or ""
            node = ((turns[i - 1].get("raw") or {}).get("debrief") or {}).get("node") or ""
            key = (suffix, rep.strip())
            base = {"id": f"m5-rev-{suffix}-{i}", "model": MODEL, "source": "domain_review",
                    "source_id": f"{Path(f).name}:turn{i}:{node or 'legacy'}", "label_source": "domain_review", "split": "test"}
            if node in MATCH_NODES or (not node and parse_offer(q)):
                offer = parse_offer(q)
                if offer and key in HAND_MATCH:
                    it = {**base, "head": "match", "input": {"question": q, "offered_doctor": offer["doctor"],
                          "offered_account": offer["account"], "offered_location": offer["location"], "reply": rep},
                          "label": HAND_MATCH[key]}
                    it["spans"] = match_label(rep, {"account": "boston medical center"} if "boston" in rep else {})[1]
                    if key in DOUBT:
                        it["doubt"], it["note"] = True, DOUBT[key]
                    out.append(it)
                continue
            if (node in IDENTITY_NODES or (not node and _IDQ.search(q))) and key in HAND:
                label, spans, problems = identity_label(rep, HAND[key])
                it = {**base, "head": "identity", "input": {"question": q, "reply": rep}, "label": label, "spans": spans}
                if key in DOUBT:
                    it["doubt"], it["note"] = True, DOUBT[key]
                if problems:
                    it["doubt"], it["note"] = True, "; ".join(problems)
                out.append(it)
    return out


if __name__ == "__main__":
    main()
