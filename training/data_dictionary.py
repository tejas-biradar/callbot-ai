"""The data dictionary of each training dataset (training_data/<model>/DATA_DICTIONARY.md and data_dictionary.json),
written by build_datasets.py next to the data so it always matches it: item fields are fixed here, output fields come
from the reading schemas (callbot/debrief/record.py), allowed values from the tree and the reading code."""

from __future__ import annotations

import json
from pathlib import Path

# ---- every item, whatever the model ----
ITEM_FIELDS = [
    ("id", "string", "Stable id of the item (a hash of model, task and the exact prompt)."),
    ("model", "string", "Which of the six models the item is for (the folder name)."),
    ("task", "string", "Which reading the item is: one model can serve several tasks (see 'Tasks'). Use it as the task indicator."),
    ("schema", "string", "Name of the output schema in callbot/debrief/record.py ('' for generated text)."),
    ("input.system", "string", "The exact system prompt production sends for this reading."),
    ("input.user", "string", "The exact user prompt production sends: the question, the reply, and any context the reading gets."),
    ("input.reply", "string", "The rep's words the reading is about, pulled out of input.user ('' when the prompt has no single reply, e.g. the memory reading)."),
    ("input.question", "string", "The question the bot asked, pulled out of input.user ('' when absent)."),
    ("output", "object", "The teacher's reading: the training label. Its fields depend on the task (see 'Tasks')."),
    ("label_source", "string", "'teacher' for every item here (a model's reading, not a person's). Gold labels come from the domain team's sheets."),
    ("teacher_model", "string", "The model that produced the output (e.g. MiniMax-M3)."),
    ("needs_human", "bool", "true = do not train on this item until a person has checked it (placement and restatement items; items where the teacher contradicts the behaviour a generated line was written for)."),
    ("teacher_disagrees_with_behaviour", "bool", "true = the line was generated to act out a behaviour (e.g. 'asks to wait') and the teacher read something else. Either the line or the teacher is wrong."),
    ("label_repaired", "bool", "true = the teacher gave a value outside the label set and it was replaced by what production uses (a move outside the tree's moves -> 'answers')."),
    ("source", "string", "'script' = from the domain team's scripted calls; 'generated' = an off-script rep line written by a model and replayed through the engine."),
    ("behaviour", "string", "For generated items: the behaviour the line was written to act out (e.g. hold_on, roster_other_doctor, barrier_resolved). '' for script items."),
    ("asr", "bool", "For generated items: the line was written as speech-recognition output (lower case, no punctuation, misheard words)."),
    ("generator", "string", "For generated items: the model that wrote the rep line."),
    ("source_id", "string", "Which script (and, for generated items, position and behaviour) the item came from."),
    ("turn", "int", "Turn number in the replayed call."),
    ("asked", "string", "The tree question (node id) asked at that turn."),
    ("tree_version", "string", "First 12 characters of the SHA-1 of the tree file the item was produced with."),
    ("cluster", "string", "Hash of the normalised rep reply (for memory readings: the last rep line plus the question). Items of one cluster are always in the same split - never split on id."),
    ("split", "string", "train / val / report_only. report_only = the corpus dev split the prompts were tuned on: report on it, never decide on it."),
    ("count", "int", "How many times this EXACT item (same task, same exact prompt) occurred while the data was built; duplicates are collapsed into one row. The scripts repeat replies across calls ('Yes.' to the roster confirmation hundreds of times). Use it as a sample weight, or ignore it to weigh every distinct item equally. It is not a label."),
]

# ---- per task: what the reading answers, where it comes from, which output field is the label, and allowed values ----
TASKS = {
    "move": ("What the reply DOES (answers, says more, corrects, asks back, drifts, stops, resumes, agrees to answer).",
             "Comprehender.move", "move", "moves"),
    "waits": ("Is the rep still asking the assistant to wait when the reply ends?", "Comprehender.waits", "outcome",
              ["ASKS_TO_WAIT", "GOES_ON"]),
    "asks_about": ("The rep asked a question back: about the question, to repeat it, what is recorded, or other.",
                   "Comprehender.asks_about", "outcome", ["ABOUT_THE_QUESTION", "REPEAT", "WHAT_IS_RECORDED", "OTHER"]),
    "answers": ("Did the reply answer the open question asked?", "Comprehender.answers", "outcome", ["ANSWERED", "OTHER_SUBJECT"]),
    "_route_raw": ("Which LATER questions (topic ids listed in the prompt) the reply already speaks to, with the rep's words.",
                   "Comprehender._route_raw", "filed", "the topic ids listed in input.user"),
    "outcome": ("Which of the question's closed answers the reply states, with the rep's words as proof.", "Comprehender.outcome",
                "outcome", "outcomes"),
    "said": ("Which facts (listed in the prompt) the reply states literally, each with the rep's words.", "Comprehender.said",
             "said", "facts"),
    "states_barrier": ("Does the text raise a barrier?", "Comprehender.states_barrier", "outcome", ["BARRIER", "NOTHING_RAISED"]),
    "identity": ("Who was visited: doctor, last name, account, location, other physicians.", "Comprehender.identity",
                 "(all fields)", None),
    "match_reply": ("What the rep's reply to the roster match means.", "Comprehender.match_reply", "verdict", "verdicts"),
    "_is_identifier": ("Second look: do these words identify a patient?", "Comprehender._is_identifier", "outcome",
                       ["IDENTIFIER", "NOT_IDENTIFIER"]),
    "_is_presence_check": ("Second look: are the words only checking someone is listening?", "Comprehender._is_presence_check",
                           "outcome", ["PRESENCE_CHECK", "anything else = not a presence check"]),
    "_is_new_occurrence": ("Second look: is this a NEW occurrence of an event already followed up?",
                           "Comprehender._is_new_occurrence", "outcome", ["NEW_ONE", "SAME_AGAIN"]),
    "_says_fact": ("Second look: do the rep's words state this fact?", "Comprehender._says_fact", "outcome",
                   ["SAYS_IT", "DOES_NOT_SAY_IT"]),
    "_eligibility_established": ("Second look before a patient is placed as eligible: is eligibility established?",
                                 "Comprehender._eligibility_established", "outcome", ["ESTABLISHED", "NOT_ESTABLISHED"]),
    "_speaks_of_a_patient": ("Second look: do the words speak of a particular patient?", "Comprehender._speaks_of_a_patient",
                             "outcome", ["A_PATIENT", "NOBODY_IN_PARTICULAR"]),
    "_makes_pointless": ("Second look before routing skips a later question: did the rep already tell us its answer?",
                         "Comprehender._makes_pointless", "outcome", ["TOLD_US", "NOT_TOLD"]),
    "_nothing_left": ("Second look before a question is taken as answered by earlier words.", "Comprehender._nothing_left",
                      "verdict", ["NOTHING_NEW", "SOMETHING_NEW"]),
    "_rules_out": ("Second look before a question is dropped as not applicable.", "Comprehender._rules_out", "verdict",
                   ["NOT_THE_CASE", "STILL_POSSIBLE"]),
    "about_item": ("Second look before a documented account barrier is passed over on earlier words: are they about THIS item?",
                   "Comprehender.about_item", "verdict", ["ABOUT_THIS_ITEM", "ABOUT_SOMETHING_ELSE"]),
    "_check": ("Is a restatement faithful to the rep's words? Dropping a hedge, a barrier or safety content counts as a change.",
               "Comprehender._check", "outcome", ["FAITHFUL", "CHANGES_OR_ADDS"]),
    "events": ("What must be acted on now: adverse event, product issue, patient identifier, hold on, presence check ...",
               "Comprehender.events", "events", "events"),
    "HeardReading": ("The memory: what has the rep ALREADY said, anywhere in the call, to this question?", "Comprehender.hear",
                     "gives (+ rep_words, still_missing, restated)", ["NOTHING", "PART", "ALL"]),
    "PremiseReading": ("Has the rep ruled out what the question presumes?", "Comprehender.hear (premise)", "premise",
                       ["STANDS", "RULED_OUT"]),
    "placement": ("The patients in the reply, where each stands, and the counts, with the rep's words as proof.",
                  "Comprehender.placement", "(all fields)", None),
    "reflect": ("The short 'Noted - ...' restatement of what the rep said.", "Comprehender.reflect", "text", None),
}

REFLECT_OUTPUT = {"text": ("string", "The restatement the model wrote."),
                  "kept": ("string", "What production kept after its checks (length, compliance guard, faithfulness); '' = dropped, the plain line is said instead.")}


def _schema_fields(schema: str) -> dict:
    """{field: (type, description)} from the Pydantic schema in record.py."""
    import callbot.debrief.record as rec
    cls = getattr(rec, schema, None)
    if cls is None:
        return {}
    props = cls.model_json_schema().get("properties", {})
    out = {}
    for name, p in props.items():
        t = p.get("type") or "/".join(x.get("type", "object") for x in p.get("anyOf", []) if x.get("type")) or "object"
        out[name] = (t, p.get("description", ""))
    return out


def _allowed(spec, tree, rows_of_task: list[dict]) -> list[str] | str:
    """The allowed values of the label field, from the tree or the code."""
    from callbot.debrief.record import MATCH_VERDICTS
    if isinstance(spec, list) or spec is None:
        return spec or []
    if spec == "moves":
        return list(tree.moves)
    if spec == "events":
        return list(tree.events)
    if spec == "facts":
        return list(tree.facts)
    if spec == "verdicts":
        return list(MATCH_VERDICTS)
    if spec == "outcomes":                   # the asked question's own outcomes: listed per question found in the data
        per = {}
        for r in rows_of_task:
            n = tree.node(r.get("asked", "")) or tree.node(r.get("asked", "").split(":")[0])
            if n is not None and n.outcomes:
                per.setdefault(n.id, sorted(n.outcomes))
        return [f"{nid}: {', '.join(v)}" for nid, v in sorted(per.items())] or ["the question's own outcomes, listed in input.user"]
    return spec


def write(d: Path, model: str, rows: list[dict]) -> None:
    import sys
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    from callbot.debrief.tree import DebriefTree
    tree = DebriefTree.load()
    tasks = {}
    for r in rows:
        tasks.setdefault(r["task"], []).append(r)
    doc = {"model": model, "item_fields": [{"field": f, "type": t, "meaning": m} for f, t, m in ITEM_FIELDS], "tasks": []}
    md = [f"# Data dictionary: {model}", "",
          "One JSON object per line in `train.jsonl.gz`, `val.jsonl.gz`, `report_only.jsonl.gz`. The model's requirements "
          "and this build's counts: `README.md`. Written by `training/build_datasets.py` (`training/data_dictionary.py`), "
          "so it always matches the data.", "", "## Item fields", "", "| field | type | meaning |", "|---|---|---|"]
    md += [f"| `{f}` | {t} | {m} |" for f, t, m in ITEM_FIELDS]
    md += ["", "## Tasks", "", "`task` says which reading an item is. The label is in `output`; its fields per task:", ""]
    for task, trows in sorted(tasks.items(), key=lambda kv: -len(kv[1])):
        what, code, label, spec = TASKS.get(task, ("", "", "", None))
        schema = trows[0].get("schema", "")
        fields = REFLECT_OUTPUT if task == "reflect" else _schema_fields(schema)
        allowed = _allowed(spec, tree, trows)
        md += [f"### `{task}` ({len(trows)} items)", "", what, "",
               f"- Produced in production by `{code}` (`callbot/debrief/comprehend.py`); output schema `{schema or 'text'}`.",
               f"- **Label field:** `output.{label}`" if not label.startswith("(") else f"- **Label:** {label}"]
        if allowed:
            md.append("- **Allowed values:** " + ("; ".join(f"`{a}`" if ':' not in a else a for a in allowed)
                                              if isinstance(allowed, list) else str(allowed)))
        md += ["", "| output field | type | meaning |", "|---|---|---|"]
        md += [f"| `{k}` | {t} | {desc or '-'} |" for k, (t, desc) in fields.items()]
        ex = next((r for r in trows if not r.get("needs_human")), trows[0])
        short = {"task": ex["task"], "input.reply": ex["input"].get("reply", "")[:200],
                 "input.question": ex["input"].get("question", "")[:200], "output": ex["output"], "count": ex.get("count", 1),
                 "source": ex.get("source", ""), "behaviour": ex.get("behaviour", "")}
        md += ["", "Example (prompt left out):", "", "```json", json.dumps(short, ensure_ascii=False, indent=1)[:1500], "```", ""]
        doc["tasks"].append({"task": task, "items": len(trows), "what": what, "production_code": code, "schema": schema,
                             "label_field": label, "allowed_values": allowed,
                             "output_fields": [{"field": k, "type": t, "meaning": desc} for k, (t, desc) in fields.items()]})
    (d / "DATA_DICTIONARY.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    (d / "data_dictionary.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False), encoding="utf-8")
