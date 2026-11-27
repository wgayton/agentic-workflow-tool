#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# Local Lab Bootstrap Script (Podman + Local Kubernetes + Agentic Pipeline)
# Target path: scripts/agentic_workflow_tool/repo_bootstrap/bootstrap_local_lab.sh
# ==============================================================================

REPO_ROOT="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
cd "${REPO_ROOT}"

echo "==> [1/6] Checking core host binaries..."
REQUIRED_CMDS=(git podman python3 node npm curl jq)
for cmd in "${REQUIRED_CMDS[@]}"; do
  if ! command -v "${cmd}" >/dev/null 2>&1; then
    echo "ERROR: Missing required tool '${cmd}'. Refer to docs/INSTALL_GUIDE.md Step 1." >&2
    exit 1
  fi
done

if command -v kubectl >/dev/null 2>&1; then
  echo "    kubectl detected: $(kubectl version --client --short 2>/dev/null || echo 'installed')"
else
  echo "WARNING: kubectl not found. Install k3s or kind per docs/INSTALL_GUIDE.md Step 2."
fi

echo "==> [2/6] Verifying rootless Podman configuration..."
if ! podman info --format '{{.Host.Security.Rootless}}' | grep -q "true"; then
  echo "WARNING: Podman is not running in rootless mode."
fi
systemctl --user enable --now podman.socket 2>/dev/null || true

echo "==> [3/6] Scaffolding repository directory structure..."
mkdir -p   src/research   src/orchestrator   specs   tests/gates   docs   container   k8s   .opencode/plugins   .github/workflows   scripts/agentic_workflow_tool/repo_bootstrap   scripts/agentic_workflow_tool/sandbox

touch src/__init__.py src/research/__init__.py src/orchestrator/__init__.py tests/__init__.py tests/gates/__init__.py

echo "==> [4/6] Setting up Python virtual environment & scientific/orchestration packages..."
if ! command -v uv >/dev/null 2>&1; then
  echo "    Installing uv..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="${HOME}/.local/bin:${PATH}"
fi

uv venv .venv --python 3.11 --allow-existing
# shellcheck disable=SC1091
source .venv/bin/activate

uv pip install --quiet   langgraph langchain-core pydantic   pytest pytest-timeout pandera hypothesis   ruff mypy httpx pyyaml

echo "==> [5/6] Setting up Node.js / TypeScript tooling for OpenCode plugins..."
if [[ ! -f package.json ]]; then
  npm init -y >/dev/null
fi
npm install --save-dev --silent typescript @types/node tsx

echo "==> [6/6] Checking Podman Secrets & Sandbox Image..."
for sec in github_token llm_api_key hindsight_api_key; do
  if ! podman secret inspect "${sec}" >/dev/null 2>&1; then
    echo "    [!] Podman secret '${sec}' not set. Create via: printf 'VAL' | podman secret create ${sec} -"
  fi
done

if [[ -f container/Containerfile.agent ]]; then
  echo "    Building localhost/sci-agent-sandbox:latest..."
  podman build -t localhost/sci-agent-sandbox:latest -f container/Containerfile.agent .
else
  echo "    [!] container/Containerfile.agent not found yet; skipping image build."
fi

echo ""
echo "Local lab bootstrap complete. Next steps:"
echo "  1. Set missing Podman/K8s secrets (see docs/INSTALL_GUIDE.md Step 3)"
echo "  2. Deploy Hindsight to local Kubernetes: kubectl apply -f k8s/hindsight.yaml"
echo "  3. Test worktree sandbox: ./scripts/agentic_workflow_tool/sandbox/run_worktree_sandbox.sh verify ."
