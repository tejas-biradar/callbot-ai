# Training data for the in-house models

This folder builds the training data for the six models in `docs/postcall/SLM_PLAN.md` section 4.1 (five classifiers and one
small LLM). Read that document first. This page covers where the data comes from, how it is labelled, what is missing
and how to rebuild it.

## Where the data comes from

The data is not written by hand, and it is not rebuilt from the scripts after the fact. The bot's real engine is run
with a reading log switched on (`Comprehender.log_path` in `callbot/core/comprehend.py`). Each reading the engine
makes is written with its exact input (the system prompt and the user prompt), the task, the call and turn it belongs
to, the model, and whether the call failed. A model trained on these items therefore sees the same input it will see in
production.

There are two sources, and both go through the same engine:

| Source | Script | Log | What it covers |
|---|---|---|---|
| The domain team's scripts | `callbot/postcall/tools/reading_replay.py` | `training_data/_log/readings.jsonl` | 300 held-out scripts, chosen to cover the most distinct (question, reply) pairs, plus the corpus dev split, tagged report-only |
| Off-script lines | `training/generate_offscript.py` | `training_data/_log/generated.jsonl` | Rep behaviour the scripts do not contain (see below) |

### Why off-script lines are needed

All 1,407 scripts are INLEXZO/OS, and they are on-script by design. In the script log:

- 97% of reply acts are "answers";
- only one rep ever asks to wait;
- every roster match is confirmed;
- the adverse-event turns are 131 distinct template replies.

A model trained only on the scripts would learn that reps always answer, and the domain review found the opposite.

`generate_offscript.py` asks a generator model (`--generator`, MiniMax-M3 by default) to write rep lines in context. For each line, the generator is shown:

- the last four turns of a held-out script;
- the question just asked, and the scripted answer to it;
- one behaviour to act out.

There are 22 behaviours: hold on, ready but wait, wait then answer, someone else was asked to wait, short on time,
agrees to spell, question back, "what have you got", tangent, small talk, stop, correction, the three roster
rejections plus a loose confirmation, a side effect in passing, a product issue, answering the next question too, ruling
out the next question, field vocabulary (BV, PA, buy and bill, TAR-200, ...), and a partial answer.

About 30% of the lines are written as speech-recogniser output: lower case, no punctuation, one or two misheard words.

**Documented account barriers** (`docs/ACCOUNT_BARRIERS.md`): ten more behaviours put the barrier question into the call
right before the close, bound to one of the 12 barriers in `fixtures/jnj/accounts/inlexzo_os_accounts.json`, and have
MiniMax write the rep's reply: resolved, partly, still open, no update, disputed, ambiguous, a question back, "hang on",
"I spoke to the billing office, not the doctor", and the item mentioned earlier in the call before it is asked (which
labels the memory reading and the `about_item` second look). The scripts contain no barrier questions, so this is the
only source of barrier training data.

Each line is put into the script at that point and the call is replayed through the engine, which stops one turn after
the insertion because later scripted turns would no longer fit. The readings of the unchanged script before the line
are tagged `prefix_until` and skipped by the builder, since the script log already holds them.

## How items are labelled

Every label is the teacher's reading: the reader models set in `.env` (CLASSIFIER and MEMORY), through the
production prompts. The label source is `label_source: "teacher"`, and each item records `teacher_model`. The current
build uses MiniMax-M3 as teacher. OpenAI is used only for validation runs.

The generator and the teacher are currently the same model (MiniMax-M3). SLM_PLAN 6.3 asks for generation from a
different family than the teacher, so the teacher does not grade its own writing. The behaviour check below partly
covers this, because it compares the teacher's reading against what the line was written to do. Before the gold set is
built, the lines should also be generated from a second family.

- Teacher labels are training material. They cannot show that a model is better than the teacher; only the gold set
  can (SLM_PLAN 7.1).
- `needs_human: true` marks three kinds of item:
  - placement and restatement items (the domain review found the teacher wrong on 29% of patient lists and on 4 of 11
    restatements);
  - generated items where the teacher's reading contradicts the behaviour the line was written for
    (`teacher_disagrees_with_behaviour`);
  - any generated item the teacher read as naming a patient. The generator is told never to name one, so this is a
    misheard word being read as a name.

  In the pilot these checks caught "i need to pull over" read as the rep ending the call, "hong" (a mishearing of
  "hang on") read as a patient name, and an ASR-garbled "dysuria" read as no event.
- Do not train on `needs_human` items until a person has checked them.
- A teacher label outside the reading's label set is never trained on as given. A `move` outside the tree's moves is
  stored as `answers` - what production uses (`Comprehender.move`) - and marked `label_repaired` (MiniMax often gives the
  flag name `also_says_more` as the move); any other out-of-set label is dropped and counted.

## Model requirements and data dictionaries

Each model folder in `training_data/` has three documents, all written by the build so they match the data:

- `README.md`: what the model is, what is expected of it, its classes with examples, how to use the data, how to train
  it, the expected output at inference with examples, known gaps - from `training/models/<model>.md` - followed by this
  build's counts;
- `DATA_DICTIONARY.md`: every item field (including `count`: how many times an identical item occurred - a sample
  weight, not a label) and, per task, the label field, its allowed values and every output field - from
  `training/data_dictionary.py`;
- `data_dictionary.json`: the same, for code.

## Model requirements (source)

`training/models/<model>.md`, one per model (the five classifiers and the small LLM): what the model is for, which live
reading it replaces, its input, output, latency and accuracy bar, its costly errors, the tasks and labels in its data,
how the data is used, and the known gaps. The builder copies each into its data folder as `README.md` and adds what
that build put there (splits, tasks, label distribution, items needing a person).

## Output

One folder per model under `training_data/`:

| File | Content |
|---|---|
| `train.jsonl`, `val.jsonl` | Items split by cluster, where a cluster is the normalised rep reply (or, for memory readings, the last rep line plus the question). One reply never sits on both sides. Exact duplicates are collapsed, with a `count`. |
| `report_only.jsonl` | Items from the corpus dev split. The prompts were tuned on it, so results there favour the teacher. Dev items whose reply already appears in training are dropped. |
| `stats.json` | Counts per split, task and label. |

Each item carries:

- `input.system` and `input.user` (the exact prompt);
- `input.reply` and `input.question` (the parts a classifier reads);
- `output` (the teacher's reading);
- `task`, `schema`, `teacher_model`, `tree_version`;
- `source`, `source_id`, `turn`, `asked`;
- `behaviour`, `asr`, `generator` (generated items only);
- `cluster`, `split`, `count`, `needs_human`.

`training_data/_labelling/<model>.csv` holds blind labelling sheets for the domain team: up to 400 items per model,
sampled across tasks and labels, with the teacher's answer hidden. The gold set is made from these.

`training_data/` is versioned in its BUILT form: per model `train` / `val` / `report_only` as `*.jsonl.gz` (read with `pandas.read_json(path, lines=True)` or `datasets.load_dataset("json", data_files=...)`), `README.md`, `stats.json`; the blind labelling sheets in `_labelling/`; the generated rep lines in `_gen/lines.jsonl`. The raw reading log (`_log/`, ~900 MB) and the plain `.jsonl` copies are not committed; `bash training/resume_labelling.sh` rebuilds them (cached readings cost nothing). All rep speech in it is synthetic: the domain team's scripted calls and model-generated lines - no production calls.

## What is never used here

The sealed banks, the `deviation_eval` hand cases, the `docs/postcall/nbq/scripts/domain*.txt` scripts, the domain team's
review calls and the live-gate dev file (SLM_PLAN 6.4). The generator uses its own prompts and never these sets.
Generated items are training material only: never a test or gold item.

## How to rebuild

```bash
PYTHONUTF8=1 ./.venv/Scripts/python.exe -m callbot.postcall.tools.reading_replay --scripts 300 --dev   # script log (cached readings cost nothing)
PYTHONUTF8=1 ./.venv/Scripts/python.exe training/generate_offscript.py --per-kind 100        # off-script lines + their readings
PYTHONUTF8=1 ./.venv/Scripts/python.exe training/build_datasets.py                           # datasets, stats, labelling sheets
```

- Readings are cached per reader model in `.debrief_cache/`. Lines are cached in `training_data/_gen/lines.jsonl`.
- Both scripts skip what is already done, so raising `--per-kind` only adds the new lines.
- A changed tree or prompt gives new readings, and the `tree_version` on each item says which tree it came from.
- Check for `*** INVALID RUN` and the failure report at the end of each run. The builder drops failed calls, but a run
  with many failures is missing data.

## After a restart

Run `bash training/resume_labelling.sh` from the repository root. It is safe to run any number of times:

- lines already written are reused;
- a line or script whose run finished (a `done` row in its log) is skipped, and one cut off mid-run is redone;
- every reading already made is in the on-disk cache, so redoing one costs nothing;
- one failing line or script is reported and retried next time, and never stops the run;
- it refuses to start if `.env` points a reader role at OpenAI.

It runs the generated lines, then the scripts, then the dataset build. Progress is in `training_data/_gen/run.log` and
`training_data/_log/replay.out`.

## What is still missing

- **Gold labels.** The domain team labels the sheets, and PV rules on what is reportable. Until then no swap can be
  decided.
- **Real adverse-event language.** Generated side effects are not PV narratives. Model 5 needs de-identified
  narratives from PV, and its test set must never contain generated items.
- **Real rep speech and real ASR output.** The noise here is written by a model. The first recordings from the voice
  loop replace it.
- **Other brands and roles.** Everything here is INLEXZO/OS. A second tree is needed to show whether the models carry
  over (SLM_PLAN 8.2).
- The old per-model builders (`build_m*.py`, `BRIEF.md`) are superseded and kept for reference only.
