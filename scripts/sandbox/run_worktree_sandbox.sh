#!/usr/bin/env bash
# scripts/sandbox/run_worktree_sandbox.sh
# Launches an isolated rootless Podman sandbox for an Archon-dispatched Git worktree.

set -euo pipefail

TASK_ID="${1:-}"
WORKTREE_PATH="${2:-}"
MODE="${3:-verify}" # 'gate_authoring' | 'implement' (network allowlisted) | 'verify' (strict --network=none)

if [[ -z "${TASK_ID}" || -z "${WORKTREE_PATH}" ]]; then
  echo "Usage: $0 <TASK_ID> <WORKTREE_PATH> [gate_authoring|implement|verify]" >&2
  exit 1
fi

ABS_WORKTREE="$(realpath "${WORKTREE_PATH}")"
IMAGE_NAME="${SANDBOX_IMAGE:-localhost/sci-agent-sandbox:latest}"
CONTAINER_NAME="sci-sandbox-${TASK_ID}-$(date +%s)"

if [[ ! -d "${ABS_WORKTREE}" ]]; then
  echo "Error: Worktree path does not exist: ${ABS_WORKTREE}" >&2
  exit 1
fi

# Ensure mandatory gate and spec directories exist before mounting read-only
mkdir -p "${ABS_WORKTREE}/tests/gates" "${ABS_WORKTREE}/specs"

# Only attach a TTY when one is actually available (CI / subprocess runs are not).
TTY_ARGS=()
if [[ -t 0 && -t 1 ]]; then
  TTY_ARGS=(-it)
fi

echo "[Sandbox] Starting rootless Podman container '${CONTAINER_NAME}' in '${MODE}' mode..."

# Mount set per mode. Review mode mounts the whole workspace read-only, so the
# reviewer literally cannot change what it reviews (its verdict arrives on stdout
# and is written host-side by the delegation layer).
MOUNT_ARGS=()
if [[ "${MODE}" == "review" ]]; then
  MOUNT_ARGS=(-v "${ABS_WORKTREE}:/workspace:ro,Z")
else
  MOUNT_ARGS=(
    -v "${ABS_WORKTREE}:/workspace:Z"
    -v "${ABS_WORKTREE}/tests/gates:/workspace/tests/gates:ro,Z"
    -v "${ABS_WORKTREE}/specs:/workspace/specs:ro,Z"
  )
fi

NETWORK_ARGS=("--network=none")
# Verify only the task's own gate suite: a decomposed DAG has sibling tasks whose
# gates are legitimately still RED, and running the whole directory would fail
# every task. The contract's test_file is authoritative (same rule as
# scripts/gates/verify_task.sh); fall back to the whole directory only when the
# contract is missing or names a file that is not present in the worktree.
# The contract is read from the HOST path; only the pytest target is a container path.
GATE_TARGET="/workspace/tests/gates"
CONTRACT_PATH=""
if [[ -f "${ABS_WORKTREE}/specs/${TASK_ID}/gate_contract.json" ]]; then
  CONTRACT_PATH="${ABS_WORKTREE}/specs/${TASK_ID}/gate_contract.json"
elif [[ -f "${ABS_WORKTREE}/specs/gate_contract.json" ]]; then
  CONTRACT_PATH="${ABS_WORKTREE}/specs/gate_contract.json"
fi
if [[ -n "${CONTRACT_PATH}" ]]; then
  RESOLVED="$(python - "${CONTRACT_PATH}" <<'PY' 2>/dev/null || true
import json
import sys

print(json.load(open(sys.argv[1], encoding="utf-8")).get("test_file", ""))
PY
)"
  if [[ -n "${RESOLVED}" && -f "${ABS_WORKTREE}/${RESOLVED}" ]]; then
    GATE_TARGET="/workspace/${RESOLVED}"
  fi
fi
if [[ "${MODE}" == "verify" ]]; then
  CMD_ARGS=("bash" "-lc" "ruff check src/ tests/ && mypy src/ && python -m pytest ${GATE_TARGET} --timeout=60")
elif [[ "${MODE}" == "review" ]]; then
  # Independent review: read-only workspace, no network, own prompt. The verdict
  # is a JSON object on stdout, parsed host-side (fail-closed) by
  # src/pipeline/roles.parse_review_verdict.
  NETWORK_ARGS=("--network=none")
  REVIEW_PROMPT="${TASK_PROMPT:-Review the implemented task under /workspace against its spec and gate suite and return a structured JSON verdict.}"
  if [[ -n "${TASK_DIAGNOSTIC_FEEDBACK:-}" ]]; then
    REVIEW_PROMPT="${REVIEW_PROMPT}

Previous review findings (verify each is addressed, do not rubber-stamp):
${TASK_DIAGNOSTIC_FEEDBACK}"
  fi
  CMD_ARGS=("opencode" "run" "${REVIEW_PROMPT}")
elif [[ "${MODE}" == "gate_authoring" ]]; then
  # Red-phase gate authoring: agent may write tests/gates/** and specs/**, never src/**.
  NETWORK_ARGS=("--network=slirp4netns:allow_host_loopback=false")
  AUTHORING_PROMPT="${TASK_PROMPT:-Read the gate contract under /workspace/specs/ and author the deterministic gate suite for this task. Do not write implementation code under /workspace/src/; the suite must fail against the unimplemented target (Red phase).}"
  if [[ -n "${TASK_DIAGNOSTIC_FEEDBACK:-}" ]]; then
    AUTHORING_PROMPT="${AUTHORING_PROMPT}

Previous pre-flight diagnostics (tighten these gates):
${TASK_DIAGNOSTIC_FEEDBACK}"
  fi
  CMD_ARGS=("opencode" "run" "${AUTHORING_PROMPT}")
elif [[ "${MODE}" == "implement" ]]; then
  # In implement mode, allow outbound network via slirp4netns/pasta (host loopback blocked).
  # Combine with an HTTP_PROXY egress allowlist for LLM APIs & Hindsight MCP.
  NETWORK_ARGS=("--network=slirp4netns:allow_host_loopback=false")
  IMPLEMENT_PROMPT="${TASK_PROMPT:-Read the task specification under /workspace/specs/ and implement it in /workspace/src/. The tests under /workspace/tests/gates/ are read-only; never modify them.}"
  if [[ -n "${TASK_DIAGNOSTIC_FEEDBACK:-}" ]]; then
    IMPLEMENT_PROMPT="${IMPLEMENT_PROMPT}

Previous gate failure diagnostics (fix these before finishing):
${TASK_DIAGNOSTIC_FEEDBACK}"
  fi
  CMD_ARGS=("opencode" "run" "${IMPLEMENT_PROMPT}")
fi

podman run --rm "${TTY_ARGS[@]}" \
  --name "${CONTAINER_NAME}" \
  --userns=keep-id \
  --cap-drop=ALL \
  --security-opt=no-new-privileges \
  --read-only \
  --tmpfs /tmp:rw,noexec,nosuid,size=512m \
  --cpus="2.0" \
  --memory="4g" \
  --pids-limit=256 \
  "${NETWORK_ARGS[@]}" \
  "${MOUNT_ARGS[@]}" \
  -e PIPELINE_PHASE="${PIPELINE_PHASE:-${MODE}}" \
  -e TASK_ID="${TASK_ID}" \
  -e UV_CACHE_DIR=/tmp/uv-cache \
  "${IMAGE_NAME}" \
  "${CMD_ARGS[@]}"
