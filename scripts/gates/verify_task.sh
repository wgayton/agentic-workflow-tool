#!/usr/bin/env bash
# Deterministic one-shot gate runner for a single task.
#
# Usage: scripts/gates/verify_task.sh <task_id> [specs_dir] [gates_dir]
#
# Exit code 0 means every gate passed; any non-zero exit means the task failed
# its deterministic contract and must not be merged/dispatched downstream.
set -euo pipefail

TASK_ID="${1:-}"
SPECS_DIR="${2:-specs}"
GATES_DIR="${3:-tests/gates}"

if [[ -z "${TASK_ID}" ]]; then
  echo "Usage: $0 <task_id> [specs_dir] [gates_dir]" >&2
  exit 2
fi

# Run from a tree that actually contains src/ (the repo root or a task worktree).
# Without it ruff fails with a confusing "No such file" and mypy has nothing to check.
if [[ ! -d "src" ]]; then
  echo "[gate] ERROR: no src/ directory in $(pwd)." >&2
  echo "[gate] Run this from the repository root or from a task worktree (a fresh" >&2
  echo "[gate] worktree created from main contains src/ and the task's specs/)." >&2
  exit 2
fi

REPORTS_DIR="${REPORTS_DIR:-reports}"
mkdir -p "${REPORTS_DIR}"

resolve_test_file() {
  local contract=""
  if [[ -f "${SPECS_DIR}/${TASK_ID}/gate_contract.json" ]]; then
    contract="${SPECS_DIR}/${TASK_ID}/gate_contract.json"
  elif [[ -f "${SPECS_DIR}/gate_contract.json" ]]; then
    contract="${SPECS_DIR}/gate_contract.json"
  fi
  if [[ -n "${contract}" ]]; then
    python - "${contract}" <<'PY'
import json
import sys

print(json.load(open(sys.argv[1], encoding="utf-8")).get("test_file", ""))
PY
  fi
}

CONTRACT_TEST="$(resolve_test_file)"
if [[ -n "${CONTRACT_TEST}" && -f "${CONTRACT_TEST}" ]]; then
  GATE_TARGET="${CONTRACT_TEST}"
elif [[ -f "${GATES_DIR}/test_${TASK_ID//-/_}.py" ]]; then
  GATE_TARGET="${GATES_DIR}/test_${TASK_ID//-/_}.py"
else
  GATE_TARGET="${GATES_DIR}/"
fi

echo "[gate] task=${TASK_ID} specs=${SPECS_DIR} gates=${GATE_TARGET}"

echo "[gate] ruff check src/ tests/"
ruff check src/ tests/

echo "[gate] mypy src/"
mypy src/

echo "[gate] pytest ${GATE_TARGET}"
python -m pytest "${GATE_TARGET}" -v --timeout=60 --junitxml="${REPORTS_DIR}/${TASK_ID}.xml"

echo "[gate] PASSED ${TASK_ID}"
