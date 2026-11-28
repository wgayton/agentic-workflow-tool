"""Pydantic-validated DAG Planner & GitHub Issue Compiler (Phase 2.2).

Compiles a verified ``ResearchBrief`` into an acyclic ``workflow.yaml`` DAG and
optionally emits linked GitHub Issues via the ``gh`` CLI.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import yaml

from .schemas import GateRequirement, ResearchBrief, WorkflowDAG, WorkflowTaskNode


def compile_workflow_dag(brief: ResearchBrief) -> WorkflowDAG:
    """Transform a ResearchBrief into an acyclic task DAG with deterministic gates."""
    tasks: list[WorkflowTaskNode] = []

    # 1. Data schema & Pandera validation task
    if brief.dataset_schemas:
        tasks.append(
            WorkflowTaskNode(
                task_id="task-data-schema",
                title=f"[{brief.brief_id}] Implement Pandera dataset schemas",
                description=(
                    "Implement Pandera schemas and loaders for datasets: "
                    f"{', '.join(d.dataset_name for d in brief.dataset_schemas)}."
                ),
                depends_on=[],
                target_files=["src/data_contracts.py"],
                gate_files=["tests/gates/test_data_contracts.py"],
                gates=[
                    GateRequirement(
                        gate_type="pandera",
                        target_path="tests/gates/test_data_contracts.py",
                        description="Validate column dtypes, nullability, and physical invariants.",
                    ),
                    GateRequirement(
                        gate_type="mypy",
                        target_path="src/data_contracts.py",
                        description="Enforce strict static typing.",
                    ),
                ],
                required_symbols=["load_dataset"],
            )
        )

    # 2. Core numerical / scientific solver task
    solver_deps = ["task-data-schema"] if brief.dataset_schemas else []
    eq_list = ", ".join(eq.symbol for eq in brief.equations) or "core_algorithm"
    tasks.append(
        WorkflowTaskNode(
            task_id="task-core-solver",
            title=f"[{brief.brief_id}] Implement scientific solver ({eq_list})",
            description=(
                f"Implement methodology steps from {brief.brief_id}. "
                f"Must respect negative constraints: {brief.negative_constraints}"
            ),
            depends_on=solver_deps,
            target_files=["src/solver.py"],
            gate_files=["tests/gates/test_solver_invariants.py"],
            gates=[
                GateRequirement(
                    gate_type="pytest",
                    target_path="tests/gates/test_solver_invariants.py",
                    description="Verify analytical benchmarks and numerical tolerances.",
                ),
                GateRequirement(
                    gate_type="hypothesis",
                    target_path="tests/gates/test_solver_invariants.py",
                    description="Fuzz conservation laws and boundary stability.",
                ),
                GateRequirement(
                    gate_type="ruff",
                    target_path="src/solver.py",
                    description="Enforce Ruff lint and formatting rules.",
                ),
            ],
            required_symbols=["solve"],
        )
    )

    return WorkflowDAG(
        workflow_name=f"workflow-{brief.brief_id}",
        brief_id=brief.brief_id,
        tasks=tasks,
    )


def write_workflow_yaml(dag: WorkflowDAG, output_path: Path) -> Path:
    """Serialize a validated WorkflowDAG to YAML for Archon dispatch."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = dag.model_dump(mode="json")
    output_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    return output_path


def create_github_issues(dag: WorkflowDAG, dry_run: bool = True) -> list[str]:
    """Create linked GitHub Issues for each DAG node using ``gh issue create``."""
    created: list[str] = []
    for task in dag.tasks:
        deps = ", ".join(task.depends_on) if task.depends_on else "None"
        body = (
            f"### Workflow: `{dag.workflow_name}` (Brief: `{dag.brief_id}`)\n\n"
            f"**Depends On:** {deps}\n"
            f"**Target Files:** `{', '.join(task.target_files)}`\n"
            f"**Read-Only Gate Files:** `{', '.join(task.gate_files)}`\n\n"
            f"#### Description\n{task.description}\n"
        )
        cmd = [
            "gh",
            "issue",
            "create",
            "--title",
            task.title,
            "--body",
            body,
            "--label",
            "agent-task",
        ]
        if dry_run:
            created.append("DRY_RUN: " + " ".join(cmd[:6]))
        else:
            res = subprocess.run(cmd, check=True, capture_output=True, text=True)
            created.append(res.stdout.strip())
    return created


if __name__ == "__main__":
    brief_file = Path("specs/brief-001_research_brief.json")
    brief = ResearchBrief.model_validate_json(brief_file.read_text(encoding="utf-8"))
    dag = compile_workflow_dag(brief)
    out = write_workflow_yaml(dag, Path("specs/workflow.yaml"))
    print(f"Compiled {len(dag.tasks)} tasks into {out}")
