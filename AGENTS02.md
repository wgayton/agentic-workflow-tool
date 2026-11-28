# AGENTS02.md — Research & Scientific Coding Agentic Pipeline (legacy)

> **Superseded by [AGENTS.md](AGENTS.md).** Kept for history — do not edit. `AGENTS.md` plus
> [`docs/06_Project_Plan_and_Acceptance_Criteria.md`](docs/06_Project_Plan_and_Acceptance_Criteria.md) are the
> current sources of truth.


> This file orients any agent (human or AI) contributing to this project. Read it before writing code.

---

## 1. Project Goal

The **Research & Scientific Coding Agentic Pipeline** automates the end-to-end implementation-to-verification loop for scientific computing tasks. Given a research problem, it:

1. **Researches & plans** (Phase 2): LangGraph research node → `research_brief.json` → DAG planner → `workflow.yaml`.
2. **Compiles specs & gates** (Phase 3): Per-task `spec.md` + machine-readable `gate_contract.json` (tolerances, DataFrame schema contracts, required symbols, forbidden imports, max runtime).
3. **Executes in isolation** (Phase 4): Each task runs in a rootless Podman Git worktree sandbox with `tests/gates/` and `specs/` mounted read-only (`:ro,Z`). Deterministic gates (`ruff`, `mypy`, `pytest`/`Pandera`/`Hypothesis`) run offline (`--network=none` in verify mode).
4. **Diagnoses & retries** (bounded, max 3 attempts): A Failure Diagnostician classifies failures (lint, static type, schema, numerical invariant, forbidden import, gate tampering, timeout), logs `negative_constraint` entries to a Hindsight memory bank (`bank_id: sci-pipeline`), and retries inside the worktree sandbox.

**The first concrete task** (`task-01-solver`) is to implement a **mass-conserving ODE stepper** in `src/models/ode_stepper.py`.

---

## 2. Immediate Task: `task-01-solver` — Mass-Conserving ODE Stepper

### Target
Create `src/models/ode_stepper.py` exporting two symbols:

- `step_conserving_ode(y, dt)` — one deterministic integration step
- `integrate_trajectory(y0, dt, steps)` — returns a validated trajectory `pd.DataFrame`

### Requirements (from `specs/task_spec.md` and `specs/gate_contract.json`)

| Invariant | Detail |
|---|---|
| **INV-001** | `sum(y_next) == sum(y_prev)` with `rtol=1e-10`, `atol=1e-12`; domain `y >= 0`, `dt > 0` |
| **DataFrame contract** | `time: float64`, `state_a: float64`, `state_b: float64`, `total_mass: float64` (Pandera `TrajectorySchema`, strict, no coerce) |
| **Forbidden imports** | `subprocess`, `os.system`, `requests`, `urllib` |
| **Max gate runtime** | 60s |
| **Phase isolation** | Do **not** modify anything under `tests/gates/**` or `specs/**`. All implementation in `src/`. Must pass `ruff`, `mypy`, `pytest`. |

### Gate test: `tests/gates/test_scientific_gates.py`

The gate suite (read-only, do not modify) checks:

1. `specs/gate_contract.json` exists and the target module exports both required symbols.
2. No forbidden imports in `src/models/ode_stepper.py` (AST scan).
3. Hypothesis property-based test: mass conservation + positivity (`y_next >= -1e-15`, finite, shape preserved) across random `y0_a, y0_b ∈ [0, 1e4]`, `dt ∈ [1e-5, 1.0]`.
4. Pandera schema validation of `integrate_trajectory(y0=[1.0, 2.0], dt=0.01, steps=10)` output, plus `total_mass == state_a + state_b` within tolerance.

**Status: GREEN.** `src/models/ode_stepper.py` is implemented and the four gate tests pass. The pipeline modules in `src/pipeline/` were also repaired (syntax + import/symbol mismatches) and now import and type-check cleanly.

### Suggested implementation approach

A simple, deterministic, mass-conserving scheme that satisfies INV-001:

```python
def step_conserving_ode(y, dt):
    # y: array-like of shape (2,), non-negative
    # Return y_next with sum(y_next) == sum(y_prev) within tolerance
    # Simple explicit Euler with renormalization to enforce exact mass conservation:
    #   y_raw = y + dt * f(y)
    #   y_next = y_raw * (sum(y) / sum(y_raw))   # if sum(y_raw) > 0
    # Clip small negatives to 0 then renormalize again to preserve mass.
```

Key implementation notes:

- Use `numpy` (available in the sandbox image) for vectorized ops.
- Ensure `y_next` is non-negative (clip tiny floating-point negatives to `0.0`, then renormalize so mass is exactly preserved).
- `integrate_trajectory` should loop `steps` times, recording `time`, `state_a`, `state_b`, and `total_mass = state_a + state_b` at each step, returning a `pd.DataFrame` with `float64` columns.
- Add type annotations (`numpy.typing.NDArray[np.float64]`, `pd.DataFrame`) — `mypy` runs on `src/`.
- Keep runtime well under 60s (50 Hypothesis examples × 10-step trajectory).

---

## 3. Repository Structure

```
agentic_workflow_tool/
├── AGENTS.md                          <- this file
├── 01_Implementation_Roadmap_and_WBS.md      (converted from .docx)
├── 02_Schemas_and_Contracts_Spec.md          (converted from .docx)
├── 03_Agentic_Task_Prompts_Catalog.md        (converted from .docx)
├── 04_Deterministic_Gates_and_Test_Harness.md (converted from .docx)
├── Research & Scientific Coding Agentic Pipeline Architecture.md
├── specs/
│   ├── task_spec.md                 <- task-01-solver spec (read-only)
│   └── gate_contract.json           <- task-01-solver gate contract (read-only)
├── tests/
│   └── gates/
│       └── test_scientific_gates.py <- RED-phase gate tests (read-only)
├── src/
│   ├── pipeline/
│   │   ├── __init__.py?
│   │   ├── run_pipeline.py          <- Phase 2-4 CLI orchestrator (BROKEN imports — see §6)
│   │   ├── dag_planner.py           <- Phase 2.2 DAG planner + GitHub issue compiler
│   │   ├── gate_compiler.py         <- Phase 3 spec/gate compiler (SYNTAX ERROR — see §6)
│   │   ├── failure_diagnostician.py <- Phase 4 bounded retry + Hindsight logger (BROKEN imports)
│   │   ├── research_node.py         <- Phase 2.1 LangGraph research synthesis
│   │   ├── worktree_dispatcher.py   <- Phase 4 Podman worktree dispatcher (wrong sandbox path)
│   │   └── schemas.py               <- Pydantic v2 schemas (ResearchBrief, WorkflowDAG, etc.)
│   └── models/
│       └── ode_stepper.py           <- TODO: implement (does not exist yet)
├── docs/
│   ├── INSTALL_GUIDE.md             <- local lab setup (Podman, k3s/kind, Hindsight)
│   └── SANDBOX_README.md            <- Podman sandbox architecture & quick-start
├── scripts/
│   ├── repo_bootstrap/
│   │   └── bootstrap_local_lab.sh   <- host bootstrap (creates src/__init__.py etc.)
│   └── sandbox/
│       └── run_worktree_sandbox.sh  <- rootless Podman launcher (verify | implement)
├── container/
│   ├── Containerfile.agent          <- sandbox image (Python 3.11 + scientific stack + OpenCode)
│   └── sandbox-pod.yaml             <- unified OCI pod manifest (Podman play kube / K8s)
├── k8s/
│   └── hindsight.yaml               <- Hindsight memory service deployment
└── .opencode/
    └── plugins/                     <- OpenCode plugins (gate-guard.ts expected)
```

### Read-only rules (enforced by pipeline)

- **Never modify** `tests/gates/**` or `specs/**`. The sandbox mounts them `:ro,Z` and the worktree dispatcher asserts zero git changes there.
- All implementation code goes under `src/`.
- Gate tests and contracts are the source of truth for numerical tolerances and DataFrame contracts.

---

## 4. How to Run & Test

### Immediate (task-01-solver)

From the repo root:

```bash
# 1. Create the package (missing)
mkdir -p src/models
touch src/__init__.py src/models/__init__.py

# 2. Implement src/models/ode_stepper.py (see §2)
#    Export: step_conserving_ode, integrate_trajectory

# 3. Run the gate suite
python -m pytest tests/gates/test_scientific_gates.py -v
```

Required Python packages (host or sandbox image): `numpy`, `pandas`, `pandera`, `hypothesis`, `pytest`, `pytest-timeout`.

### Full pipeline (Phases 2–4) — currently BROKEN

The pipeline CLI is `src/pipeline/run_pipeline.py` but it has multiple import/runtime bugs (see §6). Do not attempt to run the full pipeline until those are fixed.

```bash
# Intended usage (once fixed):
python src/pipeline/run_pipeline.py --query "<scientific research problem>"
```

### Sandbox (Phase 4)

```bash
# Build the sandbox image (requires rootless Podman)
podman build -t localhost/sci-agent-sandbox:latest -f container/Containerfile.agent .

# Run offline gate verification in a worktree
chmod +x scripts/sandbox/run_worktree_sandbox.sh
./scripts/sandbox/run_worktree_sandbox.sh <TASK_ID> <WORKTREE_PATH> verify
```

### Lint / type checks

```bash
ruff check src/
ruff format src/
mypy src/
```

---

## 5. Known Bugs & Issues to Fix (before full pipeline works)

These were found during evaluation and will prevent the automated pipeline (Phases 2–4) from running. Fix them in this order:

### Critical (syntax / import errors — pipeline cannot import)

| # | File | Problem | Fix |
|---|------|---------|-----|
| 1 | `src/pipeline/gate_compiler.py:94` | `SyntaxError`: unterminated string literal (`+ "` newline `"`) | Replace `+ "\n", encoding=...` properly |
| 2 | `src/pipeline/gate_compiler.py:17–22` | `ImportError`: imports `DatasetSchema`, `MathematicalInvariant`, `WorkflowPlan` which don't exist in `schemas.py` | Import the actual names (`DatasetSchemaSpec`, `WorkflowDAG`, `WorkflowTaskNode`) or add the missing classes |
| 3 | `src/pipeline/run_pipeline.py:17` | `ImportError`: imports `compile_dag` (actual: `compile_workflow_dag`) | Fix import name |
| 4 | `src/pipeline/run_pipeline.py:18` | `ImportError`: imports `execute_task_with_retry` (actual: `execute_with_retry`) | Fix import name |
| 5 | `src/pipeline/run_pipeline.py:21` | `ImportError`: imports `WorkflowPlan` (doesn't exist) | Remove or replace with `WorkflowDAG` |
| 6 | `src/pipeline/worktree_dispatcher.py:15` | `ImportError`: imports `DagTask`, `WorkflowPlan` (don't exist) | Remove or replace |
| 7 | `src/pipeline/failure_diagnostician.py:17–24` | `ImportError`: imports `DispatchConfig`, `SandboxExecutionError`, `WorktreePaths`, `dispatch_task_in_worktree` (none exist) | Remove/replace; only `WorktreeDispatcher` and `SandboxExecutionResult` exist |

### High (runtime / environment)

| # | Problem | Fix |
|---|---------|-----|
| 8 | Not a git repository (`git rev-parse` fails). `git worktree`, `git commit`, `git push` all fail. | `git init` the repo; configure remote for `push` if PRs are needed |
| 9 | `worktree_dispatcher.py:40` points to `scripts/agentic_workflow_tool/sandbox/run_worktree_sandbox.sh` but the actual file is `scripts/sandbox/run_worktree_sandbox.sh` | Correct the path |
| 10 | `src/models/` and `src/models/__init__.py` missing; `src/__init__.py` may be missing. Gate test imports `src.models.ode_stepper`. | Create `src/__init__.py`, `src/models/__init__.py`, and `src/models/ode_stepper.py` |

### Moderate

| # | Problem | Fix |
|---|---------|-----|
| 11 | `k8s/hindsight.yaml:50` references secret key `openai-api-key`; bootstrap creates `LLM_API_KEY`. Hindsight pod may fail to start. | Align the key name (add `optional: true` or fix the reference) |
| 12 | `failure_diagnostician.py:17` does `from urllib import request` — `urllib` is in the gate contract's `forbidden_imports` list. (Only scanned on target module today, but inconsistent.) | Consider replacing with `requests`-free HTTP or note the inconsistency |
| 13 | `sandbox-pod.yaml:109–120` uses relative `hostPath: ./worktree/...` — only works from a specific cwd. | Parameterize or document the required working directory |

---

## 6. Conventions & Rules

### Code style
- **Python 3.11+**, type annotations required (`mypy` runs on `src/`).
- `from __future__ import annotations` at top of modules (used throughout existing code).
- `ruff` for lint + formatting; `mypy` for static typing.
- No network/subprocess imports in target implementation modules (`subprocess`, `os.system`, `requests`, `urllib` are forbidden).

### Git / worktree
- This repo was **not** a git repo at last check. Initialize with `git init` before using worktree dispatch.
- All work happens in isolated Git worktrees under `../worktrees/<task_id>`.
- Branch naming: `agent/<task_id>`.
- Only `src/` changes are committed/pushed; `tests/gates/` and `specs/` must remain unmodified (`assert_gates_unmodified`).

### Hindsight memory
- Failure diagnoses are logged as `negative_constraint` entries to Hindsight (`bank_id: sci-pipeline`, default URL `http://127.0.0.1:8888`).
- The research node recalls prior negative constraints from Hindsight to avoid repeating failed approaches.

### Secrets
- Never store API keys in `.env` or source. Use Podman Secrets / Kubernetes Secrets (`github_token`, `llm_api_key`, `hindsight_api_key`).
- The sandbox separates secrets into an `mcp-sidecar` container; the agent runner gets zero direct secrets.

---

## 7. Contribution Checklist for a New Agent

1. **Read** `AGENTS.md`, `specs/task_spec.md`, `specs/gate_contract.json`, and `tests/gates/test_scientific_gates.py`.
2. **Verify** the repo is a git repo (`git status`). If not, run `git init`.
3. **Create** `src/__init__.py`, `src/models/__init__.py`, and `src/models/ode_stepper.py`.
4. **Implement** `step_conserving_ode` and `integrate_trajectory` per §2.
5. **Run** `ruff check src/`, `ruff format src/`, `mypy src/`, and `pytest tests/gates/test_scientific_gates.py -v`.
6. **Reach GREEN**: all gate tests pass without modifying `tests/gates/` or `specs/`.
7. **(Optional)** Fix the pipeline bugs in §6 so Phases 2–4 can run end-to-end.
8. **Do not** commit changes to `tests/gates/**` or `specs/**`.

---

## 8. Key Files at a Glance

| File | Purpose | Editable? |
|---|---|---|
| `specs/task_spec.md` | task-01-solver objective & invariants | No |
| `specs/gate_contract.json` | machine-readable gate contract | No |
| `tests/gates/test_scientific_gates.py` | RED-phase gate tests | No |
| `src/models/ode_stepper.py` | **TODO: implement** | Yes (create) |
| `src/pipeline/run_pipeline.py` | Phase 2–4 CLI (has import bugs) | Yes (fix) |
| `src/pipeline/gate_compiler.py` | Phase 3 spec/gate compiler (has syntax error) | Yes (fix) |
| `src/pipeline/schemas.py` | Pydantic v2 schemas | Yes |
| `container/Containerfile.agent` | sandbox image definition | Yes |
| `docs/INSTALL_GUIDE.md` | local lab setup | No (reference) |
| `docs/SANDBOX_README.md` | sandbox architecture | No (reference) |
