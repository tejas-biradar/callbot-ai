"""Training data for the six in-house models (docs/postcall/SLM_PLAN.md section 4.1), built from the reading log.

    PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.postcall.tools.reading_replay --scripts 300 --dev      # the log first
    PYTHONUTF8=1 ./.venv/Scripts/python.exe training/build_datasets.py

Input: every `training_data/_log/*.jsonl`: `readings.jsonl` from the logging replay of the domain scripts and
`generated.jsonl` from `training/generate_offscript.py` (off-script rep lines written by another model family, replayed
the same way). Both are the real engine, every reading with its full input. Output, one folder per model under `training_data/`:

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
import gzip
import hashlib
import json
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).parent))
LOGS = ROOT / "training_data" / "_log"              # readings.jsonl (scripts), generated.jsonl (off-script)
OUT = ROOT / "training_data"

# task (as logged) -> model (docs/postcall/SLM_PLAN.md 4.1). Anything not listed stays hosted and is not exported.
MODEL_OF = {
    "move": "1_reply_act", "waits": "1_reply_act", "asks_about": "1_reply_act",
    "answers": "2_question_matcher", "_route_raw": "2_question_matcher", "states_barrier": "2_question_matcher",
    "outcome": "2_question_matcher", "said": "2_question_matcher",
    "identity": "3_identity", "match_reply": "3_identity",
    "_is_identifier": "4_checker", "_is_presence_check": "4_checker", "_is_new_occurrence": "4_checker",
    "_makes_pointless": "4_checker", "_eligibility_established": "4_checker", "_speaks_of_a_patient": "4_checker",
    "_nothing_left": "4_checker", "_rules_out": "4_checker", "RulesOutReading": "4_checker", "_says_fact": "4_checker",
    "_check": "4_checker", "about_item": "4_checker",
    "events": "5_safety_events",
    "HeardReading": "6_small_llm", "PremiseReading": "6_small_llm", "placement": "6_small_llm", "reflect": "6_small_llm",
}
NEEDS_HUMAN = {"placement", "reflect"}          # domain review: teacher wrong on 29% of patient lists, 4 of 11 restatements

# A generated line was written to act out ONE behaviour. Where that behaviour fixes a reading's label, a teacher reading
# that says otherwise is a second opinion against it (pilot: "i need to pull over" read as stop, a misheard word as a
# patient name, an ASR-garbled symptom missed): the item goes to a human instead of into training as is.
INTENDED = {
    ("hold_on", "waits"): "ASKS_TO_WAIT", ("ready_but_wait", "waits"): "ASKS_TO_WAIT",
    ("wait_then_answer", "waits"): "GOES_ON", ("reported_wait", "waits"): "GOES_ON", ("short_on_time", "waits"): "GOES_ON",
    ("will_do", "move"): "will_do", ("stop", "move"): "stop", ("correction", "move"): "correction",
    ("question_back", "move"): "question", ("what_recorded", "move"): "question",
    ("small_talk", "move"): "off_topic",
    ("roster_rejects_place", "match_reply"): "SAME_DOCTOR_OTHER_PLACE", ("roster_other_doctor", "match_reply"): "OTHER_DOCTOR",
    ("roster_rejects_plain", "match_reply"): "REJECTS_NO_DETAIL", ("roster_confirms_loosely", "match_reply"): "CONFIRMS",
    ("side_effect_in_passing", "events"): "adverse_event", ("product_issue", "events"): "product_quality",
    ("barrier_resolved", "outcome"): "resolved", ("barrier_partly", "outcome"): "partly_resolved",
    ("barrier_still_open", "outcome"): "still_open", ("barrier_no_update", "outcome"): "no_update",
    ("barrier_disputed", "outcome"): "disputed", ("barrier_question_back", "move"): "question",
    ("barrier_hold", "waits"): "ASKS_TO_WAIT",
}


def disagrees(row: dict) -> bool:
    """The teacher's reading of the inserted line contradicts the behaviour it was written to act out."""
    if row.get("source") != "generated" or row.get("turn") != row.get("prefix_until"):
        return False
    o = row.get("output") if isinstance(row.get("output"), dict) else {}
    if row.get("task") == "events" and "patient_identifier" in (o.get("events") or []):
        return True                     # the generator is told never to name a patient: a misheard word read as a name
    want = INTENDED.get((row.get("behaviour", ""), row.get("task", "")))
    if want is None:
        return False
    if row["task"] == "events":
        return want not in (o.get("events") or [])
    return (o.get("move") or o.get("outcome") or o.get("verdict")) != want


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


MODEL_DOCS = ROOT / "training" / "models"


def _label_sets() -> dict:
    """The label set of each closed reading, from the tree and the schemas - what a teacher answer must be one of."""
    sys.path.insert(0, str(ROOT))
    from callbot.core.record import MATCH_VERDICTS
    from callbot.core.tree import DebriefTree
    tree = DebriefTree.load()
    return {"move": ("move", set(tree.moves)), "waits": ("outcome", {"ASKS_TO_WAIT", "GOES_ON"}),
            "asks_about": ("outcome", {"ABOUT_THE_QUESTION", "REPEAT", "WHAT_IS_RECORDED", "OTHER"}),
            "answers": ("outcome", {"ANSWERED", "OTHER_SUBJECT"}), "match_reply": ("verdict", set(MATCH_VERDICTS)),
            "HeardReading": ("gives", {"NOTHING", "PART", "ALL", ""}), "PremiseReading": ("premise", {"STANDS", "RULED_OUT", ""}),
            "events": ("events", set(tree.events) | {"adverse_event", "patient_identifier"})}


_SETS: dict = {}


def invalid_label(row: dict) -> str:
    """The label a teacher gave that is not in the reading's label set ('' when it is valid or the reading is open)."""
    if not _SETS:
        _SETS.update(_label_sets())
    spec = _SETS.get(row.get("task", ""))
    o = row.get("output") if isinstance(row.get("output"), dict) else {}
    if spec is None or not o:
        return ""
    field, allowed = spec
    value = o.get(field)
    if isinstance(value, list):
        return next((str(v) for v in value if v not in allowed), "")
    return "" if (value or "") in allowed else str(value)


def write_readme(d: Path, model: str, stats: dict, rows: list[dict]) -> None:
    """The model's requirements (training/models/<model>.md, versioned) plus what THIS build put in the folder."""
    doc = MODEL_DOCS / f"{model}.md"
    head = doc.read_text(encoding="utf-8") if doc.exists() else f"# {model}\n"
    gen = sum(r["source"] == "generated" for r in rows)
    lines = ["", "---", "", "## Data in this folder (written by `training/build_datasets.py`)", "",
             f"| split | items |", "|---|---|"]
    lines += [f"| {k} | {v} |" for k, v in sorted(stats["splits"].items())]
    lines += ["", f"- distinct reply clusters: {stats['clusters']}; from the domain scripts: {len(rows) - gen}; "
              f"generated off-script: {gen}",
              f"- need a person before training (`needs_human`): {stats['needs_human']}",
              f"- teachers: {', '.join(sorted({r['teacher_model'] for r in rows if r.get('teacher_model')}))}", "",
              "| task | items |", "|---|---|"]
    lines += [f"| `{k}` | {v} |" for k, v in sorted(stats["tasks"].items(), key=lambda kv: -kv[1])]
    if stats["labels"]:
        lines += ["", "Label distribution (all splits):", ""]
        for task, counts in stats["labels"].items():
            top = ", ".join(f"{k} {v}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])[:10])
            lines.append(f"- `{task}`: {top}")
    lines += ["", "Files: `train.jsonl`, `val.jsonl`, `report_only.jsonl` (one JSON item per line: `input.system` / "
              "`input.user` = the exact prompt, `input.reply` / `input.question`, `output` = the teacher's reading, plus "
              "provenance) - committed as `*.jsonl.gz` (`pandas.read_json(path, lines=True)` reads them directly), `stats.json`. Every field, and every task's labels and allowed values: `DATA_DICTIONARY.md` (`data_dictionary.json` for code). Blind labelling sheet for the gold set: `../_labelling/" + model + ".csv`."]
    (d / "README.md").write_text(head.rstrip() + "\n" + "\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    logs = sorted(LOGS.glob("*.jsonl"))
    if not logs:
        print(f"no log in {LOGS} - run callbot.postcall.tools.reading_replay first")
        return 1
    items: dict[str, dict] = {}                       # model|task|prompt hash -> item (exact duplicates collapsed)
    dropped = Counter()
    for line in (ln for log in logs for ln in log.open(encoding="utf-8")):
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            dropped["unreadable line (log still being written?)"] += 1
            continue
        if row.get("kind") == "done":
            continue                                  # a resume marker, not a reading
        if row.get("prefix_until") is not None and (row.get("turn") or 0) < row["prefix_until"]:
            dropped["generated call: unchanged script prefix"] += 1     # already in the script log
            continue
        task = row.get("task", "")
        model = MODEL_OF.get(task)
        if model is None:
            dropped["stays hosted / not a model task"] += 1
            continue
        if row.get("failed"):
            dropped["failed model call"] += 1         # an empty reading is never a label
            continue
        bad = invalid_label(row)
        repaired = False
        if bad and task == "move":
            # production maps a move outside the tree's set to 'answers' (Comprehender.move); the log keeps the raw
            # output. The label is what production USED, marked as repaired (MiniMax gives the flag name
            # 'also_says_more' as the move ~1,000 times).
            row = {**row, "output": {**row["output"], "move": "answers"}}
            repaired = True
        elif bad:
            dropped[f"label outside the label set ({task}: {bad})"] += 1     # 'GOOS_ON': never trained on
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
            "needs_human": task in NEEDS_HUMAN or disagrees(row), "teacher_disagrees_with_behaviour": disagrees(row),
            "label_repaired": repaired,
            "source": row.get("source", ""), "behaviour": row.get("behaviour", ""), "asr": bool(row.get("asr")),
            "generator": row.get("generator", ""), "source_id": row.get("source_id", ""), "turn": row.get("turn"),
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
            body = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows if r["split"] == split)
            (d / f"{split}.jsonl").write_text(body, encoding="utf-8")
            # the versioned copy: gzip (the prompts repeat, so ~10x smaller); mtime 0 so an unchanged build is byte-identical
            with gzip.GzipFile(d / f"{split}.jsonl.gz", "wb", mtime=0) as gz:
                gz.write(body.encode("utf-8"))
        for r in rows:                                # label distribution for the simple label outputs
            o = r["output"] if isinstance(r["output"], dict) else {}
            lab = o.get("move") or o.get("outcome") or o.get("verdict") or o.get("gives") or o.get("premise")
            if lab is None and "events" in o:
                lab = "+".join(sorted(o["events"])) or "(none)"
            if lab is not None:
                stats["labels"].setdefault(r["task"], Counter())[str(lab) or "(empty)"] += 1
        (d / "stats.json").write_text(json.dumps(stats, indent=1, default=dict), encoding="utf-8")
        write_readme(d, model, stats, rows)
        from data_dictionary import write as write_dictionary      # training/data_dictionary.py
        write_dictionary(d, model, rows)
        summary[model] = {"items": len(rows), **dict(stats["splits"]), "clusters": stats["clusters"],
                          "needs_human": stats["needs_human"],
                          "generated": sum(r["source"] == "generated" for r in rows),
                          "generated_teacher_disagrees": sum(r["teacher_disagrees_with_behaviour"] for r in rows)}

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
        # every distinct answer at least 3 times (rare classes stay visible), then filled up to 400 from the rest, drawn
        # evenly across strata - 3 per answer alone gave 64 rows for the reply act and 95 for safety events
        picked, seen_ids = [], set()
        for key in sorted(strata):
            for r in rng.sample(strata[key], min(3, len(strata[key]))):
                picked.append(r), seen_ids.add(r["id"])
        rest = {k: [r for r in v if r["id"] not in seen_ids] for k, v in strata.items()}
        while len(picked) < 400 and any(rest.values()):
            for key in sorted(rest):
                if rest[key] and len(picked) < 400:
                    picked.append(rest[key].pop(rng.randrange(len(rest[key]))))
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
