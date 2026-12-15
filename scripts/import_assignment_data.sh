#!/usr/bin/env bash
set -euo pipefail
SOURCE_DIR="${1:-}"
if [[ -z "$SOURCE_DIR" || ! -d "$SOURCE_DIR" ]]; then
  echo "Usage: make import-data SOURCE=/path/to/mlops-hw-3-base" >&2
  exit 2
fi
mkdir -p data tools
for file in knowledge.jsonl service_state.json cases_dev.jsonl cases_eval.jsonl; do
  if [[ ! -f "$SOURCE_DIR/data/$file" ]]; then
    echo "Missing: $SOURCE_DIR/data/$file" >&2
    exit 2
  fi
  cp "$SOURCE_DIR/data/$file" "data/$file"
done
if [[ -f "$SOURCE_DIR/tools/validate_data.py" ]]; then
  cp "$SOURCE_DIR/tools/validate_data.py" tools/validate_data.py
fi
echo "Assignment datasets copied to ./data (source repository was not modified)."
