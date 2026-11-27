"""Phase 4 Worktree Dispatcher & Rootless Podman Sandbox Orchestrator.

Creates isolated Git worktrees per task in `workflow.yaml`, enforces Red-phase
verification prior to implementation, dispatches OpenCode inside a rootless
Podman sandbox with `:ro,Z` gate mounts, and runs deterministic verification.
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from src.pipeline.schemas import DagTask, WorkflowPlan


@dataclass(frozen=True)
class SandboxExecutionResult:
    """Structured outcome from a single Podman sandbox run."""

    task_id: str
    mode: str
    exit_code: int
    stdout: str
    stderr: str

    @property
    def passed(self) -> bool:
        return self.exit_code == 0


class WorktreeDispatcher:
    """Manages isolated Git worktrees and delegates execution to run_worktree_sandbox.sh."""

    def __init__(
        self,
        repo_root: Path = Path("."),
        worktrees_base: Path = Path("../worktrees"),
        sandbox_script: Path = Path("scripts/agentic_workflow_tool/sandbox/run_worktree_sandbox.sh"),
        base_branch: str = "main",
    ) -> None:
        self.repo_root = repo_root.resolve()
        self.worktrees_base = (self.repo_root / worktrees_base).resolve()
        self.sandbox_script = (self.repo_root / sandbox_script).resolve()
        self.base_branch = base_branch

    def prepare_worktree(self, task_id: str) -> Path:
        """Create or reset a clean Git worktree and branch for `task_id`."""
        self.worktrees_base.mkdir(parents=True, exist_ok=True)
        wt_path = self.worktrees_base / task_id
        branch_name = f"agent/{task_id}"

        if wt_path.exists():
            subprocess.run(
                ["git", "worktree", "remove", "--force", str(wt_path)],
                cwd=self.repo_root,
                check=False,
                capture_output=True,
            )
            if wt_path.exists():
                shutil.rmtree(wt_path)

        subprocess.run(
            ["git", "branch", "-D", branch_name],
            cwd=self.repo_root,
            check=False,
            capture_output=True,
        )

        subprocess.run(
            ["git", "worktree", "add", "-b", branch_name, str(wt_path), self.base_branch],
            cwd=self.repo_root,
            check=True,
            capture_output=True,
            text=True,
        )
        return wt_path

    def run_sandbox_mode(
        self,
        task_id: str,
        worktree_path: Path,
        mode: str,
        extra_prompt: str | None = None,
    ) -> SandboxExecutionResult:
        """Execute `implement` or `verify` mode inside a rootless Podman container."""
        if mode not in {"implement", "verify"}:
            raise ValueError(f"Unsupported sandbox mode: {mode}")

        cmd = ["bash", str(self.sandbox_script), task_id, str(worktree_path), mode]
        env = None
        if extra_prompt:
            import os

            env = os.environ.copy()
            env["TASK_DIAGNOSTIC_FEEDBACK"] = extra_prompt

        proc = subprocess.run(
            cmd,
            cwd=self.repo_root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        return SandboxExecutionResult(
            task_id=task_id,
            mode=mode,
            exit_code=proc.returncode,
            stdout=proc.stdout,
            stderr=proc.stderr,
        )

    def verify_red_phase(self, task: DagTask, worktree_path: Path) -> None:
        """Confirm that gate tests fail prior to implementation (Red-phase invariant)."""
        res = self.run_sandbox_mode(
            task_id=task.task_id,
            worktree_path=worktree_path,
            mode="verify",
        )
        if res.passed:
            raise RuntimeError(
                f"Red-phase violation for `{task.task_id}`: gate tests passed before "
                "implementation existed. Gate tests must fail initially."
            )

    def assert_gates_unmodified(self, worktree_path: Path) -> None:
        """Verify git diff shows zero changes in `tests/gates/` or `specs/`."""
        proc = subprocess.run(
            ["git", "status", "--porcelain", "--", "tests/gates", "specs"],
            cwd=worktree_path,
            capture_output=True,
            text=True,
            check=True,
        )
        if proc.stdout.strip():
            raise PermissionError(
                f"Gate immutability violation in {worktree_path}:
{proc.stdout.strip()}"
            )

    def open_pull_request(self, task: DagTask, worktree_path: Path) -> str:
        """Commit verified changes in the worktree and open a GitHub PR via `gh`."""
        self.assert_gates_unmodified(worktree_path)
        branch_name = f"agent/{task.task_id}"

        subprocess.run(["git", "add", "src/"], cwd=worktree_path, check=True)
        subprocess.run(
            [
                "git",
                "commit",
                "-m",
                f"feat({task.task_id}): {task.title}",
            ],
            cwd=worktree_path,
            check=True,
        )
        subprocess.run(
            ["git", "push", "-u", "origin", branch_name],
            cwd=worktree_path,
            check=True,
        )
        pr_proc = subprocess.run(
            [
                "gh",
                "pr",
                "create",
                "--base",
                self.base_branch,
                "--head",
                branch_name,
                "--title",
                f"[{task.task_id}] {task.title}",
                "--body",
                (
                    f"Automated scientific implementation for `{task.task_id}`.

"
                    "- Passed Red-phase gate verification
"
                    "- Verified in rootless Podman offline sandbox (`ruff`, `mypy`, `pytest`)
"
                    "- `tests/gates/` and `specs/` verified unmodified"
                ),
            ],
            cwd=worktree_path,
            capture_output=True,
            text=True,
            check=True,
        )
        return pr_proc.stdout.strip()

    def get_ready_tasks(
        self, workflow: WorkflowPlan, completed_task_ids: set[str]
    ) -> list[DagTask]:
        """Return DAG tasks whose upstream dependencies have all succeeded."""
        return [
            t
            for t in workflow.tasks
            if t.task_id not in completed_task_ids
            and set(t.depends_on).issubset(completed_task_ids)
        ]
