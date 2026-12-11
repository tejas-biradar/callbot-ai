"""LIVE calls nobody on the engineering side wrote, with EVERY bot line judged.

Why: the other gates replay the domain scripts (teacher-forced) or drop one deviation into them. An independent review
ran ten live calls of its own and found the same class of false claim in three that those gates never visit ("Where
will that take place?" after a cancellation; "those other two physicians" for one; scheduling questions to a doctor who
had decided against). So here:

  - the SCENARIOS are written by the LARGE model (what happened in the visit + how this rep talks), asked for unusual
    situations - a doctor who decided against, a cancelled procedure, one other physician, no counts, another site;
  - the REP is played by the large model from that scenario: it answers the question actually asked, with the
    scenario's facts only, in that rep's style;
  - the bot is the real engine with fresh readings;
  - the large model JUDGES every bot line (the calibrated judge of `grounding_eval`): does it state or presume
    something the rep never said? does it ask for something the rep already gave?

Two scenario sets, generated apart: `--set dev` to work on, `--set sealed` to REPORT only.

    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.postcall.tools.live_judge_eval --set dev --show 12
"""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pydantic import BaseModel, Field

_BANK = Path(".debrief_cache/live_scenarios.json")
FLAVOUR = {"dev": "Reps in this batch are mostly brisk and to the point.",
           "sealed": "Reps in this batch ramble, hedge, correct themselves and volunteer things before being asked."}


class Scenario(BaseModel):
    doctor: str = ""
    account: str = ""
    city_state: str = ""
    facts: list[str] = Field(default_factory=list)
    style: str = ""


class Scenarios(BaseModel):
    scenarios: list[Scenario] = Field(default_factory=list)


def scenarios(which: str, n: int, large) -> list[dict]:
    store = json.loads(_BANK.read_text(encoding="utf-8")) if _BANK.exists() else {}
    key = f"{which}/{n}"
    if key not in store:
        system = ("You design test scenarios for a voice assistant that debriefs a pharmaceutical sales rep after a visit to a "
                  "urologist (product: INLEXZO, for BCG-unresponsive bladder cancer, given by an insertion procedure). Return JSON "
                  "{\"scenarios\": [...]}, each with: doctor (full name), account, city_state, facts (5-8 short facts about what "
                  "happened: how many patients and where each stands, any decision the doctor made, barriers, scheduling - "
                  "including things that were cancelled or changed, support or training asked for or explicitly not needed, other "
                  "physicians mentioned (none, one or two), an adverse event or none, anything unusual), style (how this rep "
                  "talks).")
        user = (f"Write {n} scenarios that are DIFFERENT from each other. Include unusual situations: a doctor who decided against "
                "the product, a procedure that was booked and then cancelled, exactly one other physician mentioned, a rep who "
                "gives no patient counts, a doctor met at a different site than usual, no patients at all, several patients on "
                "treatment, a rep who needs a moment, a rep who asks the assistant questions. " + FLAVOUR[which])
        got = large.complete(system=system, response_model=Scenarios, messages=[{"role": "user", "content": user}])
        store[key] = [s.model_dump() for s in got.scenarios][:n]
        _BANK.parent.mkdir(exist_ok=True)
        _BANK.write_text(json.dumps(store, ensure_ascii=False, indent=1), encoding="utf-8")
    return store[key]


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--set", default="dev", choices=["dev", "sealed"])
    ap.add_argument("--n", type=int, default=12)
    ap.add_argument("--show", type=int, default=10)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    from callbot.postcall.tools.grounding_eval import JUDGE, Verdict
    from callbot.config import Settings
    from callbot.core.comprehend import Comprehender, failure_report
    from callbot.postcall.engine import DebriefEngine
    from callbot.postcall.inventory import Inventory
    from callbot.postcall.policy import Env
    from callbot.core.tree import DebriefTree
    from callbot.llm.factory import build_llm_from_settings

    st = Settings()
    tree, inv = DebriefTree.load(), Inventory.load()
    large = build_llm_from_settings(st, "large")
    cards = scenarios(args.set, args.n, large)

    def play(job):
        k, card = job
        comp = Comprehender(build_llm_from_settings(st, "classifier"), tree, cache_path=None, speaker=build_llm_from_settings(st, "small"),
                            memory=build_llm_from_settings(st, "memory"))
        eng = DebriefEngine(tree, inv, comp, rep_name="Carlos Diaz", env=Env(roster_match=True), seed=100 + k)
        system = ("You ARE a pharmaceutical sales rep dictating notes about a visit to a voice assistant. Reply as you would SAY it "
                  "(spoken, one to three sentences). Answer what the assistant actually asked, using ONLY the facts of your "
                  "scenario; if your scenario has nothing on it, say it did not come up or that you do not know. Never name a "
                  "patient. When the assistant reads the note back and asks to close, agree - unless its recap is wrong, then "
                  "correct it. When asked whether you are ready, you are.\n"
                  f"Your scenario: you visited {card['doctor']} at {card['account']} in {card['city_state']}. Facts:\n- "
                  + "\n- ".join(card["facts"]) + f"\nHow you talk: {card['style']}")
        convo, lines = [], []
        bot = eng.open()
        while bot is not None and len(lines) < 32:
            lines.append({"node": eng._last[0], "bot": bot, "before": "\n".join(convo)})
            try:
                rep = (large.complete(system=system, messages=[{"role": "user", "content":
                       ("Conversation so far:\n" + "\n".join(convo) + "\n\n" if convo else "") + f"The assistant says: \"{bot}\"\nYour reply:"}]) or "").strip().strip('"')
            except Exception:
                rep = "Nothing more on that."
            convo += [f"AI : {bot}", f"REP: {rep}"]
            lines[-1]["rep"] = rep
            bot = eng.turn(rep)
        rec = eng.record
        return {"k": k, "card": card, "lines": lines, "closed": bot is None, "not_asked": rec.not_asked, "unanswered": rec.unanswered,
                "recap": rec.recap(tree.recap, eng.summaries())}

    with ThreadPoolExecutor(6) as pool:
        calls = list(pool.map(play, enumerate(cards)))

    def judge(item):
        call, i = item
        ln = call["lines"][i]
        if i == 0:
            return None                                   # the greeting
        user = f"Conversation so far:\n{ln['before']}\n\nThe assistant's next line: \"{ln['bot']}\""
        try:
            return large.complete(system=JUDGE, response_model=Verdict, messages=[{"role": "user", "content": user}]).model_dump()
        except Exception:
            return None

    items = [(c, i) for c in calls for i in range(len(c["lines"]))]
    with ThreadPoolExecutor(12) as pool:
        verdicts = list(pool.map(judge, items))
    judged = [(c, i, v) for (c, i), v in zip(items, verdicts) if v is not None]
    false_claims = [(c, i, v) for c, i, v in judged if v["false_attribution"]]
    # confirming who was visited and reading the note back ARE the domain's design, not a re-ask; the compliance
    # follow-up to an adverse event is asked even when the rep described the event
    by_design = ("id_confirm_match", "id_confirm_as_provided", "close", "id_lookup")
    re_asks = [(c, i, v) for c, i, v in judged if v["asks_already_given"] and c["lines"][i]["node"] not in by_design]
    hit = {c["k"] for c, _i, _v in false_claims}
    if args.out:
        json.dump({"calls": calls, "flags": [[c["k"], i, v] for c, i, v in false_claims + re_asks]}, open(args.out, "w", encoding="utf-8"),
                  indent=1, ensure_ascii=False)
    print(f"scenario set '{args.set}': {len(calls)} live calls ({sum(c['closed'] for c in calls)} reached the end), {len(judged)} bot lines judged")
    print(f"bot lines that state or presume something the rep never said: {len(false_claims)}/{len(judged)} = "
          f"{100 * len(false_claims) / max(1, len(judged)):.1f}%   in {len(hit)} of {len(calls)} calls")
    print(f"bot lines that ask for something the rep already gave:          {len(re_asks)}/{len(judged)} = {100 * len(re_asks) / max(1, len(judged)):.1f}%")
    lost = sum(len(c["not_asked"]) for c in calls)
    print(f"questions that could not be asked (no honest wording): {lost}")
    if args.set == "dev":
        for c, i, v in false_claims[:args.show]:
            ln = c["lines"][i]
            prev = c["lines"][i - 1]["rep"] if i else ""
            print(f"   - call {c['k']} [{ln['node']}] after REP: {prev[:150]}\n        BOT: {ln['bot'][:190]}\n        takes as said: {v['attributed'][:170]}")
    print(failure_report(), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
