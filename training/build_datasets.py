"""Training data for the six in-house models (docs/SLM_PLAN.md section 4.1), built from the reading log.

    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.apps.reading_replay --scripts 300 --dev      # the log first
    PYTHONUTF8=1 ./.venv/Scripts/python.exe training/build_datasets.py

Input: `training_data/_log/readings.jsonl`, written by the logging replay (the real engine, every reading with its full
input). Output, one folder per model under `training_data/`:

    train.jsonl, val.jsonl       teacher-labelled items, split by CLUSTER (the normalised rep reply), so one reply never
                                 sits on both sides; exact duplicates are collapsed with a count
    report_only.jsonl            items from the corpus dev split - the prompts were tuned on it: reported, never trained
    stats.json                   counts per split, task and label
and blind labelling sheets for the domain team, `training_data/_labelling/<model>.csv` (the teacher's answer hidden):
the gold set (SLM_PLAN 7.1) is made from those, never from teacher labels.

Every label here is `label_source: "teacher"` (gpt-5.4-mini via the production prompts). Teacher labels are training
material only; they cannot show a model beating the teacher. Tasks where the domain review found the teacher weak
(placement, restatement) are marked `needs_human: true`.
"""

from __future__ import annotations

import csv
import hashlib
import json
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOG = ROOT / "training_data" / "_log" / "readings.jsonl"
OUT = ROOT / "training_data"

# task (as logged) -> model (docs/SLM_PLAN.md 4.1). Anything not listed stays hosted and is not exported.
MODEL_OF = {
    "move": "1_reply_act", "waits": "1_reply_act", "asks_about": "1_reply_act",
    "answers": "2_question_matcher", "_route_raw": "2_question_matcher", "states_barrier": "2_question_matcher",
    "outcome": "2_question_matcher", "said": "2_question_matcher",
    "identity": "3_identity", "match_reply": "3_identity",
    "_is_identifier": "4_checker", "_is_presence_check": "4_checker", "_is_new_occurrence": "4_checker",
    "_makes_pointless": "4_checker", "_eligibility_established": "4_checker", "_speaks_of_a_patient": "4_checker",
    "_nothing_left": "4_checker", "_rules_out": "4_checker", "RulesOutReading": "4_checker", "_says_fact": "4_checker",
    "_check": "4_checker",
    "events": "5_safety_events",
    "HeardReading": "6_small_llm", "PremiseReading": "6_small_llm", "placement": "6_small_llm", "reflect": "6_small_llm",
}
NEEDS_HUMAN = {"placement", "reflect"}          # domain review: teacher wrong on 29% of patient lists, 4 of 11 restatements

_QUOTED = [re.compile(r'Rep replied: "(.*)"', re.S), re.compile(r'\nReply: "(.*)"', re.S), re.compile(r'^Reply: "(.*)"', re.S),
           re.compile(r'The rep already said: "(.*)"', re.S), re.compile(r'The rep said: "(.*?)"(?:\n|$)', re.S),
           re.compile(r'Rep said: "(.*?)"', re.S), re.compile(r'Quoted words: "(.*?)"', re.S),
           re.compile(r'Words: "(.*?)"', re.S), re.compile(r'The rep replied: "(.*?)"', re.S)]
_ASKED = re.compile(r'(?:Assistant asked: (.*?)\n|Question: "(.*?)"\n|The question: "(.*?)"\n)', re.S)


def _norm(text: str) -> str:
    return " ".join(re.sub(r"\d+", "#", re.sub(r"[^\w\s]", "", (text or "").lower())).split())


def fields(row: dict) -> dict:
    """The parts a classifier reads, pulled from the logged prompt: the rep's words and the question, where present.
    The full prompt is kept too - it is the exact input a fine-tuned small LLM gets."""
    user = row.get("user", "")
    reply = next((m.group(1).strip() for p in _QUOTED if (m := p.search(user))), "")
    asked = _ASKED.search(user)
    question = next((g for g in asked.groups() if g), "") if asked else ""
    return {"reply": reply, "question": question.strip()}


def cluster_of(row: dict, f: dict) -> str:
    """What must not be split across train and val: the rep's words (normalised). Memory readings are keyed by the
    conversation's last rep line and the question id, so one conversation position stays on one side."""
    if row["task"] in ("HeardReading", "PremiseReading"):
        reps = re.findall(r"REP: (.*)", row.get("user", ""))
        key = f"{_norm(reps[-1]) if reps else ''}|{row.get('asked', '')}"
    else:
        key = _norm(f["reply"]) or _norm(row.get("user", ""))[:400]
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


def main() -> int:
    if not LOG.exists():
        print(f"no log at {LOG} - run callbot.apps.reading_replay first")
        return 1
    items: dict[str, dict] = {}                       # model|task|prompt hash -> item (exact duplicates collapsed)
    dropped = Counter()
    for line in LOG.open(encoding="utf-8"):
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            dropped["unreadable line (log still being written?)"] += 1
            continue
        task = row.get("task", "")
        model = MODEL_OF.get(task)
        if model is None:
            dropped["stays hosted / not a model task"] += 1
            continue
        if row.get("failed"):
            dropped["failed model call"] += 1         # an empty reading is never a label
            continue
        key = hashlib.sha1(f"{model}|{task}|{row.get('system', '')}|{row.get('user', '')}".encode("utf-8")).hexdigest()
        if key in items:
            items[key]["count"] += 1
            continue
        f = fields(row)
        report_only = row.get("corpus_split") == "report_only"
        cl = cluster_of(row, f)
        items[key] = {
            "id": key[:16], "model": model, "task": task, "schema": row.get("schema", ""),
            "input": {"system": row.get("system", ""), "user": row.get("user", ""), **f},
            "output": row.get("output"), "label_source": "teacher", "teacher_model": row.get("model", ""),
            "needs_human": task in NEEDS_HUMAN,
            "source": row.get("source", ""), "source_id": row.get("source_id", ""), "turn": row.get("turn"),
            "asked": row.get("asked", ""), "tree_version": row.get("tree_version", ""), "cluster": cl,
            "split": "report_only" if report_only else ("val" if int(cl, 16) % 10 == 0 else "train"), "count": 1,
        }

    # No reply may sit in both training and a report set. The corpus dev split shares ~93% of its replies with the
    # held-out scripts, so a dev item whose cluster is already in training is DROPPED (moving the training side instead
    # emptied it); report_only keeps only dev replies never seen in training. Held-out scripts are the training source.
    train_clusters = {it["cluster"] for it in items.values() if it["split"] != "report_only"}
    moved = 0
    for key in [k for k, it in items.items() if it["split"] == "report_only" and it["cluster"] in train_clusters]:
        del items[key]
        moved += 1
    dropped["dev item whose reply is already in training"] = moved

    by_model: dict[str, list[dict]] = defaultdict(list)
    for it in items.values():
        by_model[it["model"]].append(it)
    summary = {}
    for model, rows in sorted(by_model.items()):
        d = OUT / model
        d.mkdir(parents=True, exist_ok=True)
        stats = {"items": len(rows), "splits": Counter(r["split"] for r in rows), "tasks": Counter(r["task"] for r in rows),
                 "needs_human": sum(r["needs_human"] for r in rows), "clusters": len({r["cluster"] for r in rows}),
                 "labels": {}}
        for split in ("train", "val", "report_only"):
            with (d / f"{split}.jsonl").open("w", encoding="utf-8") as fh:
                for r in rows:
                    if r["split"] == split:
                        fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        for r in rows:                                # label distribution for the simple label outputs
            o = r["output"] if isinstance(r["output"], dict) else {}
            lab = o.get("move") or o.get("outcome") or o.get("verdict") or o.get("gives") or o.get("premise")
            if lab is None and "events" in o:
                lab = "+".join(sorted(o["events"])) or "(none)"
            if lab is not None:
                stats["labels"].setdefault(r["task"], Counter())[str(lab) or "(empty)"] += 1
        (d / "stats.json").write_text(json.dumps(stats, indent=1, default=dict), encoding="utf-8")
        summary[model] = {"items": len(rows), **dict(stats["splits"]), "clusters": stats["clusters"],
                          "needs_human": stats["needs_human"]}

    # blind labelling sheets for the gold set: sampled across tasks and teacher labels, teacher answer NOT shown
    lab_dir = OUT / "_labelling"
    lab_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(7)
    for model, rows in sorted(by_model.items()):
        pool = [r for r in rows if r["split"] != "report_only"]
        strata: dict[tuple, list] = defaultdict(list)
        for r in pool:
            o = r["output"] if isinstance(r["output"], dict) else {}
            strata[(r["task"], json.dumps(o, sort_keys=True)[:60])].append(r)
        picked, per = [], 3
        for key in sorted(strata):
            picked += rng.sample(strata[key], min(per, len(strata[key])))
        rng.shuffle(picked)
        with (lab_dir / f"{model}.csv").open("w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["id", "task", "question", "rep_reply", "full_prompt", "your_label", "notes"])
            for r in picked[:400]:
                w.writerow([r["id"], r["task"], r["input"]["question"], r["input"]["reply"], r["input"]["user"], "", ""])

    print(json.dumps({"dropped": dropped, "dev_items_dropped_as_seen_in_training": moved, "models": summary}, indent=1,
                     default=dict))
    return 0


if __name__ == "__main__":
    sys.exit(main())
