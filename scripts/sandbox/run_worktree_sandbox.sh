#!/usr/bin/env bash
# scripts/agentic_workflow_tool/sandbox/run_worktree_sandbox.sh
# Launches an isolated rootless Podman sandbox for an Archon-dispatched Git worktree.

set -euo pipefail

TASK_ID="${1:-}"
WORKTREE_PATH="${2:-}"
MODE="${3:-verify}" # 'implement' (network allowlisted) | 'verify' (strict --network=none)

if [[ -z "${TASK_ID}" || -z "${WORKTREE_PATH}" ]]; then
  echo "Usage: $0 <TASK_ID> <WORKTREE_PATH> [implement|verify]"
  exit 1
fi

ABS_WORKTREE="$(realpath "${WORKTREE_PATH}")"
IMAGE_NAME="${SANDBOX_IMAGE:-localhost/sci-agent-sandbox:latest}"
CONTAINER_NAME="sci-sandbox-${TASK_ID}-$(date +%s)"

if [[ ! -d "${ABS_WORKTREE}" ]]; then
  echo "Error: Worktree path does not exist: ${ABS_WORKTREE}"
  exit 1
fi

# Ensure mandatory gate and spec directories exist before mounting read-only
mkdir -p "${ABS_WORKTREE}/tests/gates" "${ABS_WORKTREE}/specs"

echo "[Sandbox] Starting rootless Podman container '${CONTAINER_NAME}' in '${MODE}' mode..."

NETWORK_ARGS=("--network=none")
CMD_ARGS=("bash" "-c" "ruff check src/ tests/ && mypy src/ && pytest tests/gates/ --timeout=60")

if [[ "${MODE}" == "implement" ]]; then
  # In implement mode, allow outbound network via slirp4netns/pasta (host loopback blocked)
  # Combine with an HTTP_PROXY egress allowlist for LLM APIs & Hindsight MCP
  NETWORK_ARGS=("--network=slirp4netns:allow_host_loopback=false")
  CMD_ARGS=("opencode")
fi

podman run --rm -it \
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
  -v "${ABS_WORKTREE}:/workspace:Z" \
  -v "${ABS_WORKTREE}/tests/gates:/workspace/tests/gates:ro,Z" \
  -v "${ABS_WORKTREE}/specs:/workspace/specs:ro,Z" \
  -e UV_CACHE_DIR=/tmp/uv-cache \
  "${IMAGE_NAME}" \
  "${CMD_ARGS[@]}"
