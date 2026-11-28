"""Phase 4 Worktree Dispatcher & Rootless Podman Sandbox Orchestrator.

Creates isolated Git worktrees per task, enforces Red-phase verification prior
to implementation, dispatches OpenCode inside a rootless Podman sandbox with
``:ro,Z`` gate mounts, and runs deterministic verification.
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from src.pipeline.preflight import RedPhaseReport, classify_red_phase
from src.pipeline.schemas import WorkflowDAG, WorkflowTaskNode


class RedPhaseViolation(RuntimeError):
    """Raised when the pre-flight red-phase check fails or is vacuous."""

    def __init__(self, report: RedPhaseReport) -> None:
        super().__init__(f"Red-phase violation for `{report.task_id}`: {report.detail}")
        self.report = report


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
    """Manages isolated Git worktrees and delegates execution to the sandbox script."""

    def __init__(
        self,
        repo_root: Path = Path("."),
        worktrees_base: Path = Path("../worktrees"),
        sandbox_script: Path = Path("scripts/sandbox/run_worktree_sandbox.sh"),
        base_branch: str = "main",
    ) -> None:
        self.repo_root = repo_root.resolve()
        self.worktrees_base = (self.repo_root / worktrees_base).resolve()
        self.sandbox_script = (self.repo_root / sandbox_script).resolve()
        self.base_branch = base_branch

    def prepare_worktree(self, task_id: str) -> Path:
        """Create or reset a clean Git worktree and branch for ``task_id``."""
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
        """Execute ``implement`` or ``verify`` mode inside a rootless Podman container."""
        if mode not in {"gate_authoring", "implement", "verify"}:
            raise ValueError(f"Unsupported sandbox mode: {mode}")
        if not self.sandbox_script.exists():
            raise FileNotFoundError(f"Sandbox launcher not found: {self.sandbox_script}")

        import os

        cmd = ["bash", str(self.sandbox_script), task_id, str(worktree_path), mode]
        env = os.environ.copy()
        env["PIPELINE_PHASE"] = {"gate_authoring": "GATE_AUTHORING",
                                  "implement": "IMPLEMENTATION",
                                  "verify": "VERIFY"}[mode]
        if extra_prompt:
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

    def gate_file_for(self, task: WorkflowTaskNode, worktree_path: Path) -> Path:
        """Path of the task's gate suite inside the worktree."""
        for gate in task.gate_files:
            candidate = worktree_path / gate
            if candidate.exists():
                return candidate
        return worktree_path / (task.gate_files[0] if task.gate_files else "")

    def preflight_red_phase(
        self, task: WorkflowTaskNode, worktree_path: Path
    ) -> RedPhaseReport:
        """Classify the verify-mode run against the red-phase invariant."""
        gate_file = self.gate_file_for(task, worktree_path)
        res = self.run_sandbox_mode(
            task_id=task.task_id,
            worktree_path=worktree_path,
            mode="verify",
        )
        return classify_red_phase(
            task=task,
            exit_code=res.exit_code,
            stdout=res.stdout,
            stderr=res.stderr,
            gate_file_exists=gate_file.exists(),
        )

    def verify_red_phase(self, task: WorkflowTaskNode, worktree_path: Path) -> None:
        """Confirm gates fail *for the right reason* before implementation (Red phase)."""
        report = self.preflight_red_phase(task, worktree_path)
        if not report.is_correct_red:
            raise RedPhaseViolation(report)

    def assert_gates_unmodified(self, worktree_path: Path) -> None:
        """Verify git status shows zero changes in ``tests/gates/`` or ``specs/``."""
        proc = subprocess.run(
            ["git", "status", "--porcelain", "--", "tests/gates", "specs"],
            cwd=worktree_path,
            capture_output=True,
            text=True,
            check=True,
        )
        changed = [
            line
            for line in proc.stdout.splitlines()
            if "__pycache__" not in line and not line.rstrip().endswith(".pyc")
        ]
        if changed:
            raise PermissionError(
                f"Gate immutability violation in {worktree_path}:\n" + "\n".join(changed)
            )

    def open_pull_request(self, task: WorkflowTaskNode, worktree_path: Path) -> str:
        """Commit verified changes in the worktree and open a GitHub PR via ``gh``."""
        self.assert_gates_unmodified(worktree_path)
        branch_name = f"agent/{task.task_id}"

        subprocess.run(["git", "add", "src/"], cwd=worktree_path, check=True)
        subprocess.run(
            ["git", "commit", "-m", f"feat({task.task_id}): {task.title}"],
            cwd=worktree_path,
            check=True,
        )
        subprocess.run(
            ["git", "push", "-u", "origin", branch_name],
            cwd=worktree_path,
            check=True,
        )
        pr_body = (
            f"Automated scientific implementation for `{task.task_id}`.\n\n"
            "- Passed Red-phase gate verification\n"
            "- Verified in rootless Podman offline sandbox (`ruff`, `mypy`, `pytest`)\n"
            "- `tests/gates/` and `specs/` verified unmodified"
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
                pr_body,
            ],
            cwd=worktree_path,
            capture_output=True,
            text=True,
            check=True,
        )
        return pr_proc.stdout.strip()

    def get_ready_tasks(
        self, workflow: WorkflowDAG, completed_task_ids: set[str]
    ) -> list[WorkflowTaskNode]:
        """Return DAG tasks whose upstream dependencies have all succeeded."""
        return [
            t
            for t in workflow.tasks
            if t.task_id not in completed_task_ids
            and set(t.depends_on).issubset(completed_task_ids)
        ]
