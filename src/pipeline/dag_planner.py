"""Pydantic-validated DAG Planner & GitHub Issue Compiler (Phase 2.2).

Compiles a verified ``ResearchBrief`` into an acyclic ``workflow.yaml`` DAG and
optionally emits linked GitHub Issues via the ``gh`` CLI.

Decomposition itself lives in :mod:`src.pipeline.task_decomposer`: every
methodology step, verified equation and dataset schema of the brief becomes at
least one task, so the research output is fully represented as dispatchable work
instead of the fixed two-node template this module used to emit.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import yaml

from src.pipeline.schemas import ResearchBrief, WorkflowDAG
from src.pipeline.task_decomposer import DecompositionError, decompose_research_brief

__all__ = [
    "DecompositionError",
    "compile_workflow_dag",
    "create_github_issues",
    "write_workflow_yaml",
]


def compile_workflow_dag(brief: ResearchBrief, *, brief_slug: str | None = None) -> WorkflowDAG:
    """Transform a ResearchBrief into an acyclic task DAG with deterministic gates.

    Deterministic (same brief -> same DAG) and fail-closed: a brief whose research
    output cannot be fully represented as tasks raises :class:`DecompositionError`
    rather than emitting a DAG that silently drops methodology steps, verified
    equations or dataset schemas.
    """
    return decompose_research_brief(brief, brief_slug=brief_slug)


def write_workflow_yaml(dag: WorkflowDAG, output_path: Path) -> Path:
    """Serialize a validated WorkflowDAG to YAML for Archon dispatch."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = dag.model_dump(mode="json")
    output_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    return output_path


def create_github_issues(dag: WorkflowDAG, dry_run: bool = True) -> list[str]:
    """Create linked GitHub Issues for each DAG node using ``gh issue create``.

    Issue bodies carry the task's research provenance (which methodology step /
    verified equation / dataset schema it implements) so the implementing agent
    can trace the work back to the research brief.
    """
    created: list[str] = []
    for task in dag.tasks:
        deps = ", ".join(task.depends_on) if task.depends_on else "None"
        provenance = ", ".join(f"`{entry}`" for entry in task.derived_from) or "not declared"
        body = (
            f"### Workflow: `{dag.workflow_name}` (Brief: `{dag.brief_id}`)\n\n"
            f"**Depends On:** {deps}\n"
            f"**Research Provenance:** {provenance}\n"
            f"**Target Files (exclusive ownership):** `{', '.join(task.target_files)}`\n"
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
    brief_file = Path("research_brief.json")
    brief = ResearchBrief.model_validate_json(brief_file.read_text(encoding="utf-8"))
    dag = compile_workflow_dag(brief)
    out = write_workflow_yaml(dag, Path("workflow.yaml"))
    print(f"Decomposed {len(brief.methodology_steps)} steps into {len(dag.tasks)} tasks -> {out}")
