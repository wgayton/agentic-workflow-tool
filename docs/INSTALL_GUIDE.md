# Local Lab Installation Guide: Research & Scientific Coding Agentic Pipeline

Deploy the pipeline on a single local machine (Linux / WSL2). Everything in
**Part 1–5** was executed and verified on a Fedora 45 host (rootless Podman 6.2,
Python 3.11 via `uv`); **Part 6–7** (Kubernetes + Hindsight, MCP live) is written
from the manifests and is marked *unverified here* — there was no reachable
cluster on that machine.

> TL;DR: clone → `uv venv` + `pip install -e ".[dev]"` → build the sandbox image
> → `scripts/gates/verify_task.sh <task_id>` (host) or
> `scripts/sandbox/run_worktree_sandbox.sh <task> <worktree> verify` (offline,
> in-container). Two commands, and the deterministic gate layer is live.

---

## 1. Prerequisites

| Tool | Why | Check |
|---|---|---|
| `git` | repo + worktrees | `git --version` |
| `gh` | GitHub is the system of record | `gh auth status` → account with `repo` **and** `project` scopes |
| Podman (rootless) | Phase 4 sandbox | `podman version` ≥ 6; `podman info --format '{{.Host.Security.Rootless}}'` → `true` |
| `uv` | Python env management | `uv --version` |
| Python 3.11 | runtime | `uv python find 3.11` |
| `kubectl` (+ k3s/kind) | Hindsight memory service (optional) | `kubectl get nodes` |
| `bun` (or Node 20 + npm) | gate-guard TypeScript checks | `bun --version` / `node --version` |

```bash
# Fedora / RHEL
sudo dnf install -y git gh podman python3.11 python3.11-devel jq curl
curl -LsSf https://astral.sh/uv/install.sh | sh          # uv
# WSL2 / Ubuntu: same list via apt (see the git history of this file for apt lines)

# subuid/subgid ranges must exist for your user (rootless Podman)
grep "^${USER}:" /etc/subuid /etc/subgid
```

## 2. Clone and verify the gate baseline

```bash
git clone https://github.com/wgayton/agentic-workflow-tool.git
cd agentic-workflow-tool

uv venv --python 3.11 .venv
uv pip install --python .venv/bin/python -e ".[dev]"      # numpy/pandas/pandera/hypothesis/pytest + ruff/mypy
uv pip install --python .venv/bin/python openpyxl         # only to edit 05_Pipeline_Task_Tracker.xlsx

.venv/bin/python -m ruff check src/ tests/
.venv/bin/python -m mypy src/
.venv/bin/python -m pytest tests/ -q                       # expected: all green
```

One-shot per-task gate (JUnit report to `reports/`):

```bash
bash scripts/gates/verify_task.sh task-01-solver          # also: task-data-schema, task-core-solver
```

## 3. Build the sandbox image (once per machine)

```bash
podman build -t localhost/sci-agent-sandbox:latest -f container/Containerfile.agent .
podman run --rm --network=none localhost/sci-agent-sandbox:latest \
  python -c "import yaml,pandera,hypothesis,pydantic; print('py-ok')"
```

The image is Python 3.11 + the scientific stack + `pyyaml` (required by `mypy`
inside the container) + Node/TypeScript + the OpenCode CLI.

## 4. Run gates inside the sandbox (offline, read-only gates)

```bash
mkdir -p ../worktrees/task-01-solver
git archive HEAD | tar -x -C ../worktrees/task-01-solver
./scripts/sandbox/run_worktree_sandbox.sh task-01-solver ../worktrees/task-01-solver verify
# usage: <TASK_ID> <WORKTREE_PATH> [gate_authoring|implement|verify]
```

- `verify` → `--network=none`, `ruff` + `mypy` + `pytest tests/gates/`, `tests/gates` and `specs` mounted `:ro,Z`.
- `implement` → allowlisted network via slirp4netns, runs `opencode run` (needs an LLM provider).
- `gate_authoring` → agent may write `tests/gates/**` + `specs/**`, never `src/**`.
- `PIPELINE_PHASE` (`GATE_AUTHORING`/`IMPLEMENTATION`/`VERIFY`) is exported by the launcher / dispatcher and enforced by `.opencode/plugins/gate-guard.ts`.

## 5. Kubernetes-style pod (optional, same image)

```bash
mkdir -p /tmp/agentic-worktree/worktree && git archive HEAD | tar -x -C /tmp/agentic-worktree/worktree
# SELinux hosts (Fedora/RHEL): podman kube play does not relabel hostPath volumes
chcon -R -t container_file_t -l s0 /tmp/agentic-worktree/worktree
podman kube play --userns=keep-id container/sandbox-pod.yaml
podman logs sci-agent-sandbox-agent-runner          # expect the gate suite to pass offline
podman pod rm -f sci-agent-sandbox
```

Kubernetes needs no relabel step (fsGroup/MCS handles it): `kubectl apply -f container/sandbox-pod.yaml`.

## 6. Memory service (Hindsight) — *unverified here (no cluster reachable)*

```bash
kubectl apply -f k8s/hindsight.yaml                       # namespace sci-pipeline, service hindsight-service:8888
kubectl -n sci-pipeline rollout status deploy/hindsight-server
kubectl -n sci-pipeline get svc hindsight-service -o jsonpath='{.spec.ports[0].port}'   # 8888
```

Env contract used by the code (`src/pipeline/hindsight.py`) — one canonical set:

| Variable | Meaning | Default |
|---|---|---|
| `HINDSIGHT_URL` | base URL | `http://127.0.0.1:8888` (in-cluster: `http://hindsight-service.sci-pipeline:8888`) |
| `HINDSIGHT_API_KEY` | bearer token | — (Podman/K8s secret key `hindsight_api_key`) |
| `HINDSIGHT_BANK_ID` | memory bank | `sci-pipeline` |

Secrets (canonical names; never commit them):

```bash
printf '%s' "$(gh auth token)" | podman secret create github_token -
printf '%s' "$HINDSIGHT_API_KEY" | podman secret create hindsight_api_key -
printf '%s' "$LLM_API_KEY"        | podman secret create llm_api_key -

kubectl -n sci-pipeline create secret generic sci-pipeline-secrets \
  --from-literal=HINDSIGHT_API_KEY="$HINDSIGHT_API_KEY" \
  --from-literal=GITHUB_TOKEN="$(gh auth token)" \
  --from-literal=LLM_API_KEY="$LLM_API_KEY"
```

> The client's REST paths (`ENDPOINT_PATHS` in `src/pipeline/hindsight.py`) are the
> working assumption and **still need verification against your Hindsight build** —
> record + recall one `negative_constraint` and confirm before relying on memory.

## 7. OpenCode, plugins and MCP

`opencode.json` (repo root) already registers the gate-guard plugin and both MCP
servers with env-var secrets only:

```bash
bun install                                    # @opencode-ai/plugin, typescript, @types/node
bunx tsc --noEmit -p tsconfig.json             # gate-guard compiles
bun test ./tests/plugins/gate_guard.test.ts    # 4 pass / 17 assertions
```

MCP endpoints come from env: `HINDSIGHT_MCP_URL` (e.g. `http://127.0.0.1:30888/mcp`
if you expose Hindsight via NodePort), `HINDSIGHT_API_KEY`, `GITHUB_TOKEN`.
A GitHub MCP server additionally needs Node/npm on the host (`npx -y
@modelcontextprotocol/server-github`).

## 8. Run the pipeline (lab mode, no LLM credentials needed)

```bash
# Phase 2+3 only: deterministic, offline, schema-validated artifacts
.venv/bin/python -m src.pipeline.run_pipeline --plan-only --brief-json lab_brief.json --query "..."
# emits research_brief.json, workflow.yaml, specs/<task_id>/{spec.md,gate_contract.json}
# and red-phase gate suites under tests/gates/
```

Full dispatch (Phase 4, needs the sandbox image, and LLM credentials for the
implement phase — tracked in issue #43):

```bash
.venv/bin/python -m src.pipeline.run_pipeline --query "<research problem>" [--max-retries 3] [--open-pr]
```

## 9. Local verification checklist

```bash
podman info --format '{{.Host.Security.Rootless}}'                                    # true
bash scripts/gates/verify_task.sh task-01-solver && echo "gates: OK"                 # exit 0
.venv/bin/python -m pytest tests/ -q                                                  # green
./scripts/sandbox/run_worktree_sandbox.sh task-01-solver ../worktrees/task-01-solver verify  # exit 0, offline
```

## 10. Gotchas seen on a real machine

- **SELinux**: `podman kube play` needs `chcon -R -t container_file_t -l s0` on
  hostPath volumes; the scripted path (`run_worktree_sandbox.sh`) mounts with `:Z`
  and needs nothing extra.
- **`pyyaml`** must be in the sandbox image or `mypy src/` fails inside the container.
- **No Node/npm** on the host: use `bun` for TypeScript checks (`bunx tsc`, `bun test`).
- **Not a git repo / no `origin` / missing commit identity** → dispatch fails fast
  with `DispatchPreconditionError` (by design; set them up first).
- **`DOCKER_HOST`** is preset to a `podman-machine` socket on some setups; the real
  rootless socket is `unix://$XDG_RUNTIME_DIR/podman/podman.sock`.
- **Red-phase gate PRs** are intentionally red; see `docs/04_Deterministic_Gates_and_Test_Harness.md`
  §5 for the amendment procedure before touching `tests/gates/**` or `specs/**`.