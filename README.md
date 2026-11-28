# Research & Scientific Coding Agentic Pipeline

An autonomous implementation-to-verification loop for scientific computing tasks. Given a research problem, the pipeline researches, plans, compiles deterministic specs & gates, executes each task in an isolated rootless Podman worktree sandbox, and diagnoses/retries failures against Hindsight memory.

[![GitHub repo](https://img.shields.io/badge/GitHub-wgayton/agentic--workflow--tool-blue?logo=github)](https://github.com/wgayton/agentic-workflow-tool)
[![GitHub Project](https://img.shields.io/badge/Project-Agentic%20Workflow%20Tool-gray?logo=github)](https://github.com/users/wgayton/projects/3)

---

## What It Does

The pipeline runs four phases for each scientific task:

| Phase | Purpose | Key Artifacts |
|-------|---------|---------------|
| **2 — Research & Plan** | LangGraph research node synthesizes literature/Hindsight constraints into a Pydantic-validated brief; DAG planner compiles an acyclic task graph. | `research_brief.json`, `workflow.yaml` |
| **3 — Specs & Gates** | Per-task machine-readable `gate_contract.json` (tolerances, DataFrame schema contracts, required symbols, forbidden imports, max runtime) and human-readable `spec.md`. | `specs/<task_id>/gate_contract.json`, `specs/<task_id>/spec.md` |
| **4 — Execute & Verify** | Each task runs in an isolated rootless Podman Git worktree sandbox with `tests/gates/` and `specs/` mounted read-only (`:ro,Z`). Gates (`ruff`, `mypy`, `pytest`/`Pandera`/`Hypothesis`) run offline (`--network=none`). | Worktrees under `../worktrees/<task_id>` |
| **Diagnose & Retry** | Bounded (max 3 attempts) failure loop: classifies failures (lint, static type, schema, numerical invariant, forbidden import, gate tampering, timeout), logs `negative_constraint` entries to Hindsight (`bank_id: sci-pipeline`), and retries inside the sandbox. | Hindsight memory bank |

---

## Immediate Task: `task-01-solver` — Mass-Conserving ODE Stepper (RED Phase)

The first concrete task is to implement a **mass-conserving ODE stepper** in `src/models/ode_stepper.py`.

### Target Module
`src/models/ode_stepper.py` — exports two symbols:
- `step_conserving_ode(y, dt)` — one deterministic integration step
- `integrate_trajectory(y0, dt, steps)` — returns a validated trajectory `pd.DataFrame`

### Requirements

| Constraint | Detail |
|------------|--------|
| **INV-001** | `sum(y_next) == sum(y_prev)` — `rtol=1e-10`, `atol=1e-12`; domain `y >= 0`, `dt > 0` |
| **DataFrame contract** | `time: float64`, `state_a: float64`, `state_b: float64`, `total_mass: float64` (Pandera `TrajectorySchema`, strict, no coerce) |
| **Forbidden imports** | `subprocess`, `os.system`, `requests`, `urllib` |
| **Max gate runtime** | 60s |
| **Phase isolation** | Do **not** modify anything under `tests/gates/**` or `specs/**`. All implementation in `src/`. Must pass `ruff`, `mypy`, `pytest`. |

### Gate Test
`tests/gates/test_scientific_gates.py` — read-only, checks:
1. Required symbols exist and `specs/gate_contract.json` is present.
2. No forbidden imports (AST scan).
3. Hypothesis property-based mass conservation + positivity across random inputs.
4. Pandera schema validation of the trajectory DataFrame.

**Status: GREEN** — `src/models/ode_stepper.py` is implemented and all four gate tests pass (`ruff`, `mypy`, `pytest`).

---

## Quick Start

### 1. Install and run the ODE stepper gates

From the repo root:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# Full deterministic one-shot gate (ruff + mypy + pytest)
bash scripts/gates/verify_task.sh task-01-solver
```

Required packages are declared in `pyproject.toml` (`numpy`, `pandas`, `pandera`, `hypothesis`, `pytest`, `pytest-timeout`, `ruff`, `mypy`, `pandas-stubs`).

### 1b. GitHub-native one-shot dispatch (free tier)

- The repo is **public**, so `ubuntu-latest` Actions minutes are free.
- `gate-verify.yml` runs `ruff` + `mypy` + `pytest` on every push/PR to `main`.
- `task-dispatch.yml` is a manual `workflow_dispatch` one-shot gate for a single task; it comments `gate:passed` / `gate:failed` on the linked issue and uploads the JUnit report.
- On a public repo, branch protection on `main` can require the `Gate Verification` check before merge.

### 2. Build and run the Podman sandbox

```bash
# Build the sandbox image
podman build -t localhost/sci-agent-sandbox:latest -f container/Containerfile.agent .

# Run offline gate verification in an isolated worktree
chmod +x scripts/sandbox/run_worktree_sandbox.sh
./scripts/sandbox/run_worktree_sandbox.sh task-01-solver ../worktrees/task-01-solver verify
```

### 3. Full pipeline (Phases 2–4)

> ⚠️ The pipeline CLI (`src/pipeline/run_pipeline.py`) has known import/syntax bugs that must be fixed before Phases 2–4 can run end-to-end. See AGENTS02.md §5 for the bug list.

```bash
python src/pipeline/run_pipeline.py --query "<scientific research problem>"
```

---

## Repository Structure

```
agentic-workflow-tool/
├── README.md                      # this file
├── AGENTS01.md                    # agent orientation (legacy)
├── AGENTS02.md                    # agent orientation (current, read before contributing)
├── specs/
│   ├── task_spec.md               # task-01-solver spec (read-only)
│   └── gate_contract.json         # task-01-solver gate contract (read-only)
├── tests/
│   └── gates/
│       └── test_scientific_gates.py   # RED-phase gate tests (read-only)
├── src/
│   ├── pipeline/
│   │   ├── run_pipeline.py        # Phase 2-4 CLI orchestrator
│   │   ├── dag_planner.py         # Phase 2.2 DAG planner
│   │   ├── gate_compiler.py       # Phase 3 spec/gate compiler
│   │   ├── failure_diagnostician.py   # Phase 4 retry + Hindsight logger
│   │   ├── research_node.py       # Phase 2.1 LangGraph research synthesis
│   │   ├── worktree_dispatcher.py # Phase 4 Podman worktree dispatcher
│   │   └── schemas.py             # Pydantic v2 schemas
│   └── models/
│       └── ode_stepper.py         # TODO: implement (task-01-solver)
├── container/
│   ├── Containerfile.agent        # Sandbox image (Python 3.11 + scientific stack)
│   └── sandbox-pod.yaml           # Unified OCI pod manifest (Podman / K8s)
├── k8s/
│   └── hindsight.yaml             # Hindsight memory service deployment
├── scripts/
│   ├── repo_bootstrap/
│   │   └── bootstrap_local_lab.sh # Host environment bootstrapper
│   └── sandbox/
│       └── run_worktree_sandbox.sh# Rootless Podman worktree launcher
├── docs/
│   ├── INSTALL_GUIDE.md           # Local lab setup (Podman, k3s/kind, Hindsight)
│   ├── SANDBOX_README.md          # Sandbox architecture & quick-start
│   ├── 01_Implementation_Roadmap_and_WBS.md
│   ├── 02_Schemas_and_Contracts_Spec.md
│   ├── 03_Agentic_Task_Prompts_Catalog.md
│   ├── 04_Deterministic_Gates_and_Test_Harness.md
│   └── Research & Scientific Coding Agentic Pipeline Architecture.md
├── .github/
│   └── workflows/gate-verify.yml  # CI gate verification workflow
├── .opencode/
│   └── plugins/gate-guard.ts      # OpenCode gate-guard plugin
└── .vscode/
    └── settings.json
```

### Read-Only Rules
- **Never modify** `tests/gates/**` or `specs/**`. The sandbox mounts them `:ro,Z`.
- All implementation code goes under `src/`.

---

## GitHub Project

Track tasks on the [Agentic Workflow Tool project board](https://github.com/users/wgayton/projects/3). Issue #1 tracks `task-01-solver` (mass-conserving ODE stepper).

---

## Contributing

See [AGENTS02.md](AGENTS02.md) for the full agent orientation, including:
- Known bugs in the orchestration pipeline (import errors, syntax errors, missing git init)
- Code style (Python 3.11+, type annotations, ruff, mypy)
- Git/worktree conventions
- Hindsight memory & secrets handling
- Step-by-step contribution checklist

---

## License

Private — wgayton