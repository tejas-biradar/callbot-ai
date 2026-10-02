#!/usr/bin/env bash
# Resume (or start) the training-data labelling after a restart. Safe to run any number of times:
#   - generated lines already written are reused (training_data/_gen/lines.jsonl);
#   - a line or script with a `done` row in its log is skipped; one cut off mid-run is redone;
#   - every reading already made is in the on-disk cache (.debrief_cache/readings.<model>.jsonl), so redoing costs nothing.
# Uses the models in .env - check they are MiniMax before running (OpenAI is for validation only).
#
#   bash training/resume_labelling.sh            # from the repository root; output in training_data/_gen/run.log and
#                                                # training_data/_log/replay.out
set -u
cd "$(dirname "$0")/.."
if grep -qE '^(CLASSIFIER|MEMORY|SMALL|LARGE)_PROVIDER=openai' .env; then
  echo "refusing: .env has an OpenAI reader role - switch it to MiniMax first" >&2
  exit 1
fi
export PYTHONUTF8=1
./.venv/Scripts/python.exe -u training/generate_offscript.py --per-kind 100 >> training_data/_gen/run.log 2>&1
./.venv/Scripts/python.exe -u -m callbot.postcall.tools.reading_replay --scripts 300 --dev --workers 8 >> training_data/_log/replay.out 2>&1
./.venv/Scripts/python.exe -u training/build_datasets.py > training_data/build.out 2>&1
echo "labelling finished: $(date)" >> training_data/_gen/run.log
