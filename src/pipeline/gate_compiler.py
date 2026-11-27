"""Phase 3 Spec & Gate Compiler for the Scientific Coding Pipeline.

Transforms a topological WorkflowPlan (workflow.yaml) and ResearchBrief into
per-task deterministic gate contracts (specs/<task_id>/gate_contract.json) and
human/agent-readable specification files (specs/<task_id>/spec.md).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

from src.pipeline.schemas import (
    DatasetSchema,
    MathematicalInvariant,
    ResearchBrief,
    WorkflowPlan,
)


class GateContract(BaseModel):
    """Machine-readable deterministic verification contract for a single DAG task."""

    task_id: str
    title: str
    target_module: str
    test_file: str
    numerical_tolerances: dict[str, dict[str, float | str]] = Field(default_factory=dict)
    dataframe_contracts: dict[str, dict[str, str]] = Field(default_factory=dict)
    required_symbols: list[str] = Field(default_factory=list)
    forbidden_imports: list[str] = Field(
        default_factory=lambda: ["subprocess", "os.system", "requests", "urllib"]
    )
    max_runtime_seconds: int = Field(default=60, ge=1, le=600)


def compile_task_artifacts(
    workflow: WorkflowPlan,
    brief: ResearchBrief,
    specs_root: Path = Path("specs"),
    gates_root: Path = Path("tests/gates"),
) -> list[GateContract]:
    """Emit spec.md and gate_contract.json for every task in workflow.yaml."""
    specs_root.mkdir(parents=True, exist_ok=True)
    gates_root.mkdir(parents=True, exist_ok=True)

    inv_by_id: dict[str, MathematicalInvariant] = {
        inv.invariant_id: inv for inv in brief.invariants
    }
    schema_by_name: dict[str, DatasetSchema] = {
        ds.dataset_name: ds for ds in brief.dataset_schemas
    }

    contracts: list[GateContract] = []

    for task in workflow.tasks:
        task_dir = specs_root / task.task_id
        task_dir.mkdir(parents=True, exist_ok=True)

        tolerances: dict[str, dict[str, float | str]] = {}
        for inv_id in task.invariant_ids:
            inv = inv_by_id.get(inv_id)
            if inv is not None:
                tolerances[inv_id] = {
                    "equation": inv.equation,
                    "rtol": inv.rtol,
                    "atol": inv.atol,
                    "domain_constraints": inv.domain_constraints,
                }

        df_contracts: dict[str, dict[str, str]] = {}
        for ds_name in task.schema_names:
            ds = schema_by_name.get(ds_name)
            if ds is not None:
                df_contracts[ds_name] = dict(ds.columns)

        test_filename = f"test_{task.task_id.replace('-', '_')}.py"
        contract = GateContract(
            task_id=task.task_id,
            title=task.title,
            target_module=task.target_module,
            test_file=str(gates_root / test_filename),
            numerical_tolerances=tolerances,
            dataframe_contracts=df_contracts,
        )
        contracts.append(contract)

        contract_path = task_dir / "gate_contract.json"
        contract_path.write_text(
            json.dumps(contract.model_dump(), indent=2) + "
", encoding="utf-8"
        )

        spec_md = _render_spec_markdown(task=task, contract=contract, brief=brief)
        (task_dir / "spec.md").write_text(spec_md, encoding="utf-8")

    return contracts


def _render_spec_markdown(
    task: Any, contract: GateContract, brief: ResearchBrief
) -> str:
    """Render a deterministic Markdown specification for OpenCode implementation."""
    lines = [
        f"# Task Specification: {task.title} (`{task.task_id}`)",
        "",
        f"- **Target Module:** `{task.target_module}`",
        f"- **Gate Test Suite:** `{contract.test_file}`",
        f"- **Max Gate Runtime:** `{contract.max_runtime_seconds}s`",
        "",
        "## Objective",
        task.description,
        "",
        "## Mathematical Invariants & Tolerances",
    ]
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

    lines.extend(
        [
            "",
            "## Phase Isolation Rules",
            "- Do **not** modify any files under `tests/gates/**` or `specs/**`.",
            "- All implementation code must reside inside `src/` and pass `ruff`, `mypy`, and `pytest`.",
        ]
    )
    return "
".join(lines) + "
"


def load_and_compile(
    workflow_path: Path = Path("workflow.yaml"),
    brief_path: Path = Path("research_brief.json"),
) -> list[GateContract]:
    """Load workflow.yaml and research_brief.json from disk and emit specs."""
    wf_raw = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
    workflow = WorkflowPlan.model_validate(wf_raw)
    brief = ResearchBrief.model_validate_json(brief_path.read_text(encoding="utf-8"))
    return compile_task_artifacts(workflow=workflow, brief=brief)
