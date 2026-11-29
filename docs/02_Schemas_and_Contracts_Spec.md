# 02 — Schemas and Contracts Specification (GitHub-Integrated)

This specification defines the canonical data schemas, machine-readable acceptance contracts, Archon orchestration YAML, and GitHub Actions verification workflows used across the pipeline.
## 1. Pydantic Validation Models (schemas/pipeline.py)

These Pydantic v2 models enforce the deterministic plan gate in LangGraph before any GitHub Issues or Archon worktrees are dispatched.
from typing import List, Literal, Optional
from pydantic import BaseModel, Field, model_validator

class EquationSpec(BaseModel):
    name: str
    expression: str
    variables: dict[str, str]
    units: Optional[str] = None

class ResearchBrief(BaseModel):
    project_slug: str
    parent_issue_id: int
    objective_summary: str
    equations: List[EquationSpec]
    numerical_constraints: List[str]
    required_libraries: List[str]
    dataset_schema_notes: str
    citations: List[str]

class NumericalThreshold(BaseModel):
    metric_name: str
    operator: Literal["<", "<=", ">", ">=", "approx"]
    target_value: float
    rtol: float = 1e-5
    atol: float = 1e-8

class GateContract(BaseModel):
    task_id: str
    github_issue_id: int
    target_module: str
    target_function: str
    input_shapes: dict[str, List[int | str]]
    output_shapes: dict[str, List[int | str]]
    expected_dtypes: dict[str, str]
    forbid_nans: bool = True
    forbid_infs: bool = True
    thresholds: List[NumericalThreshold]
    max_runtime_seconds: float = Field(gt=0)

class WorkflowNode(BaseModel):
    id: str
    title: str
    depends_on: List[str] = Field(default_factory=list)
    spec_path: str
    gate_contract_path: str
    gate_test_path: str
    verify_cmd: str
    max_retries: int = Field(default=3, ge=1, le=5)

class OrchestrationPlan(BaseModel):
    project_slug: str
    parent_issue_id: int
    nodes: List[WorkflowNode]

    @model_validator(mode="after")
    def validate_dag(self) -> "OrchestrationPlan":
        node_ids = {n.id for n in self.nodes}
        for node in self.nodes:
            for dep in node.depends_on:
                if dep not in node_ids:
                    raise ValueError(f"Unknown dependency {dep} in {node.id}")
                if dep == node.id:
                    raise ValueError(f"Self-dependency detected in {node.id}")
        return self
## 2. Example Machine-Readable Gate Contract (specs/task_01/gate_contract.json)

{
  "task_id": "task_01_advection_solver",
  "github_issue_id": 12,
  "target_module": "src.solvers.advection",
  "target_function": "solve_1d_advection",
  "input_shapes": {"u0": ["N"], "x": ["N"]},
  "output_shapes": {"u_final": ["N"]},
  "expected_dtypes": {"u_final": "float64"},
  "forbid_nans": true,
  "forbid_infs": true,
  "thresholds": [
    {"metric_name": "l2_relative_error", "operator": "<", "target_value": 1e-4, "rtol": 1e-5, "atol": 1e-8},
    {"metric_name": "mass_conservation_drift", "operator": "<", "target_value": 1e-9, "rtol": 1e-9, "atol": 1e-12}
  ],
  "max_runtime_seconds": 5.0
}
## 3. Archon Gated Orchestration Template (workflow.yaml)

project: sci-pipeline
parent_issue: 10
worktree_root: .worktrees
memory_bank: sci-pipeline

phases:
  - name: gate_authoring
    env:
      PIPELINE_PHASE: GATE_AUTHORING
    harness: opencode
    prompt_template: prompts/gate_author.md
    pre_flight_gate:
      description: "Verify Red-Phase failure before implementation"
      cmd: "pytest {{gate_test_path}}"
      expect_exit_code: 1

  - name: implementation
    depends_on: [gate_authoring]
    env:
      PIPELINE_PHASE: IMPLEMENTATION
    harness: opencode
    prompt_template: prompts/implementer.md
    max_retries: 3
    exit_gate:
      cmd: "ruff check src/ tests/ && mypy src/ && pytest {{gate_test_path}} --junitxml=reports/{{task_id}}.xml"
      expect_exit_code: 0
    on_fail:
      run_diagnostician: true
      post_github_pr_comment: true
      retain_hindsight_tag: "negative_constraint"
    on_pass:
      create_or_update_pr: true
      add_github_labels: ["gate:passed"]
      retain_hindsight_tag: "verified_implementation"
## 4. Deterministic Task Decomposition (Phase 2.2)

`src/pipeline/task_decomposer.py` compiles a validated `ResearchBrief` into a `WorkflowDAG`
(`workflow.yaml`). It is deterministic and fail-closed: the same brief always yields the same DAG,
and a brief whose research output cannot be fully represented as tasks raises `DecompositionError`
instead of emitting a DAG that silently drops work.

**Decomposition rules** (in order):

1. One task per `dataset_schemas` entry — a dataset-contract task owning `src/data/<dataset>.py`.
2. One task per `methodology_steps` entry — owning `src/steps/<NN>_<slug>.py`, chained in the order
   the method states the steps, and additionally depending on every dataset-contract task whose
   dataset name the step text names.
3. Every `equations` entry is attached to the first step whose text names its symbol or expression;
   an equation no step names falls to the final step, so no verified equation is dropped.
4. When the DAG has more than one node, one integration task (`src/integration/<slug>.py`) depends
   on every other task.

**Provenance.** Each node records `derived_from` markers — `methodology_step[2]`,
`equation:INV-EXCHANGE`, `dataset:simulation_state` — which is what
`gate_compiler.compile_task_artifacts` uses to scope each `gate_contract.json` to the equations the
task implements and the dataset schemas it consumes (its own plus its ancestors'). A hand-authored
node with no `derived_from` markers inherits the full brief contract.

**Ownership.** `WorkflowDAG` rejects two tasks claiming the same `target_files` entry: disjoint
ownership is what lets tasks be dispatched and merged in parallel. The `src/` layout convention is
`src/data/<dataset>.py`, `src/steps/<NN>_<slug>.py`, `src/integration/<slug>.py`.

**Symbols are not invented here.** Decomposed tasks start with `required_symbols: []`; names,
signatures and dtypes are a spec-authoring decision recorded in `specs/<task_id>/spec.md` and the
gate contract before implementation.

**Dispatch precondition.** Generated `specs/<task_id>/` and `tests/gates/test_<task_id>.py` must be
committed to `main` (gate-amendment review) before Phase 4 dispatch; `WorktreeDispatcher` fails fast
with `WorktreeArtifactError` when a fresh worktree from `main` lacks them.

## 5. GitHub Actions Hard Merge Gate (.github/workflows/gate-verify.yml)

name: Deterministic Scientific Gate Verification

on:
  pull_request:
    branches: [main]

jobs:
  gate-verify:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.11"
      - name: Install dependencies
        run: |
          pip install -e ".[dev]"
      - name: Static Analysis & Type Gate
        run: |
          ruff check src/ tests/
          mypy src/
      - name: Deterministic Scientific Gate Suite
        run: |
          pytest tests/gates/ -v --junitxml=gate-report.xml
      - name: Upload Gate Report
        if: always()
        uses: actions/upload-artifact@v4
        with:
          name: gate-verification-report
          path: gate-report.xml
