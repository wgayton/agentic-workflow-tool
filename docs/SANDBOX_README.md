# Podman & Kubernetes Sandbox Architecture

This directory provides a rootless **Podman-first sandbox** for the Research & Scientific Coding Agentic Pipeline, with direct manifest parity for **Kubernetes** CI and cluster execution.

## Recommended Repository Folder Structure

```
agentic_workflow_tool/
├── container/
│   ├── Containerfile.agent             # Pre-baked Python (pytest, Pandera, Hypothesis, Ruff, mypy) + Node.js/OpenCode
│   └── sandbox-pod.yaml                # Unified OCI Pod manifest (Podman `play kube` & Kubernetes)
├── scripts/
│   └── agentic_workflow_tool/
│       ├── repo_bootstrap/
│       │   ├── bootstrap.sh            # Host environment & dependency bootstrapper
│       │   └── prerequisites.md        # System prerequisites & secret setup guide
│       └── sandbox/
│           └── run_worktree_sandbox.sh # Archon worktree launcher with :ro,Z gate mounts
├── src/                                # Agent-modifiable implementation code
├── specs/                              # Read-only task contracts (spec.md, gate_contract.json)
├── tests/
│   └── gates/                          # Read-only Red/Green pytest + Pandera + Hypothesis gates
└── .opencode/
    └── plugins/
        └── gate-guard.ts               # Inner-loop TypeScript lifecycle hook blocking gate edits
```

## Security & Isolation Controls

1. **Rootless User Namespace (`--userns=keep-id`):** Containers run without root privileges on the host while preserving exact host UID/GID ownership on files written inside the Git worktree.  
2. **Kernel-Enforced Read-Only Gates (`:ro,Z`):** During implementation and verification, `tests/gates/` and `specs/` are bind-mounted read-only (`:ro,Z`) over `/workspace`, preventing any Python subprocess or shell command from tampering with tests.  
3. **Egress & Network Isolation:**  
   - **`verify` mode:** Runs with `--network=none` so deterministic gates (`pytest`, `Pandera`, `Hypothesis`, `Ruff`, `mypy`) execute completely offline.  
   - **`implement` mode:** Blocks host loopback (`allow_host_loopback=false`) and routes outbound traffic through an allowlisted proxy.  
4. **Secret Separation (Pod Topology):** In `sandbox-pod.yaml`, `GITHUB_TOKEN` and `HINDSIGHT_API_KEY` are mounted exclusively into `mcp-sidecar`, never into `agent-runner`.

## Quick-Start Instructions

### 1\. Build the Base Sandbox Image (Local Podman)

```sh
podman build -t localhost/sci-agent-sandbox:latest -f container/Containerfile.agent .
```

### 2\. Run an Isolated Worktree Task via Podman

```sh
chmod +x scripts/sandbox/run_worktree_sandbox.sh

# Run offline deterministic gate verification
./scripts/sandbox/run_worktree_sandbox.sh task-101 ../worktrees/task-101 verify

# Launch OpenCode agent inside the sandboxed worktree
./scripts/sandbox/run_worktree_sandbox.sh task-101 ../worktrees/task-101 implement
```

### 3\. Deploy Pod Topology Locally or on Kubernetes

```sh
# Local Podman Pod execution
podman play kube container/sandbox-pod.yaml

# Kubernetes Cluster / CI execution (after configuring secrets & volume claims)
kubectl create secret generic sci-pipeline-secrets \
  --from-literal=hindsight_api_key="$HINDSIGHT_API_KEY" \
  --from-literal=github_token="$GITHUB_TOKEN"
kubectl apply -f container/sandbox-pod.yaml
```

&nbsp;

* **`Containerfile.agent`** *(place in `container/Containerfile.agent`)*: Multi-runtime OCI image pre-baked with Python 3.11, `uv`, scientific libraries (`numpy`, `scipy`, `pandas`, `pandera`, `hypothesis`), deterministic linters/runners (`pytest`, `pytest-timeout`, `ruff`, `mypy`, `pydantic`, `langgraph`), and Node.js 20 LTS with OpenCode and TypeScript.  
* **`sandbox-pod.yaml`** *(place in `container/sandbox-pod.yaml`)*: Unified OCI Pod manifest compatible with both local rootless `podman play kube` and Kubernetes (`kubectl apply`). Separates `agent-runner` (zero secrets, read-only rootfs, `:ro` gate mounts) from `mcp-sidecar` (scoped `GITHUB_TOKEN` and `HINDSIGHT_API_KEY`).  
* **`run_worktree_sandbox.sh`** *(place in `scripts/sandbox/run_worktree_sandbox.sh`)*: Archon-ready rootless Podman launcher (`--userns=keep-id`, `--cap-drop=ALL`, `:ro,Z` mounts on `tests/gates/` and `specs/`) supporting both offline `verify` mode (`--network=none`) and isolated `implement` mode.  
* **`SANDBOX_README.md`** *(place in `docs/SANDBOX_README.md` or `container/README.md`)*: Full directory layout, security controls, and step-by-step instructions for building the image, launching worktrees, and deploying to Kubernetes.

&nbsp;

## Local `podman play kube` on SELinux hosts

`podman kube play` does not apply SELinux labels to hostPath volumes. Label the
worktree tree once before launching the pod:

```sh
chcon -R -t container_file_t -l s0 /tmp/agentic-worktree/worktree
podman kube play --userns=keep-id container/sandbox-pod.yaml
```

Kubernetes needs no equivalent step (fsGroup/MCS relabels the volume). The
scripted path (`scripts/sandbox/run_worktree_sandbox.sh`) mounts with `:Z` and
needs no manual relabeling.
