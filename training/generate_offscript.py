"""Off-script training data (docs/postcall/SLM_PLAN.md 6.3): rep lines the domain scripts never contain, labelled by the teacher.

The scripts are on-script by design: 97% of reply acts are 'answers', one rep ever asks to wait, every roster match is
confirmed. This fills those gaps without hand-writing anything:

  1. a model from ANOTHER family (MiniMax, not the OpenAI teacher) writes rep lines IN CONTEXT: it sees the call so
     far, the question just asked and the scripted answer, and one behaviour to act out (hold, question back,
     rejected roster match, correction, side effect in passing, answering ahead, field vocabulary, ...);
  2. the line is put into the held-out script at that point and replayed through the REAL engine with the reading log
     on (`postcall/tools/reading_replay.LoggingReplay`), so every reading gets the exact production input and the teacher's
     reading as its label. The replay stops one turn after the insertion: later turns would no longer fit the script.

    PYTHONUTF8=1 ./.venv/Scripts/python.exe training/generate_offscript.py --per-kind 10          # pilot
    PYTHONUTF8=1 ./.venv/Scripts/python.exe training/generate_offscript.py --per-kind 150
    PYTHONUTF8=1 ./.venv/Scripts/python.exe training/build_datasets.py                          # then rebuild

Lines are cached in training_data/_gen/lines.jsonl (re-runs reuse them); readings go to
training_data/_log/generated.jsonl, tagged source "generated", the behaviour and the generator model. Readings of the
unchanged script prefix are tagged `prefix` and skipped by the builder (they are already in the script log).
Generated items are TRAINING material only: never a test or gold item (SLM_PLAN 6.4). No patient names are asked for.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from callbot.postcall.tools.reading_replay import LoggingReplay, covering_order, finished  # noqa: E402
from callbot.postcall.tools.replay_eval import label  # noqa: E402
from callbot.postcall import comprehend  # noqa: E402
from callbot.core.comprehend import LOG_CONTEXT, Comprehender  # noqa: E402
from callbot.postcall.corpus import Script, Turn, load_corpus  # noqa: E402
from callbot.postcall.inventory import Inventory  # noqa: E402
from callbot.core.tree import DEFAULT_PATH as TREE_PATH  # noqa: E402

GEN_DIR = ROOT / "training_data" / "_gen"
LINES = GEN_DIR / "lines.jsonl"
LOG_OUT = ROOT / "training_data" / "_log" / "generated.jsonl"

PAUSE_LINE = "No problem. Let me know when you are ready to capture the notes."
NOT_BRANCH = {"greet_ready", "close", "pause", "presence_repeat", "id_lookup", "id_who", "id_name", "id_spell_last",
              "id_city_state", "id_confirm_match", "id_confirm_as_provided", "truncated_clarify"}

# kind -> (what the rep does, where it can happen, how it enters the script)
#   insert:        the line is added before the scripted answer, which follows (the question is still open)
#   insert_resume: the line, then the rep saying they are back (after the pause line), then the scripted answer
#   will_do:       the line, then 'Go ahead.', then the scripted answer
#   replace:       the line takes the scripted answer's place; the next scripted turn follows
#   replace_stop:  the line takes the scripted answer's place; the replay stops there
KINDS = {
    "hold_on": ("does NOT answer yet: asks the assistant to wait a moment (checking notes, a call coming in, pulling over, "
                "finding the paper). Does not end the call.", "branch", "insert_resume"),
    "ready_but_wait": ("says they are ready AND in the same breath asks for a brief moment first", ["greet_ready"],
                       "insert_resume"),
    "wait_then_answer": ("first asks for a moment, then in the same breath comes back and gives the real answer - by the "
                         "end of the line they are no longer asking to wait", "branch", "replace"),
    "reported_wait": ("gives the real answer and mentions that SOMEONE ELSE was asked to wait or hold on (the doctor told a "
                      "patient to wait, a nurse asked the rep to hang on) - the rep is not asking the assistant to wait",
                      "branch", "replace"),
    "short_on_time": ("says they only have a couple of minutes and to keep it quick, then gives the real answer briefly - "
                      "no pause, no ending the call", "branch", "replace"),
    "will_do": ("agrees to give what was asked but does not give it yet ('sure', 'yeah, one sec, I'll spell it', 'okay, "
                "go ahead and take it down')", ["id_name", "id_spell_last", "id_city_state"], "will_do"),
    "question_back": ("does not answer: asks the assistant about the question - which patient or visit it means, what a "
                      "word in it means, why it is asking, or to repeat it", "branch", "insert"),
    "what_recorded": ("does not answer: asks the assistant what it has captured so far", "branch", "insert"),
    "tangent": ("says something relevant to the territory (staffing, reimbursement, a competitor, the hospital) that does "
                "NOT answer the question", "branch", "insert"),
    "small_talk": ("says something unrelated to the visit (weather, traffic, lunch, sport)", "branch", "insert"),
    "stop": ("has to end the call now (another meeting, arrived at the next account, driving)", "branch", "replace_stop"),
    "correction": ("corrects a NUMBER of patients or a fact they gave EARLIER in this call (say the old and the new "
                   "value), instead of answering", "after_counts", "insert"),
    "roster_rejects_place": ("says the doctor is right but the account or city is not, and names the right one",
                             ["id_confirm_match"], "replace_stop"),
    "roster_other_doctor": ("says that is not the doctor they saw and names the doctor they did see",
                            ["id_confirm_match"], "replace_stop"),
    "roster_rejects_plain": ("says no, that is not right, without saying who or where", ["id_confirm_match"],
                             "replace_stop"),
    "roster_confirms_loosely": ("confirms the match in their own loose way (not a plain 'yes') and may add a detail",
                                ["id_confirm_match"], "replace_stop"),
    "side_effect_in_passing": ("gives the real answer and mentions in passing that one of the doctor's patients had a "
                               "concrete symptom or side effect on INLEXZO (no name, no date of birth; do not say "
                               "whether it was reported)", "branch", "replace"),
    "product_issue": ("gives the real answer and mentions a problem with the product or device itself (packaging, the "
                      "device, a kit that would not work) - no patient harm stated", "branch", "replace"),
    "answers_ahead": ("gives the real answer AND in the same breath answers the NEXT question too (its scripted answer is "
                      "given below)", "branch_with_next", "replace"),
    "rules_out_next": ("gives an answer that makes the NEXT question pointless (e.g. the patient went to surgery "
                       "instead, the doctor decided against it, there is no one to schedule)", "branch_with_next",
                       "replace"),
    "field_words": ("gives the SAME answer as the scripted one, same facts, in the words a field rep really uses: "
                    "abbreviations (BV, PA, prior auth, buy and bill, J-code, ASC, cysto, TURBT, CIS, BCG-unresponsive, "
                    "TAR-200 for INLEXZO, the navigator, the office manager), half sentences, fillers", "branch",
                    "replace"),
    "partial": ("answers only PART of the question and leaves the rest out, naturally", "branch", "replace"),
    # documented ACCOUNT BARRIERS (docs/ACCOUNT_BARRIERS.md): the assistant asks, right before the close, for an update on
    # an item on the account's file; the rep's reply is generated for each behaviour. The items are the fixture's.
    "barrier_resolved": ("says that item is sorted now, in their own words", "close", "barrier"),
    "barrier_partly": ("says it is sorted only in part (one patient approved, the other not; partly fixed)", "close", "barrier"),
    "barrier_still_open": ("says it is still there, maybe with what changed (resubmitted, waiting, being worked on)",
                           "close", "barrier"),
    "barrier_no_update": ("says there is no update: it did not come up, they forgot or ran out of time, or do not know",
                          "close", "barrier"),
    "barrier_disputed": ("says the item is wrong, or was never an issue at this account", "close", "barrier"),
    "barrier_ambiguous": ("gives a vague, hedged or half answer that does not clearly say where it stands", "close", "barrier"),
    "barrier_question_back": ("does not answer: asks which item, what is meant, or who logged it", "close", "barrier"),
    "barrier_hold": ("does not answer yet: asks the assistant to wait a moment while they check their notes", "close",
                     "barrier"),
    "barrier_staff": ("did not raise it with the doctor but with office staff (billing, office manager, nurse navigator) "
                      "and reports what they said about it", "close", "barrier"),
    "barrier_mentioned_earlier": ("answers this question AND, in passing, says where that item on the account's file stands "
                                  "(the item is given below) - it has not been asked about yet", "sweep", "barrier_earlier"),
}

SWEEPS = ("challenge_sweep", "challenge_sweep_besides", "account_challenges", "closing_insights")


def barrier_items() -> list[dict]:
    """The documented barriers of the synthetic US accounts (fixture), each bindable to a call's slot 1."""
    from callbot.account_barriers import SEED, label_for, spoken_when
    raw = json.loads((ROOT / SEED).read_text(encoding="utf-8"))
    return [{"slot": 1, "id": b["id"], "say": b["say"], "about_doctor": bool(b.get("hcp")), "when": spoken_when(b["as_of"]),
             "label": label_for(b.get("category", ""))} for b in raw.get("barriers") or [] if b.get("say")]


def barrier_question(tree, bind: dict) -> str:
    """The question as the bot says it for this binding (the tree's own wordings, the record's conditions)."""
    from callbot.postcall.engine import question_for
    from callbot.core.record import VisitRecord
    r = VisitRecord()
    r.account_barriers = [bind]
    return question_for(r, tree, "account_barrier_1")

SYSTEM = ("You write what a pharmaceutical sales rep says, out loud, to a voice assistant that is logging the rep's "
          "visit with a urologist. Product: INLEXZO (gemcitabine intravesical system, earlier called TAR-200) for "
          "BCG-unresponsive non-muscle-invasive bladder cancer. The rep speaks naturally: vary length, register and "
          "wording a lot - terse, rambling, restarts, filler words. Never use a real person's name for a patient and "
          "never give a patient's date of birth. Return ONLY a JSON array of strings, one line per item.")


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", "", (text or "").lower()).split())


def positions(kind: str, scripts, labels) -> list[tuple]:
    """(script, index) pairs where this behaviour can happen."""
    where = KINDS[kind][1]
    out = []
    for s in scripts:
        seq = labels[s.id]
        counted = False
        for i, node in enumerate(seq[: len(s.turns)]):
            if node == "profile_criteria":
                counted = True
            if where == "close":
                ok = node == "close" and "close" not in seq[:i]           # the first close: the barrier comes right before it
            elif where == "sweep":
                ok = node in SWEEPS and "close" in seq[i + 1:]
            elif isinstance(where, list):
                ok = node in where
            elif where == "after_counts":
                ok = counted and node not in NOT_BRANCH and node != "profile_criteria"
            else:
                ok = node not in NOT_BRANCH and not node.endswith("_clarify")
                if where == "branch_with_next":
                    ok = ok and i + 1 < len(s.turns) and seq[i + 1] not in NOT_BRANCH
            if ok:
                out.append((s, i))
    return out


def prompt_for(kind: str, script, i: int, n: int, asr: bool, barrier_q: str = "", item: str = "") -> str:
    ctx = script.turns[max(0, i - 4): i]
    lines = [f"ASSISTANT: {t.ai}\nREP: {t.user}" for t in ctx]
    t = script.turns[i]
    if KINDS[kind][2] == "barrier":                # the barrier question replaces the scripted line at this point
        parts = ["The call so far:", *lines, "", f"The assistant now asks: {barrier_q}"]
    else:
        parts = ["The call so far:", *lines, "", f"The assistant now asks: {t.ai}",
                 f"In the script, the rep answered: {t.user}"]
    if item:
        parts.append(f"The item on the account's file: {item}")
    if KINDS[kind][1] == "branch_with_next":
        nxt = script.turns[i + 1]
        parts += [f"The NEXT question would be: {nxt.ai}", f"Its scripted answer: {nxt.user}"]
    parts += ["", f"Write {n} different things the rep could say instead, where the rep {KINDS[kind][0]}."]
    if asr:
        parts.append("Write them as a speech recogniser would transcribe them: lower case, little or no punctuation, "
                     "one or two words misheard as similar-sounding words.")
    return "\n".join(parts)


def generate(llm, kind: str, script, i: int, n: int, asr: bool, barrier_q: str = "", item: str = "") -> list[str]:
    text = llm.complete(system=SYSTEM, messages=[{"role": "user", "content": prompt_for(kind, script, i, n, asr, barrier_q, item)}])
    m = re.search(r"\[.*\]", text or "", re.S)
    try:
        got = [str(x).strip() for x in json.loads(m.group(0))] if m else []
    except json.JSONDecodeError:
        got = []
    return [g for g in got if g and _norm(g) != _norm(script.turns[i].user)][:n]


def scenario(kind: str, script, seq, i: int, line: str, barrier_q: str = ""):
    """The script with the line put in at turn i, cut one turn after it; returns (script, labels, index of the line)."""
    mode = KINDS[kind][2]
    turns, labs = list(script.turns[:i]), list(seq[:i])
    q = script.turns[i]
    turns.append(Turn(ai=q.ai, user=line))
    labs.append(seq[i])
    consumed = i + 1                                  # the first scripted turn not in the scenario
    if mode == "insert":
        turns.append(q), labs.append(seq[i])
    elif mode == "insert_resume":
        turns.append(Turn(ai=PAUSE_LINE, user=random.Random(line).choice(
            ["Okay, I'm back.", "Alright, go ahead.", "Sorry about that, ready now.", "ok im back", "Yep, go."])))
        labs.append("pause")
        turns.append(q), labs.append(seq[i])
    elif mode == "will_do":
        turns.append(Turn(ai="Go ahead.", user=q.user)), labs.append(seq[i])
    elif mode == "replace" and i + 1 < len(script.turns):
        turns.append(script.turns[i + 1]), labs.append(seq[i + 1])
        consumed = i + 2
    elif mode == "barrier":                            # the barrier question is ASKED here, then the scripted close
        turns[-1], labs[-1] = Turn(ai=barrier_q, user=line), "account_barrier_1"
        turns.append(q), labs.append(seq[i])
    elif mode == "barrier_earlier":                    # said in passing: the rest of the call, to the close, is replayed
        end = seq.index("close", i + 1) + 1
        turns += list(script.turns[i + 1:end])
        labs += list(seq[i + 1:end])
        consumed = end
    # the labels of the rest of the script stay: the walk's look-ahead and the roster setting read them
    return Script(id=script.id, brand=script.brand, role=script.role, rep=script.rep, turns=turns), labs + seq[consumed:], i


class GenReplay(LoggingReplay):
    """Readings before the inserted line are tagged `prefix` (the script log already holds them)."""

    def run_from(self, script, seq, start: int, bind=None):
        token = LOG_CONTEXT.set({**LOG_CONTEXT.get(), "prefix_until": start})
        try:
            self._run(script, seq, bind=bind)
        finally:
            LOG_CONTEXT.reset(token)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--per-kind", type=int, default=10, help="generated lines per behaviour")
    ap.add_argument("--kinds", default="all")
    ap.add_argument("--scripts", type=int, default=300, help="the held-out scripts the training log was made from")
    ap.add_argument("--generator", default="MiniMax-M3")
    ap.add_argument("--asr", type=float, default=0.3, help="share of lines written as speech-recogniser output")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--no-replay", action="store_true", help="only write the lines")
    args = ap.parse_args()

    from callbot.config import Settings
    from callbot.llm.factory import build_llm_from_settings
    st = Settings()
    gen_llm = build_llm_from_settings(st.model_copy(update={
        "large_provider": "minimax", "large_model_id": args.generator, "llm_max_retries": 6}), "large")

    inv = Inventory.load()
    corpus = load_corpus()
    labels, _ = label(inv, corpus)
    held = covering_order([s for s in corpus if s.split == "heldout"], inv)[: args.scripts]
    kinds = list(KINDS) if args.kinds == "all" else args.kinds.split(",")

    GEN_DIR.mkdir(parents=True, exist_ok=True)
    have: dict[str, list[dict]] = {}
    if LINES.exists():
        for ln in LINES.open(encoding="utf-8"):
            r = json.loads(ln)
            have.setdefault(r["kind"], []).append(r)
    by_id = {s.id: s for s in held}

    # 1. lines: 3 per generation call, positions drawn at random (seeded) across the held-out scripts
    from callbot.core.tree import DebriefTree
    tree = DebriefTree.load()
    items = barrier_items()
    jobs = []
    for kind in kinds:
        need = args.per_kind - len(have.get(kind, []))
        if need <= 0:
            continue
        pos = positions(kind, held, labels)
        rng = random.Random(f"{kind}-{len(have.get(kind, []))}")
        for j in range((need + 2) // 3):
            s, i = rng.choice(pos)
            bind = None
            if KINDS[kind][2] in ("barrier", "barrier_earlier"):
                # one of the fixture's items; 'you logged' (the rep's own call note) on some, the account's file on the rest
                bind = {**rng.choice(items), "mine": rng.random() < 0.4}
            jobs.append((kind, s, i, rng.random() < args.asr, bind))

    def gen(job):
        kind, s, i, asr, bind = job
        barrier_q = barrier_question(tree, bind) if bind else ""
        try:
            got = generate(gen_llm, kind, s, i, 3, asr, barrier_q, bind["say"] if bind else "")
        except Exception as exc:          # a failed generation is simply not written
            return [], f"{type(exc).__name__}: {exc}"[:200]
        return [{"kind": kind, "script": s.id, "i": i, "asr": asr, "line": g, "generator": args.generator,
                 "bind": bind, "barrier_q": barrier_q,
                 "gid": hashlib.sha1(f"{kind}|{s.id}|{i}|{g}".encode()).hexdigest()[:12]} for g in got], ""

    t0 = time.perf_counter()
    errors = []
    with ThreadPoolExecutor(4) as ex, LINES.open("a", encoding="utf-8") as fh:
        for rows, err in ex.map(gen, jobs):
            if err:
                errors.append(err)
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
                have.setdefault(r["kind"], []).append(r)
    print(f"generation: {len(jobs)} calls, {len(errors)} failed, {time.perf_counter() - t0:.0f} s")
    if errors:
        print("  first failure:", errors[0])
    if args.no_replay:
        return 0

    # 2. replay each line through the real engine with the reading log on (lines already replayed are skipped)
    done = finished(LOG_OUT, "gid", args.workers)
    todo = [r for k in kinds for r in have.get(k, [])[: args.per_kind] if r["gid"] not in done and r["script"] in by_id]
    tree_version = hashlib.sha1(Path(TREE_PATH).read_bytes()).hexdigest()[:12]
    LOG_OUT.parent.mkdir(parents=True, exist_ok=True)
    Comprehender.log_path = str(LOG_OUT)
    system = GenReplay(inv, workers=args.workers, memory=True)
    comp = system.comprehender

    def one(r):
        s = by_id[r["script"]]
        sc, seq, at = scenario(r["kind"], s, labels[s.id], r["i"], r["line"], r.get("barrier_q", ""))
        token = LOG_CONTEXT.set({"source": "generated", "source_id": f"{s.id}:{r['i']}:{r['kind']}", "gid": r["gid"],
                                 "behaviour": r["kind"], "asr": r["asr"], "generator": r["generator"],
                                 "corpus_split": "heldout", "tree_version": tree_version})
        try:
            system.run_from(sc, seq, at, bind=r.get("bind"))
            comp._log({"kind": "done", "task": "_done"})      # the resume point: only a finished line is skipped
        except Exception as exc:                              # one bad line never stops the run; it is retried next time
            print(f"  line {r['gid']} failed: {type(exc).__name__}: {exc}"[:200], flush=True)
        finally:
            LOG_CONTEXT.reset(token)

    t0 = time.perf_counter()
    with ThreadPoolExecutor(args.workers) as ex:
        for n, _ in enumerate(ex.map(one, todo), 1):
            if n % 50 == 0:
                print(f"  {n}/{len(todo)} | model calls {comp.calls} | cache hits {comp.hits} | "
                      f"{time.perf_counter() - t0:.0f} s", flush=True)
    print(f"replayed {len(todo)} generated lines | model calls {comp.calls} | cache hits {comp.hits} | "
          f"{time.perf_counter() - t0:.0f} s -> {LOG_OUT}")
    report = comprehend.failure_report()
    if report:
        print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
