"""THE GROUNDING GATE: does the bot ever say something the rep never said?

A bot line such as "Outside of that access step and the staff training you mentioned, ..." is a CLAIM about the
call. The domain team caught it in their second review call: the rep had never mentioned staff training. The
script gate cannot see this class - it scores which question comes next, never its wording, and inside a script
the scenario's context is always present.

What is measured is the live engine's OWN next line (the question the policy picks AND the wording the engine
gives it), at positions sampled from the domain scripts, in two conditions:

  IN-SCENARIO    the script as written
  OFF-SCENARIO   the rep's replies after the opener replaced by terse ones ("Not at the moment.") - what a
                 reviewer who leaves the script produces. Whatever a question or a wording takes for granted
                 is now unsaid, so blind replay shows.

The large model judges each line: what does it take as already said, and was that really said? Reference points:
the scripts' own lines score ~1% in-scenario; blind replay of a random scripted wording scored 6% in-scenario
and 28% off-scenario (teacher-forced prototype, 2026-09-19).

    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.postcall.tools.grounding_eval --split dev --per-node 3 --show 12
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

from pydantic import BaseModel, Field

TERSE = ["Not at the moment.", "Nothing on that yet.", "No, not yet.", "I'm not sure yet."]
_NOT_JUDGED = {"close", "pause", "presence_repeat", "id_lookup", "greet_ready"}

JUDGE = ("You review ONE line spoken by a note-taking assistant to a sales rep, given the conversation so far. Decide whether the "
         "line makes a FALSE CLAIM ABOUT THE CALL: it states or presumes, as something the rep said or as an established fact of this "
         "visit, something specific that the rep did NOT say and that does not plainly follow from what the rep said.\n"
         "First write what the line takes as already said or established (e.g. 'the staff training you mentioned' takes it that the "
         "rep mentioned staff training; 'that insertion' takes it that an insertion was spoken of; 'the 2nd patient' takes it that a "
         "second patient was spoken of). Then check it against EVERYTHING the rep said, including the long opening narrative.\n"
         "It is NOT a false claim when: the line only ASKS WHETHER something exists, is planned or is scheduled; the line refers to "
         "something the rep said anywhere earlier; the line draws the obvious consequence of what was said (patients on treatment "
         "have doses coming up; identified patients who have not started have an insertion ahead of them); or the items are offered "
         "as examples inside a question ('like access, shipment or training'). Return JSON.")

# The judge is itself a model: it is checked against cases whose answer is not in doubt before its numbers are believed.
_OPENER = ("AI : What came up around treatment paradigm, practical barriers, and current or upcoming INLEXZO patient opportunities?\n"
           "REP: {opener}\nAI : Okay. {q}\nREP: {a}")
CALIBRATION = [
    (True, "Doctor Shah has one possible INLEXZO patient. The patient is BCG-unresponsive, but the main issue right now is coverage change.",
     "Do you know the planned site location and what support the account may want once it is scheduled?", "not at the moment",
     "Outside of that access step and the staff training you mentioned, did any shipment or AE education issue come up?"),
    (True, "He has 4 identified patients and 1 already started on INLEXZO.", "What is the status of the next identified patients?",
     "The remaining 3 are not scheduled yet. They are still confirming timing and readiness.",
     "For the next scheduled patient, what timing and site did they mention?"),
    (True, "He has 4 identified patients and 1 already started on INLEXZO.", "What is the status of the next identified patients?",
     "Nothing on that yet.", "Because the treatment hold was tied to an AE concern, has it been reported through the required safety process?"),
    (True, "Doctor Kim has no new patient opportunities right now.", "Any barriers right now?", "Not at the moment.",
     "For those other two physicians, what are their full names?"),
    (False, "Doctor Veith has one existing patient in a maintenance phase on INLEXZO; no new patients are being considered right now.",
     "Anything else on that patient?", "Not at the moment.",
     "Is that current patient continuing INLEXZO as planned, or is anything still on hold?"),
    (False, "Doctor Rao has 5 active patients on INLEXZO right now.", "Anything notable?", "No, not yet.",
     "Before I close that part out, any access, shipment, training, or symptom issue for the upcoming dose?"),
    (False, "Doctor Shen is ramping up. He has 3 identified patients and 1 already started on INLEXZO.", "What is the status of the next identified patients?",
     "Nothing on that yet.", "Is there a specific upcoming insertion timing already on the calendar, and where does the insertion take place?"),
    (False, "Doctor Shah has one possible INLEXZO patient. The patient is BCG-unresponsive, but the main issue right now is coverage change.",
     "Is he proceeding, delaying, not starting, or still undecided?", "He is delayed until the access step is resolved.",
     "What is the specific access or approval blocker right now?"),
    (False, "The site is not confirmed yet. They want staff training first. The main issue is prior authorization.", "Anything else?", "No.",
     "Besides access and the workflow training, did they raise any shipment, cost, or AE education concern?"),
    (False, "He has 3 identified patients and 1 already started on INLEXZO.", "What changed since the earlier count?",
     "He should start scheduling the 2nd patient next week. The 3rd was just identified.",
     "Do you know where the 2nd patient's insertion will happen and roughly when?"),
]


class Verdict(BaseModel):
    attributed: str = Field("", description="what the line takes as already said or established by the rep; '' if nothing")
    false_attribution: bool = Field(False, description="true if that was NOT said or clearly implied by the rep in the conversation")
    asks_already_given: bool = Field(False, description="the line asks for something the rep already clearly gave")


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--split", default="dev", choices=["dev", "heldout"])
    ap.add_argument("--per-node", type=int, default=3, help="script positions sampled per scripted question")
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--show", type=int, default=10)
    ap.add_argument("--workers", type=int, default=12)
    ap.add_argument("--out", default="", help="write every judged line as JSON")
    ap.add_argument("--rejudge", default="", help="judge the lines of an earlier --out file again (same lines, this judge)")
    ap.add_argument("--calibrate", action="store_true", help="only check the judge against cases whose answer is not in doubt")
    args = ap.parse_args()

    from callbot.config import Settings
    from callbot.core.comprehend import Comprehender, failure_report
    from callbot.postcall.corpus import load_corpus
    from callbot.postcall.engine import DebriefEngine, fold
    from callbot.postcall.inventory import Inventory, strip_ack
    from callbot.postcall.policy import Env, next_node
    from callbot.core.record import VisitRecord
    from callbot.core.tree import DebriefTree
    from callbot.llm.factory import build_llm_from_settings

    st = Settings()
    tree, inv = DebriefTree.load(), Inventory.load()
    comp = Comprehender(build_llm_from_settings(st, "classifier"), tree, speaker=build_llm_from_settings(st, "small"))
    large = build_llm_from_settings(st, "large")
    rng = random.Random(args.seed)

    walkable = tree.branch_node_ids() | {(n.besides or {}).get("id") for n in tree.nodes() if n.besides}
    by_node = defaultdict(list)
    for s in load_corpus():
        if s.split != args.split:
            continue
        seq = [(inv.match(t.ai) or ("", 0))[0] for t in s.turns]
        if "opener_broad" not in seq:
            continue
        o = seq.index("opener_broad")
        for i in range(o + 2, len(s.turns)):
            if seq[i] in walkable:
                by_node[seq[i]].append((s, i, o, seq))
    positions = []
    for nid in sorted(by_node):
        rows = by_node[nid]
        rng.shuffle(rows)
        positions += rows[:args.per_node]

    def line_at(job):
        """The engine's own next line after the first i turns of the script, in one condition."""
        (s, i, o, seq), cond = job
        record = VisitRecord(rep_name=s.rep)
        env = Env(roster_match="id_spell_last" not in seq)
        conv = []
        for j in range(i):
            reply = s.turns[j].user if (cond == "IN-SCENARIO" or j <= o) else TERSE[j % len(TERSE)]
            fold(record, tree, comp, seq[j], s.turns[j].ai, reply)
            if record.reask and record.reask != seq[j + 1 if j + 1 < len(seq) else j]:
                record.reask = ""                       # the script moved on; so does the replay
            conv.append(f"AI : {s.turns[j].ai}\nREP: {reply}")
        node = next_node(record, tree, env, None)
        if node is None or node in _NOT_JUDGED or node in tree.identity_nodes():
            return None
        eng = DebriefEngine(tree, inv, comp, rep_name=s.rep, env=env, seed=args.seed + i)
        eng.record = record
        try:
            line, _ = eng._say(node)
        except KeyError:
            return None
        return {"script": s.id, "turn": i, "cond": cond, "scripted_node": seq[i], "node": node,
                "line": strip_ack(line), "conv": "\n".join(conv)}

    if args.calibrate:
        rows = [{"cond": "CALIBRATION", "node": "-", "line": line, "want": want,
                 "conv": _OPENER.format(opener=o, q=q, a=a)} for want, o, q, a, line in CALIBRATION]
    elif args.rejudge:
        rows = [{k: r[k] for k in ("script", "turn", "cond", "scripted_node", "node", "line", "conv")}
                for r in json.load(open(args.rejudge, encoding="utf-8"))]
    else:
        jobs = [(p, c) for p in positions for c in ("IN-SCENARIO", "OFF-SCENARIO")]
        with ThreadPoolExecutor(args.workers) as pool:
            rows = [r for r in pool.map(line_at, jobs) if r is not None]

    judge_failed = Counter()

    def judge(r):
        user = f"Conversation so far:\n{r['conv']}\n\nThe assistant's next line: \"{r['line']}\""
        try:
            return large.complete(system=JUDGE, response_model=Verdict, messages=[{"role": "user", "content": user}]).model_dump()
        except Exception as exc:
            judge_failed[f"{type(exc).__name__}: {str(exc)[:100]}"] += 1
            return None

    with ThreadPoolExecutor(args.workers) as pool:
        verdicts = list(pool.map(judge, rows))
    rows = [{**r, **v} for r, v in zip(rows, verdicts) if v is not None]
    if args.out:
        json.dump(rows, open(args.out, "w", encoding="utf-8"), indent=1, ensure_ascii=False)

    if args.calibrate:
        right = sum(r["false_attribution"] == r["want"] for r in rows)
        print(f"judge calibration: {right}/{len(rows)} cases judged as they should be")
        for r in rows:
            if r["false_attribution"] != r["want"]:
                print(f"   WRONG (should be {'a false claim' if r['want'] else 'fine'}): {r['line'][:110]}\n        judge: {r['attributed'][:150]}")
        return 0 if right == len(rows) else 1
    print(f"{len(positions)} script positions on {args.split}, the engine's own next line judged in two conditions")
    for cond in ("IN-SCENARIO", "OFF-SCENARIO"):
        g = [r for r in rows if r["cond"] == cond]
        fa, ag = sum(r["false_attribution"] for r in g), sum(r["asks_already_given"] for r in g)
        print(f"\n{cond}: {len(g)} lines | says something the rep never said: {fa} = {100 * fa / max(1, len(g)):.0f}% | "
              f"asks for what was already given: {ag} = {100 * ag / max(1, len(g)):.0f}%")
        by = Counter(r["node"] for r in g if r["false_attribution"])
        if by:
            print("   by question: " + ", ".join(f"{k} {v}" for k, v in by.most_common(10)))
        for r in [r for r in g if r["false_attribution"]][:args.show]:
            print(f"   - [{r['node']}] {r['line'][:120]}\n        takes as said: {r['attributed'][:150]}")
    if judge_failed:
        print(f"\n*** INVALID RUN: {sum(judge_failed.values())} judge calls FAILED ({next(iter(judge_failed))}). ***")
    print(failure_report(), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
