"""Phase 3 Spec & Gate Compiler for the Scientific Coding Pipeline.

Transforms a validated :class:`~src.pipeline.schemas.WorkflowDAG` and
:class:`~src.pipeline.schemas.ResearchBrief` into per-task deterministic gate
contracts (``specs/<task_id>/gate_contract.json``) and human/agent-readable
specification files (``specs/<task_id>/spec.md``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

from src.pipeline.gate_authoring import author_gate_tests, verify_mapping
from src.pipeline.gate_integrity import FORBIDDEN_IMPORT_ROOTS
from src.pipeline.schemas import ResearchBrief, WorkflowDAG, WorkflowTaskNode


class GateContract(BaseModel):
    """Machine-readable deterministic verification contract for a single DAG task."""

    task_id: str
    title: str
    target_module: str
    test_file: str
    numerical_tolerances: dict[str, dict[str, Any]] = Field(
        default_factory=dict,
        description="Tolerance entries; each may carry a nested 'invariant' object",
    )
    dataframe_contracts: dict[str, dict[str, str]] = Field(default_factory=dict)
    required_symbols: list[str] = Field(default_factory=list)
    forbidden_imports: list[str] = Field(default_factory=lambda: sorted(FORBIDDEN_IMPORT_ROOTS))
    max_runtime_seconds: int = Field(default=60, ge=1, le=600)


def _equation_symbols(task: WorkflowTaskNode) -> set[str]:
    """Equation symbols a task claims in its research provenance."""
    return {
        entry.removeprefix("equation:")
        for entry in task.derived_from
        if entry.startswith("equation:")
    }


def _dataset_symbols(task: WorkflowTaskNode) -> set[str]:
    """Dataset names a task claims in its research provenance."""
    return {
        entry.removeprefix("dataset:")
        for entry in task.derived_from
        if entry.startswith("dataset:")
    }


def _ancestor_dataset_names(workflow: WorkflowDAG, task: WorkflowTaskNode) -> set[str]:
    """Datasets a task consumes: its own plus those owned by its ancestors.

    A step that builds on an upstream dataset contract must still be verified
    against that contract, so upstream ``dataframe_contracts`` remain in scope
    while upstream *equations* stay out of it (they are implemented by their own
    tasks and gated there).
    """
    by_id = {t.task_id: t for t in workflow.tasks}
    seen: set[str] = set()
    stack = list(task.depends_on)
    inherited: set[str] = set()
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        ancestor = by_id.get(current)
        if ancestor is None:
            continue
        inherited |= _dataset_symbols(ancestor)
        stack.extend(ancestor.depends_on)
    return inherited


def compile_task_artifacts(
    workflow: WorkflowDAG,
    brief: ResearchBrief,
    specs_root: Path = Path("specs"),
    gates_root: Path = Path("tests/gates"),
    author_gates: bool = True,
    overwrite_gates: bool = False,
) -> list[GateContract]:
    """Emit ``spec.md`` and ``gate_contract.json`` for every task in the DAG.

    Each contract is scoped to the research output the task owns: the equations it
    implements (``derived_from`` markers) and the dataset schemas it consumes (its
    own plus its ancestors'). A task that declares no provenance at all (a
    hand-authored DAG node) inherits the full brief contract, which keeps
    hand-built DAGs and the legacy task-01-solver artifacts behaving exactly as
    before. When ``author_gates`` is true (Phase 3.2), a deterministic red-phase
    gate suite is written to ``tests/gates/test_<task_id>.py`` unless that file
    already exists (``overwrite_gates`` must be set to intentionally regenerate).
    """
    specs_root.mkdir(parents=True, exist_ok=True)
    gates_root.mkdir(parents=True, exist_ok=True)

    tolerance_map: dict[str, dict[str, Any]] = {
        eq.symbol: {
            "equation": eq.expression_plaintext,
            "rtol": eq.tolerance_rel,
            "atol": eq.tolerance_abs,
            "domain_constraints": "See spec.md",
            "invariant": eq.invariant.model_dump() if eq.invariant else {},
        }
        for eq in brief.equations
    }
    schema_map: dict[str, dict[str, str]] = {
        ds.dataset_name: dict(ds.columns) for ds in brief.dataset_schemas
    }

    contracts: list[GateContract] = []

    for task in workflow.tasks:
        task_dir = specs_root / task.task_id
        task_dir.mkdir(parents=True, exist_ok=True)

        target_module = task.target_files[0] if task.target_files else "src/unknown.py"
        test_file = (
            task.gate_files[0]
            if task.gate_files
            else str(gates_root / f"test_{task.task_id.replace('-', '_')}.py")
        )

        if task.derived_from:
            # Scoped to the research output this task owns/implements.
            owned_equations = _equation_symbols(task)
            task_tolerances = {
                symbol: details
                for symbol, details in tolerance_map.items()
                if symbol in owned_equations
            }
            consumed_datasets = _dataset_symbols(task) | _ancestor_dataset_names(workflow, task)
            task_datasets = {
                name: columns for name, columns in schema_map.items() if name in consumed_datasets
            }
        else:
            # Hand-authored node without declared provenance: full brief contract.
            task_tolerances = tolerance_map
            task_datasets = schema_map

        contract = GateContract(
            task_id=task.task_id,
            title=task.title,
            target_module=target_module,
            test_file=test_file,
            numerical_tolerances=task_tolerances,
            dataframe_contracts=task_datasets,
            required_symbols=task.required_symbols,
        )
        contracts.append(contract)

        contract_path = task_dir / "gate_contract.json"
        contract_path.write_text(
            json.dumps(contract.model_dump(), indent=2) + "\n", encoding="utf-8"
        )

        spec_md = _render_spec_markdown(task=task, contract=contract, brief=brief)
        (task_dir / "spec.md").write_text(spec_md, encoding="utf-8")

        if author_gates:
            declared = Path(task.gate_files[0]) if task.gate_files else None
            gate_path = (
                gates_root / declared.name
                if declared is not None
                else gates_root / f"test_{task.task_id.replace('-', '_')}.py"
            )
            if gate_path.exists() and not overwrite_gates:
                existing = gate_path.read_text(encoding="utf-8")
                unmapped = verify_mapping(task, contract.model_dump(), existing)
                if unmapped:
                    raise ValueError(
                        f"Existing gate for {task.task_id} has unmapped contract "
                        f"entries: {unmapped}. Re-author deliberately "
                        "(PIPELINE_PHASE=GATE_AUTHORING, overwrite_gates=True)."
                    )
            else:
                author_gate_tests(task=task, contract=contract.model_dump(), gates_root=gates_root)

    return contracts


def _render_spec_markdown(
    task: WorkflowTaskNode, contract: GateContract, brief: ResearchBrief
) -> str:
    """Render a deterministic Markdown specification for OpenCode implementation."""
    lines = [
        f"# Task Specification: {task.title} (`{task.task_id}`)",
        "",
        f"- **Target Module:** `{contract.target_module}`",
        f"- **Gate Test Suite:** `{contract.test_file}`",
        f"- **Max Gate Runtime:** `{contract.max_runtime_seconds}s`",
        "",
        "## Research Provenance",
    ]
    if task.derived_from:
        for entry in task.derived_from:
            if entry.startswith("methodology_step["):
                index = entry.removeprefix("methodology_step[").removesuffix("]")
                lines.append(f"- Methodology step {index} of the research brief")
            elif entry.startswith("equation:"):
                symbol = entry.removeprefix("equation:")
                lines.append(f"- Verified equation `{symbol}` (see tolerances below)")
            elif entry.startswith("dataset:"):
                name = entry.removeprefix("dataset:")
                lines.append(f"- Dataset schema `{name}` (see contracts below)")
            else:
                lines.append(f"- {entry}")
    else:
        lines.append("- Not declared: this task was hand-authored, not decomposed from the brief.")
    lines.extend(
        ["", "## Objective", task.description, "", "## Mathematical Invariants & Tolerances"]
    )
    if contract.numerical_tolerances:
        for inv_id, details in contract.numerical_tolerances.items():
            lines.append(
                f"- **{inv_id}**: `{details['equation']}` "
                f"(rtol={details['rtol']}, atol={details['atol']}; "
                f"domain: {details['domain_constraints']})"
            )
    else:
        lines.append("- None specified for this task.")

    lines.extend(["", "## Dataset Schema Contracts (Pandera)"])
    if contract.dataframe_contracts:
        for ds_name, cols in contract.dataframe_contracts.items():
            col_str = ", ".join(f"`{k}: {v}`" for k, v in cols.items())
            lines.append(f"- **{ds_name}**: {col_str}")
    else:
        lines.append("- None specified for this task.")

    if brief.negative_constraints:
        lines.extend(["", "## Prior Failure Constraints (Hindsight)"])
        for nc in brief.negative_constraints:
            lines.append(f"- {nc}")

    lines.extend(["", "## Required Symbols"])
    if contract.required_symbols:
        for symbol in contract.required_symbols:
            lines.append(f"- `{symbol}`")
    else:
        lines.append(
            "- None fixed by decomposition: symbol names, signatures and dtypes are a "
            "spec-authoring decision. Declare this module's public symbols in this spec "
            "(and in the gate contract) before implementing."
        )

    lines.extend(
        [
            "",
            "## Phase Isolation Rules",
            "- Do **not** modify any files under `tests/gates/**` or `specs/**`.",
            "- All implementation code must reside inside `src/` and pass `ruff`, `mypy`, and `pytest`.",
        ]
    )
    return "\n".join(lines) + "\n"


def load_and_compile(
    workflow_path: Path = Path("workflow.yaml"),
    brief_path: Path = Path("research_brief.json"),
) -> list[GateContract]:
    """Load ``workflow.yaml`` and ``research_brief.json`` from disk and emit specs."""
    wf_raw = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
    workflow = WorkflowDAG.model_validate(wf_raw)
    brief = ResearchBrief.model_validate_json(brief_path.read_text(encoding="utf-8"))
    return compile_task_artifacts(workflow=workflow, brief=brief)
