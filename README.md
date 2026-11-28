# Research & Scientific Coding Agentic Pipeline

An autonomous implementation-to-verification loop for scientific computing tasks. Given a research
problem, the pipeline researches it, plans it into a validated task DAG, compiles deterministic
specs & gates, executes each task in an isolated rootless Podman worktree sandbox — with the tests
mounted **read-only** and run **offline** — and diagnoses/retries failures against Hindsight memory
until a required GitHub CI check proves the work is green.

<div align="center">

[![Gate Verification](https://github.com/wgayton/agentic-workflow-tool/actions/workflows/gate-verify.yml/badge.svg)](https://github.com/wgayton/agentic-workflow-tool/actions/workflows/gate-verify.yml)
[![Project board](https://img.shields.io/badge/Project-Agentic%20Workflow%20Tool-gray?logo=github)](https://github.com/users/wgayton/projects/3)
[![PRs welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](CONTRIBUTING.md)
![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)
![Podman rootless](https://img.shields.io/badge/podman-rootless-blueviolet?logo=podman)

</div>

> **Working on this repo?** Read [AGENTS.md](AGENTS.md) first — it is the orientation for any agent
> (AI or human). Then follow the plan in
> [`docs/06_Project_Plan_and_Acceptance_Criteria.md`](docs/06_Project_Plan_and_Acceptance_Criteria.md).

## Why

Scientific code fails in ways `git` can't see: a tolerance quietly loosened, a test weakened to
match the bug, a "fix" that only passes on the author's machine. This project makes correctness a
**deterministic, tamper-proof gate**:

- **tests are the spec** — every tolerance, dtype, shape, invariant and runtime ceiling is machine-checked
- **the implementer can't touch the tests** — read-only mounts + a lifecycle guard + CI immutability check
- **verification is offline and reproducible** — `--network=none`, seeded/property-based tests, no wall-clock flakiness
- **failures become memory** — `negative_constraint` entries prevent repeating the same mistake (bounded 3 retries)

## How it works

```
                  ┌──────────────────────────────────────────────────────────────┐
                  │  Phase 2 — Research & Plan                                   │
                  │ LangGraph research node ──▶ research_brief.json (Pydantic)   │
                  │  DAG planner (acyclic)    ──▶ workflow.yaml                   │
                  └───────────────┬──────────────────────────────────────────────┘
                                  ▼
                  ┌──────────────────────────────────────────────────────────────┐
                  │  Phase 3 — Specs & Gates                                     │
                  │  per task: spec.md + gate_contract.json                      │
                  │  RED-PHASE AUTHORING: tests must fail on unimplemented code  │
                  └───────────────┬──────────────────────────────────────────────┘
                                  ▼
                  ┌──────────────────────────────────────────────────────────────┐
                  │  Phase 4 — Execute & Verify (isolated Podman worktree)        │
                  │  tests/gates + specs ............ read-only (:ro,Z)          │
                  │  implement mode ...... allowlisted network, PIPELINE_PHASE   │
                  │  verify mode .......... --network=none                       │
                  │  ruff + mypy + pytest/Pandera/Hypothesis ......... offline    │
                  └───────────────┬──────────────────────────────────────────────┘
                                  ▼
                  PASS ──▶ PR ──▶ required check "Gate Verification" ──▶ merge
                  FAIL ──▶ classify ──▶ negative_constraint (Hindsight) ──▶ retry ≤3 ──▶ escalate
```

## Quick start

### Prerequisites

- `git`, [`gh`](https://cli.github.com/) (authenticated, `repo` + `project` scopes)
- **rootless Podman** (`podman info --format '{{.Host.Security.Rootless}}'` → `true`)
- Python 3.11+ (`uv` recommended), Node 20 LTS, `kubectl` (for Hindsight, optional for gates)
- Full setup: [`docs/INSTALL_GUIDE.md`](docs/INSTALL_GUIDE.md)

### 1. Run the gates (2 minutes)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# Deterministic one-shot verification of the first task (ruff + mypy + pytest, JUnit report to reports/)
bash scripts/gates/verify_task.sh task-01-solver

# …or explicitly:
ruff check src/ tests/ && mypy src/ && pytest tests/gates/ -v
```

Expected: exit `0`, junit report with `tests=4 failures=0`. Any non-zero exit means the task does
**not** meet its contract.

### 2. Run it inside the sandbox (offline, read-only tests)

```bash
podman build -t localhost/sci-agent-sandbox:latest -f container/Containerfile.agent .
./scripts/sandbox/run_worktree_sandbox.sh task-01-solver ../worktrees/task-01-solver verify
# usage: <TASK_ID> <WORKTREE_PATH> [implement|verify]
```

### 3. Deploy memory (optional for gates; required for the full loop)

```bash
kubectl apply -f k8s/hindsight.yaml
kubectl -n sci-pipeline rollout status deploy/hindsight-server
```

### 4. Run the whole pipeline

```bash
python -m src.pipeline.run_pipeline --query "<a scientific research problem>" \
    [--max-retries 3] [--create-issues] [--open-pr] [--plan-only]
```

`--plan-only` stops after Phase 2–3: `research_brief.json`, `workflow.yaml`, `specs/<task_id>/…`.

> ⚠️ Phases 2–4 are being rebuilt to the acceptance criteria in epic
> [#12](https://github.com/wgayton/agentic-workflow-tool/issues/12) /
> [`docs/06`](docs/06_Project_Plan_and_Acceptance_Criteria.md) — check the issue state before
> relying on the full loop. The **gate layer** (steps 1–2) is fully functional today.

## First task: `task-01-solver` — mass-conserving ODE stepper

`src/models/ode_stepper.py` exports `step_conserving_ode(y, dt)` and `integrate_trajectory(y0, dt, steps)`
returning a Pandera-validated `trajectory_output` DataFrame (`time`, `state_a`, `state_b`,
`total_mass`, all `float64`). **Status: GREEN** — see
[`specs/task_spec.md`](specs/task_spec.md), [`specs/gate_contract.json`](specs/gate_contract.json),
[`tests/gates/test_scientific_gates.py`](tests/gates/test_scientific_gates.py).

| Invariant | Contract |
|---|---|
| INV-001 mass conservation | `sum(y_next) == sum(y_prev)`, `rtol=1e-10`, `atol=1e-12` |
| Positivity / determinism | `y >= 0`, `dt > 0`, no NaN/Inf, exact reproducibility |
| DataFrame | strict Pandera schema, `total_mass == state_a + state_b` |
| Safety | forbidden imports: `subprocess`, `os.system`, `requests`, `urllib` |
| Budget | max gate runtime 60s |

## Documentation

| Doc | Contents |
|---|---|
| [AGENTS.md](AGENTS.md) | **start here** — orientation, rules, conventions for contributors/agents |
| [docs/06_Project_Plan_and_Acceptance_Criteria.md](docs/06_Project_Plan_and_Acceptance_Criteria.md) | every task for full functionality, with deterministic acceptance criteria |
| [docs/Research & Scientific Coding Agentic Pipeline Architecture.md](docs/Research%20&%20Scientific%20Coding%20Agentic%20Pipeline%20Architecture.md) | end-to-end architecture |
| [docs/01_Implementation_Roadmap_and_WBS.md](docs/01_Implementation_Roadmap_and_WBS.md) | roadmap & work breakdown (GitHub-centric) |
| [docs/02_Schemas_and_Contracts_Spec.md](docs/02_Schemas_and_Contracts_Spec.md) | schemas, contracts, workflow YAML, CI gate |
| [docs/03_Agentic_Task_Prompts_Catalog.md](docs/03_Agentic_Task_Prompts_Catalog.md) | standardized agent prompts |
| [docs/04_Deterministic_Gates_and_Test_Harness.md](docs/04_Deterministic_Gates_and_Test_Harness.md) | gate SOP (red-phase, immutability, escalation) |
| [docs/INSTALL_GUIDE.md](docs/INSTALL_GUIDE.md) · [docs/SANDBOX_README.md](docs/SANDBOX_README.md) | environment & sandbox setup |
| [05_Pipeline_Task_Tracker.xlsx](05_Pipeline_Task_Tracker.xlsx) | task tracker |

## Project status

- **Gates:** working — read-only, offline, deterministic, enforced in CI (`Gate Verification` is a
  required check on `main`).
- **Tracking:** [Project board](https://github.com/users/wgayton/projects/3) with fields
  *Pipeline Phase / Gate Status / Retry Count / Worktree Branch*; work is organized under epic
  [#12](https://github.com/wgayton/agentic-workflow-tool/issues/12).
- **Remaining:** red-phase gate authoring (#13), gate-guard registration (#14), AST hardening (#15),
  worktree ordering (#16), real research synthesis (#17), Hindsight backend (#18), sandbox-pod
  topology (#19), hygiene (#20–#21), and the two end-to-end proofs (#22–#23).

## Repository structure

```
├── AGENTS.md · README.md · AGENTS01.md · AGENTS02.md (legacy)
├── docs/                    # design set + plan + install/sandbox guides
├── specs/                   # READ-ONLY task contracts
├── tests/gates/             # READ-ONLY deterministic gates
├── src/
│   ├── models/ode_stepper.py            # task-01-solver implementation
│   └── pipeline/                        # research_node, dag_planner, gate_compiler,
│                                        # worktree_dispatcher, failure_diagnostician,
│                                        # run_pipeline, schemas
├── container/               # Containerfile.agent, sandbox-pod.yaml (podman play kube / kubectl)
├── k8s/hindsight.yaml       # memory service (namespace sci-pipeline)
├── scripts/                 # verify_task.sh · run_worktree_sandbox.sh · bootstrap_local_lab.sh
├── .github/workflows/       # gate-verify.yml (required) · task-dispatch.yml (one-shot)
├── .opencode/plugins/       # gate-guard.ts lifecycle hook
├── pyproject.toml · package.json · tsconfig.json · opencode.json*
└── 05_Pipeline_Task_Tracker.xlsx
```

## Contributing

1. Read [AGENTS.md](AGENTS.md) — especially the gate discipline and read-only rules.
2. Pick an issue from the board (epic [#12](https://github.com/wgayton/agentic-workflow-tool/issues/12)
   for remaining work); branch `agent/<task_id>` (implementation) or `docs/…` (docs).
3. Make the work pass its **deterministic acceptance criteria** (commands + pass conditions are in
   [`docs/06`](docs/06_Project_Plan_and_Acceptance_Criteria.md) and each issue).
4. Open a PR; `Gate Verification` must pass. Never modify `tests/gates/**` or `specs/**`.
5. Update the issue, board fields, and `05_Pipeline_Task_Tracker.xlsx` in the same PR.

House style: Python 3.11+, typed, `ruff` + `mypy` clean, no fabricated results, no secrets in the
repo, honest reports of what was and wasn't verified.

## Security notes

- Secrets live only in Podman/Kubernetes Secrets (`github_token`, `hindsight_api_key`, `llm_api_key`)
  and are injected into the `mcp-sidecar` container — the agent runner gets zero direct secrets.
- Verify mode runs with `--network=none`; `tests/gates/` and `specs/` are mounted read-only; the
  gate-guard lifecycle hook blocks writes to them during implementation, and CI rejects any PR that
  touches them.

## License

**Not yet licensed.** No `LICENSE` file exists yet. Until one is added, treat this repository as
private — `wgayton` — and consider adding an OSI-approved license (e.g., MIT) before wider reuse.
Note: the sandbox image bundles third-party components (Python scientific stack, Node/OpenCode)
under their own licenses, and the pipeline's design documents reference StepFun's Step-5-preview
model under its own (non-OSI) license.