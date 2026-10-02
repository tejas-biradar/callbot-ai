# SUPERSEDED (2026-09-26) - do not build datasets from this brief

An independent review of this brief and `docs/postcall/SLM_PLAN.md` found that the data it produces cannot decide a model swap:
the scripts are ~88% duplicate replies (2,384 distinct in 19,945 turns), test labels would come from the teacher
itself, the training data overlapped the gates, and there is no real adverse-event data. The eight builders were
stopped. Their scripts (`training/build_m*.py`) are kept only as references for label rules and perturbations; their
output in `training_data/` is not to be used for training or evaluation and is not committed.

What replaces this brief: `docs/postcall/SLM_PLAN.md` revision 2 - Phase 0 (one logging replay through the real engine, 6.1),
the dataset rules (6.3: deduplicate and cluster before splitting, label provenance, other-family generation, ASR
noise), the never-trained list held by the lead (6.4), and the gold set (7.1). Section 12 lists the review findings.

The original brief follows, for the record.

---

# Training-data brief (shared by all eight builders)

Read `docs/postcall/SLM_PLAN.md` first (sections 3-7). You build the training data for ONE model (M1..M8). Work only inside
`training/` and `training_data/<your model dir>/`. Repository root: `C:\sb\products\callbot\callbot-ai`.

## Hard rules

- **Do not modify** any file outside `training/build_<mX>*.py` and `training_data/<your dir>/`. Not the code in
  `callbot/`, not the tree, not `.env`, not tests. Other agents work in parallel.
- **Never print, log or copy `.env` or any API key.** Use `callbot.config.Settings()`; it reads `.env` itself.
- **No git commands.** The lead reviews and commits.
- **Never use sealed data**: `.debrief_cache/*sealed*`, the `sealed` halves of any bank (keys starting `sealed`),
  `.debrief_cache/live_scenarios.json` sealed entries. Not for training, not for test.
- Shell: Git Bash. Run Python as `PYTHONUTF8=1 ./.venv/Scripts/python.exe ...` from the repo root.
- Model-call budget per builder: **at most 3,000 teacher calls** (gpt-5.4-mini, via the production reading methods)
  and **at most 300 generation calls** (gpt-5.4, for new rep replies). Run with **at most 4 threads**. Check
  `callbot.core.comprehend.FAILURES` after every run and report failed calls; a failed call returns an empty
  reading and must NOT become a label (drop those items).
- Use your own reading cache so parallel builders do not write the same file:
  `Comprehender(..., cache_path="training_data/<your dir>/.cache/readings.jsonl")`.

## Sources (what exists)

| Source | How to load | Notes |
|---|---|---|
| Domain scripts, 1,407 calls | `from callbot.postcall.corpus import load_corpus` -> `Script(id, brand, role, rep, turns=[Turn(ai, user)])`; `script.split` is `dev` (id % 5 == 0) or `heldout` | In each `Turn`, `ai` is the bot line and `user` is the rep's reply TO it. Map a bot line to its tree question with `Inventory.load().match(ai_line)` -> `(node_id, variant, slots)` or None (`callbot.postcall.inventory`). Clean, on-script language. |
| The tree | `from callbot.core.tree import DebriefTree; tree = DebriefTree.load()`; raw JSON at `fixtures/jnj/postcall/inlexzo_os_tree.json` | Label sets: `tree.moves`, `tree.events`, placement `flags` / phases, each node's `outcomes` / `tells`, `tree.questions[id]` (`asks_for`, `premise`, `parts`), `facts`. Build labels FROM the tree, never hard-code them. |
| Test banks (dev halves only) | `.debrief_cache/answers_bank.json`, `outcome_bank.json`, `identity_bank.json`, `filing_bank.json`, `facts_bank.json`, `deviation_bank.json` | Written by the large model. Use only keys starting `dev`. Look at the structure before using. |
| Domain team review calls (11) | `../feedbacks/*.json`, `../feedbacks/feedback2/*.json`, `feedback4/`, `feedback6/` (+ `.md` with reviewer notes) | `events` list; `type == "turn"` items have `rep`, `bot`, `raw.debrief` (`node`, `move`, `events`, `filed`, ...). The hardest real cases. **Test split only.** |
| Live-gate transcripts (dev) | `training_data/_sources/live_dev_{a,b,c,d}.json` | `calls[*].lines[*]` with `node`, `bot`, `rep`; `flags` = judged errors. Off-script language written by the large model playing reps. |
| Off-script behaviour seen live | `docs/postcall/nbq/scripts/*.txt` (rep lines), `callbot/postcall/tools/deviation_eval.py` (hand cases) | e.g. "sure" to a spelling request, "is this for the new patient or the old one?", "not at the moment" to a site question. |

The teacher is the PRODUCTION reading method with its exact prompt, e.g. `Comprehender.move`, `.events`, `.answers`,
`.outcome`, `.identity`, `.match_reply`, `.placement`, `._route_raw`, `._makes_pointless`, `._check`, `.reflect`,
`.summarise`, `.waits`, `.asks_about`, `.said` (`callbot/core/comprehend.py`). Build a Comprehender like
`DebriefRuntime` does (`callbot/postcall/service.py`): classifier model for readings, small for `speaker`, memory for
`memory`, compliance guard from `callbot.container.build_system(settings).compliance.guard_output`.

## Labels: be smart, not bulk

1. **Prefer labels you can derive without a model** (script structure, the tree, known-correct review cases,
   rule-based perturbations with a guaranteed label). Mark them `label_source: "rule"` / `"domain_review"`.
2. **Teacher labels** (`"teacher_gpt-5.4-mini"`) where no rule applies. Spend the budget on informative items, not
   thousands of look-alike on-script answers: sample on-script turns, and put the budget into off-script, rare and
   hard cases.
3. **Where a rule label and the teacher disagree, keep both** and write the item to `review.csv` for a human. Do not
   silently pick one. These disagreements are the most valuable output.
4. **Rare, costly classes first**: adverse events, patient identifiers, wrong skips, "hold on" vs an answer, a doctor
   who is not in the roster. Report their counts separately.
5. **Generated items** (gpt-5.4 writing new rep replies, e.g. paraphrases of the off-script behaviours above) must be
   labelled by the teacher or a rule and marked `source: "generated"`. Never let the generator write the label alone.

## Splits (by call, never by turn)

- `test`: the corpus `dev` scripts (id % 5 == 0) + all domain review calls + one of the four live-dev files (`d`).
- `val`: 10% of the corpus `heldout` scripts, chosen by `int(script.id) % 10 == 1`.
- `train`: the rest of `heldout`, the other live-dev files, dev bank items, generated items.
Items from the same call must land in the same split.

## Output (in `training_data/<your dir>/`)

- `train.jsonl`, `val.jsonl`, `test.jsonl`: one item per line:
  `{"id", "model", "head", "input": {...exactly what the model will receive at inference...}, "label": ..., "spans":
  [{"start", "end", "text", "type"}] (character offsets into the named input field; omit if none), "source",
  "source_id", "label_source", "split"}`
- `review.csv`: disagreements and doubtful items for a human (id, input summary, rule label, teacher label, why).
- `stats.json`: counts per split x head x label, per source, per label_source; teacher calls used; failed calls.
- `README.md` (plain English, no hype): what the model is for, the input fields and why each is there (the context
  from `docs/postcall/SLM_PLAN.md` section 5), the label set and where it comes from, sources and counts, how labels were made,
  known gaps and risks, how to rebuild.
- The builder script `training/build_<mX>_<name>.py`, runnable end to end (`--limit N` for a quick run,
  `--budget N` for teacher calls). Run it once fully within budget.

## What to report back (short)

Counts per split and per label, rare-class counts, number of review items, teacher/generation calls used, failed
calls, and the three biggest risks in your data.
