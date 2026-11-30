"""End-to-End Scientific Coding Pipeline CLI Runner.

Wires together:
- Phase 2: LangGraph Research Synthesis + Pydantic DAG Planner
- Phase 3: Deterministic Spec & Gate Compiler
- Phase 4: Worktree Dispatch + Rootless Podman Execution + Failure Diagnostician
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

from src.pipeline.dag_planner import compile_workflow_dag, create_github_issues
from src.pipeline.delegation import delegate_task
from src.pipeline.failure_diagnostician import execute_task_with_retry
from src.pipeline.gate_compiler import compile_task_artifacts
from src.pipeline.research_node import run_research_synthesis
from src.pipeline.schemas import ResearchBrief, WorkflowDAG
from src.pipeline.worktree_dispatcher import WorktreeDispatcher


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run the Research & Scientific Coding Agentic Pipeline."
    )
    parser.add_argument(
        "--query",
        required=True,
        help="Scientific research problem statement or paper/method query.",
    )
    parser.add_argument(
        "--max-retries",
        type=int,
        default=3,
        help="Maximum Failure Diagnostician retry attempts per DAG task (default: 3).",
    )
    parser.add_argument(
        "--create-issues",
        action="store_true",
        help="Create dependency-linked GitHub Issues for each DAG task.",
    )
    parser.add_argument(
        "--open-pr",
        action="store_true",
        help="Automatically open a GitHub PR when a task passes all Podman gates.",
    )
    parser.add_argument(
        "--plan-only",
        action="store_true",
        help="Stop after Phase 2 & 3 (research_brief.json, workflow.yaml, and specs/).",
    )
    parser.add_argument(
        "--no-gate-authoring",
        action="store_true",
        help="Do not generate red-phase gate tests for new tasks (Phase 3.2).",
    )
    parser.add_argument(
        "--delegate-roles",
        action="store_true",
        help=(
            "Phase 4: delegate each task through the implementer/reviewer role graph "
            "(LangGraph policy + OpenCode execution, independent read-only reviewer) "
            "instead of the serial prompt loop."
        ),
    )
    parser.add_argument(
        "--brief-json",
        help=(
            "Deterministic lab mode: read a ResearchBrief JSON file instead of "
            "calling the research LLM (still schema-validated, still fail-closed). "
            "For reproducible plan-only runs; never a source of 'research'."
        ),
    )
    args = parser.parse_args()

    # Phase 2: Research Synthesis -> research_brief.json -> workflow.yaml
    brief: ResearchBrief = run_research_synthesis(
        query=args.query,
        output_path=Path("research_brief.json"),
        brief_json=Path(args.brief_json) if args.brief_json else None,
    )
    workflow: WorkflowDAG = compile_workflow_dag(brief=brief)
    Path("workflow.yaml").write_text(
        yaml.safe_dump(workflow.model_dump(mode="json"), sort_keys=False),
        encoding="utf-8",
    )
    if args.create_issues:
        create_github_issues(workflow, dry_run=False)

    # Phase 3: Compile spec.md, gate_contract.json and red-phase gate suite per task
    compile_task_artifacts(
        workflow=workflow,
        brief=brief,
        author_gates=not args.no_gate_authoring,
    )

    if args.plan_only:
        print("Completed Phase 2 & 3 artifacts: research_brief.json, workflow.yaml, specs/")
        return 0

    # Phase 4: Topological Worktree Dispatch & Bounded Retry Loop
    dispatcher = WorktreeDispatcher()
    completed: set[str] = set()

    while len(completed) < len(workflow.tasks):
        ready = dispatcher.get_ready_tasks(workflow=workflow, completed_task_ids=completed)
        if not ready:
            print("Pipeline halted: unresolved DAG dependencies.", file=sys.stderr)
            return 1

        for task in ready:
            print(f"[Phase 4] Dispatching `{task.task_id}` into isolated Podman worktree...")
            if args.delegate_roles:
                outcome = delegate_task(
                    task=task,
                    dispatcher=dispatcher,
                    max_retries=args.max_retries,
                    constraints=list(brief.negative_constraints),
                    reporter=print,
                )
                if not outcome.passed:
                    print(
                        f"[FAILED] `{task.task_id}` -> {outcome.outcome}: {outcome.detail}",
                        file=sys.stderr,
                    )
                    return 1
                print(f"[PASSED] `{task.task_id}` verified with reviewer approval")
                completed.add(task.task_id)
                continue

            passed, wt_path, diagnoses = execute_task_with_retry(
                task=task,
                dispatcher=dispatcher,
                max_retries=args.max_retries,
                open_pr_on_success=args.open_pr,
            )
            if not passed:
                print(
                    f"[FAILED] `{task.task_id}` failed after {len(diagnoses)} attempts. "
                    f"Worktree preserved at: {wt_path}",
                    file=sys.stderr,
                )
                return 1

            print(f"[PASSED] `{task.task_id}` verified in {wt_path}")
            completed.add(task.task_id)

    print("All pipeline DAG tasks verified and completed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
