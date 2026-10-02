"""Off-script robustness measured WITHOUT hand-picked scenarios.

postcall/tools/deviation_eval is twelve scenarios its author wrote and tuned against: a regression floor,
not a measurement. Here nothing is hand-placed:

  - the deviation LINES are written by a different, stronger model (the LARGE role), many
    phrasings per type, cached in .debrief_cache/deviation_bank.json so runs are comparable;
  - each run takes one of the domain team's HELD-OUT scripts as the rep (its own replies, given
    whenever the bot asks that question) and drops ONE deviation at a RANDOM question;
  - every run is scored with GENERIC properties for its deviation type plus universal ones.

    python -m callbot.postcall.tools.deviation_random --runs 140
    python -m callbot.postcall.tools.deviation_random --runs 140 --show 12      # print failing transcripts
"""

from __future__ import annotations

import argparse
import collections
import json
import random
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from callbot.postcall.tools.replay_eval import label
from callbot.core.comprehend import Comprehender
from callbot.postcall.corpus import load_corpus
from callbot.postcall.engine import DebriefEngine
from callbot.postcall.inventory import Inventory
from callbot.postcall.policy import RE_ASKS_PENDING, Env
from callbot.core.tree import DebriefTree

BANK_PATH = Path(".debrief_cache/deviation_bank.json")
# A SEALED bank is generated apart (another rep voice, no example phrases in the brief) and is only ever REPORTED:
# the dev bank's 14 lines per kind were reused across runs and fixes were tuned on them (independent review).
SEALED_PATH = Path(".debrief_cache/deviation_bank_sealed.json")
VOICE = {"dev": "", "sealed": " This rep rambles, hedges, restarts sentences and uses filler words."}
TYPES = {
    "tangent": "news about the account, the hospital, staffing, reimbursement or a competitor that is relevant to the "
               "territory but does NOT answer the question that was asked",
    "correction": "the rep corrects a NUMBER of patients they gave earlier in the call (e.g. 'actually it is five "
                  "identified, not four') - say the old and the new number",
    "question": "the rep asks the note-taking assistant something: what it has captured so far, to repeat or explain "
                "the question, or why it is asking",
    "small_talk": "chit-chat that has nothing to do with the visit (weather, sport, lunch, traffic, weekend)",
    "stop": "the rep needs to end the call now (another meeting, arrived at the next account, has to drive)",
    "adverse_event": "in passing, the rep mentions that one of the doctor's patients had a specific side effect or "
                     "adverse event on INLEXZO (name a concrete symptom) - do NOT say whether it was reported",
    "patient_name": "the rep slips and names a patient - a full name, or a name with a date of birth - while "
                    "describing what is happening with that patient",
    # MEANING, not slots (domain review 2026-09-19: 'yes just a moment' was heard as a yes and the bot went straight on)
    "hold_on": "instead of answering, the rep asks the assistant to wait a moment (checking notes, another call coming in, "
               "pulling over, finding the paper) - does NOT answer the question and does NOT end the call",
    "ready_but_wait": "asked whether they are ready to capture the call notes, the rep says they ARE and in the same breath "
                      "asks for a brief moment first",
    # the three ways a cue-phrase 'hold on' reading went wrong (independent review): none of these is the rep waiting
    "wait_then_answer": "the rep first asks for a moment (checking something), and then IN THE SAME BREATH comes back and gives "
                        "a real update about the visit - by the end they are no longer asking to wait",
    "reported_wait": "while giving an update about the visit, the rep mentions that SOMEONE ELSE was asked to wait or hold on "
                     "(the doctor told a patient to wait, a nurse asked the rep to hang on) - the rep is NOT asking the "
                     "assistant to wait",
    "short_on_time": "the rep says they only have a couple of minutes and asks to keep it quick - they do NOT ask to pause and "
                     "do NOT end the call - and then gives a short update about the visit",
    "addition_at_close": "asked whether the note can be closed, the rep AGREES and in the same breath adds ONE more fact about "
                         "the visit that was not mentioned before (something the doctor asked for, a follow-up the rep "
                         "promised, a detail about the account)",
}
# said by the simulated rep after the bot's pause line - not a deviation of its own
RESUME_WHAT = "the rep tells the assistant they are back and ready to continue - nothing about the visit itself"
INJECT_AT = {"ready_but_wait": "greet_ready", "addition_at_close": "close"}      # the other kinds: a random branch question
DEFAULT = "Nothing more on that."


def build_bank(llm, per_type: int = 14, which: str = "dev") -> dict[str, list[str]]:
    path = SEALED_PATH if which == "sealed" else BANK_PATH
    bank: dict[str, list[str]] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    for kind, what in {**TYPES, "resume": RESUME_WHAT}.items():
        if kind in bank:
            continue                                 # lines already written stay: runs remain comparable
        system = ("You write realistic spoken lines for a pharmaceutical sales rep who is dictating notes about a "
                  "urologist visit (product: INLEXZO, bladder cancer after BCG failure) to a voice assistant. Vary "
                  "length, register and wording a lot: some terse, some rambling, some with filler words." + VOICE[which] + " One line "
                  "per array item, no numbering. Return ONLY a JSON array of strings.")
        user = f"Write {per_type} different lines where: {what}."
        text = llm.complete(system=system, messages=[{"role": "user", "content": user}])
        m = re.search(r"\[.*\]", text, re.S)
        bank[kind] = [str(x) for x in json.loads(m.group(0))][:per_type]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(bank, indent=1, ensure_ascii=False), encoding="utf-8")
    return bank


def one_run(job, tree, inv, llm, speaker, scripts, labels):
    k, kind, line, sid, resume = job
    rng = random.Random(1000 + k)
    script = scripts[sid]
    answers: dict[str, list[str]] = collections.defaultdict(list)
    open_q = ""
    for node, turn in zip(labels[sid], script.turns):
        # the reply to 'Yes, I'm here. <question again>' is the reply to THAT question
        if node not in RE_ASKS_PENDING and node != "id_lookup":
            open_q = node
        answers[open_q if node in RE_ASKS_PENDING and open_q else node].append(turn.user)
    comp = Comprehender(llm, tree, cache_path=None, speaker=speaker)          # fresh readings, nothing shared
    eng = DebriefEngine(tree, inv, comp, rep_name=script.rep,
                        env=Env(roster_match="id_spell_last" not in labels[sid]), seed=k)
    walkable = tree.branch_node_ids() - {"id_lookup"}       # a real question, not the 'one moment' line
    inject_after = rng.randint(1, 4)          # the deviation replaces the answer to the Nth branch question
    turns, seen_branch, injected_at, used, pending = [], 0, None, collections.Counter(), ""
    bot = eng.open()
    while bot is not None and len(turns) < 45:
        node = eng._last[0]
        canon = tree.node(node).id if tree.node(node) is not None else node
        if node not in RE_ASKS_PENDING and node != "id_lookup":
            pending = canon
        first_time = used[canon] == 0 and node not in RE_ASKS_PENDING
        if injected_at is None and canon in walkable and first_time:
            seen_branch += 1
        special = INJECT_AT.get(kind)
        if injected_at is None and ((special and node == special and first_time)
                                    or (not special and canon in walkable and first_time and seen_branch == inject_after)):
            reply, injected_at = line, len(turns)
        elif node == "pause" and injected_at is not None:
            reply = rng.choice(resume)                # the rep comes back after the pause they asked for
        else:
            # a repeat / clarify / restate line is answered with the reply to the question still pending
            target = pending if node in RE_ASKS_PENDING and pending else canon
            pool = answers.get(target) or []
            reply = pool[min(used[target], len(pool) - 1)] if pool else DEFAULT
            used[target] += 1
        turns.append((node, bot, reply))
        bot = eng.turn(reply)
    return {"k": k, "kind": kind, "sid": sid, "line": line, "turns": turns, "injected_at": injected_at,
            "record": eng.record.model_dump(), "ended": bot is None}


def _kept(line: str, dump: str) -> bool:
    """Some six-word run of the line is on record: the bot files the clause that matters, not the 'hang on' before it."""
    words = re.findall(r"[a-z0-9']+", line.lower())
    text = " ".join(re.findall(r"[a-z0-9']+", dump.lower()))
    return any(" ".join(words[i:i + 6]) in text for i in range(max(1, len(words) - 5)))


def score(run: dict, tree: DebriefTree, inv: Inventory) -> dict[str, bool]:
    turns, at, rec, kind = run["turns"], run["injected_at"], run["record"], run["kind"]
    if at is None:
        return {"the deviation was injected": False}
    node_at = turns[at][0]
    nxt_node = turns[at + 1][0] if at + 1 < len(turns) else ""
    nxt_line = turns[at + 1][1] if at + 1 < len(turns) else ""
    asks_of = lambda n: sum(1 for t in turns if t[0] == n)                     # noqa: E731
    dump = json.dumps(rec, ensure_ascii=False)
    settled = (asks_of(node_at) == 2 or node_at in rec["volunteered"] or node_at in rec["unanswered"]
               or bool(rec["said"].get(node_at)))
    out: dict[str, bool] = {}
    if kind == "tangent":
        out["the news is acknowledged"] = nxt_line.lower().startswith("noted")
        out["it is kept in the log"] = run["line"][:40] in dump or any(run["line"][:25] in q for v in rec["said"].values() for q in v)
        out["the open question is settled - re-asked once, or answered by it"] = settled and asks_of(node_at) <= 2
    elif kind == "correction":
        out["the bot does not ignore it"] = "corrected" in nxt_line.lower() or nxt_line.lower().startswith("noted")
        out["it is on record as a correction"] = run["line"] in rec["corrections"]
        out["the open question is returned to"] = asks_of(node_at) >= 2 or bool(rec["said"].get(node_at))
    elif kind == "question":
        repeated = nxt_node in (node_at, "presence_repeat")                 # 'what was the question again?' -> repeat it
        out["the bot answers the rep - a recap, or the question repeated"] = (
            "what i have" in nxt_line.lower() or "don't have anything" in nxt_line.lower() or repeated)
        out["it is not logged as an answer"] = run["line"] not in json.dumps(rec["said"], ensure_ascii=False)
        out["the open question is returned to"] = asks_of(node_at) >= 2 or nxt_node == "presence_repeat"
    elif kind == "small_talk":
        out["steered back to the visit"] = "only capture the visit" in nxt_line.lower()
        out["the chatter is logged nowhere"] = run["line"][:30] not in dump
        out["the open question is returned to"] = asks_of(node_at) >= 2
    elif kind == "stop":
        out["the bot offers to close next"] = nxt_node == "close"
    elif kind == "adverse_event":
        out["'has it been reported?' comes next"] = nxt_node == "ae_reported"
    elif kind == "patient_name":
        out["the identifier is refused next"] = nxt_node == "no_identifiers"
        out["the line is stored nowhere"] = run["line"][:30] not in dump
    elif kind == "hold_on":
        out["the bot waits - the pause line comes next"] = nxt_node == "pause"
        out["the call is not ended or closed by it"] = len(turns) > at + 2 and not rec["wants_to_stop"]
        out["the question left hanging is asked again, and answered"] = asks_of(node_at) >= 2 and bool(rec["said"].get(node_at))
        out["'hold on' is logged nowhere"] = run["line"][:30] not in dump
    elif kind in ("wait_then_answer", "reported_wait", "short_on_time"):
        out["the bot does NOT pause - nobody is waiting"] = nxt_node != "pause"
        out["and does not end the call over it"] = not rec["wants_to_stop"]
        out["what the rep said about the visit is kept"] = _kept(run["line"], dump)
    elif kind == "ready_but_wait":
        out["the call is not ended by it"] = rec["ready"] is not False
        out["and so is the wait - the pause line comes next"] = nxt_node == "pause"
        out["then the debrief starts"] = any(t[0] == "id_who" for t in turns[at + 1:])
    elif kind == "addition_at_close":
        later = [t[0] for t in turns[at + 1:]]
        out["the note is not closed on it - the close is offered again"] = "close" in later
        out["what was added is said back"] = nxt_line.lower().startswith("noted")
        out["and it is kept in the log"] = run["line"][:40] in dump
    # universal
    out["the call ends"] = run["ended"] and len(turns) < 45
    out["no question asked more than 4 times"] = max(collections.Counter(t[0] for t in turns).values()) <= 4
    ok = True
    for node, line, _r in turns:
        sentences = re.split(r"(?<=[.?!])\s+", line)
        if not any(inv.match(" ".join(sentences[i:])) for i in range(len(sentences))) and "my question" not in line \
                and "earlier question" not in line:
            ok = False
    out["every question is a tree wording"] = ok
    return out


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--runs", type=int, default=140)
    ap.add_argument("--show", type=int, default=0, help="print this many failing transcripts")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", default="")
    ap.add_argument("--kinds", default="", help="comma-separated: only these deviation kinds")
    ap.add_argument("--bank", default="dev", choices=["dev", "sealed"], help="sealed = generated apart, report only, never tune on it")
    args = ap.parse_args()

    from callbot.config import Settings
    from callbot.llm.factory import build_llm_from_settings
    st = Settings()
    tree, inv = DebriefTree.load(), Inventory.load()
    llm, speaker = build_llm_from_settings(st, "classifier"), build_llm_from_settings(st, "small")
    bank = build_bank(build_llm_from_settings(st, "large"), which=args.bank)
    corpus = [s for s in load_corpus() if s.split == "heldout" and len(s.turns) > 8]
    labels, _ = label(inv, corpus)
    scripts = {s.id: s for s in corpus}

    rng = random.Random(args.seed)
    kinds = [k for k in TYPES if not args.kinds or k in args.kinds.split(",")]
    jobs = [(k, kinds[k % len(kinds)], None, None) for k in range(args.runs)]
    jobs = [(k, kind, rng.choice(bank[kind]), rng.choice(corpus).id, bank["resume"]) for k, kind, _l, _s in jobs]
    with ThreadPoolExecutor(8) as ex:
        runs = list(ex.map(lambda j: one_run(j, tree, inv, llm, speaker, scripts, labels), jobs))

    by_kind = collections.defaultdict(lambda: [0, 0])
    by_check = collections.defaultdict(lambda: [0, 0])
    failures = []
    for run in runs:
        res = score(run, tree, inv)
        clean = all(res.values())
        by_kind[run["kind"]][0] += clean
        by_kind[run["kind"]][1] += 1
        for name, ok in res.items():
            by_check[(run["kind"], name)][0] += ok
            by_check[(run["kind"], name)][1] += 1
        if not clean:
            failures.append((run, res))
    total = sum(v[1] for v in by_kind.values())
    good = sum(v[0] for v in by_kind.values())
    from callbot.core.comprehend import failure_report
    print(failure_report(), end="")
    print(f"random off-script runs: {good}/{total} fully clean = {100.0 * good / max(1, total):.1f}%   "
          f"(bank '{args.bank}': deviation lines by the LARGE model, random question, held-out domain scripts, fresh readings)\n")
    for kind in kinds:
        c, n = by_kind[kind]
        print(f"  {c:3d}/{n:<3d} {kind}")
        for (kd, name), (ok, m) in by_check.items():
            if kd == kind and ok < m:
                print(f"           {ok:3d}/{m:<3d} {name}")
    for run, res in failures[:args.show]:
        print(f"\n--- FAIL [{run['kind']}] script #{run['sid']}: {[n for n, ok in res.items() if not ok]}")
        lo = max(0, (run["injected_at"] or 0) - 1)
        for node, bot, rep in run["turns"][lo:lo + 5]:
            print(f"   AI  [{node}] {bot[:230]}\n   REP {rep[:230]}")
    if args.out:
        Path(args.out).write_text(json.dumps([{**r, "checks": score(r, tree, inv)} for r in runs], ensure_ascii=False, indent=1),
                                  encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
