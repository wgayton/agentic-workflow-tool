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


class DispatchPreconditionError(RuntimeError):
    """Raised when a git precondition for dispatch is not met."""


class WorktreeArtifactError(RuntimeError):
    """Raised when task artifacts (spec/contract/gate file) are missing in the worktree."""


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
        self.specs_root = self.repo_root / "specs"
        self.gates_root = self.repo_root / "tests/gates"
        self._baseline_commits: dict[Path, str] = {}
        self._require_dispatch_preconditions()

    def _require_dispatch_preconditions(self) -> None:
        """Fail fast with clear messages for the git preconditions dispatch needs."""
        for command in (
            ["git", "rev-parse", "--is-inside-work-tree"],
            ["git", "config", "user.email"],
            ["git", "remote", "get-url", "origin"],
        ):
            proc = subprocess.run(
                command, cwd=self.repo_root, capture_output=True, text=True, check=False
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                raise DispatchPreconditionError(
                    "Dispatch precondition not met: `"
                    + " ".join(command)
                    + "` failed in "
                    + str(self.repo_root)
                    + " (need a git repo, a commit identity, and an 'origin' remote)."
                )

    def prepare_worktree(self, task_id: str, artifacts_from_host: bool = False) -> Path:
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
        if artifacts_from_host:
            # Gate-authoring dispatch: provision the host-side artifacts into the
            # worktree before the authoring agent runs.
            self.sync_task_artifacts(wt_path)
        self._verify_task_artifacts(wt_path)
        # Immutability is judged against the worktree's creation baseline, not
        # against the base branch (provisioned gates legitimately differ from main).
        self._baseline_commits[wt_path] = self._head_commit(wt_path)
        return wt_path

    def _head_commit(self, worktree_path: Path) -> str:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=worktree_path,
            capture_output=True,
            text=True,
            check=True,
        )
        return proc.stdout.strip()

    def task_artifact_paths(self, task: WorkflowTaskNode | None = None) -> list[Path]:
        """Host-side artifacts that must exist inside the worktree for a task."""
        paths: list[Path] = []
        specs_dir = self.specs_root if task is None else self.specs_root / task.task_id
        for candidate in (
            specs_dir / "spec.md",
            specs_dir / "gate_contract.json",
        ):
            if candidate.exists():
                paths.append(candidate)
        gates = task.gate_files if task is not None else None
        gate_files = (
            [self.repo_root / g for g in gates]
            if gates
            else sorted(self.gates_root.glob("test_*.py"))
            if self.gates_root.exists()
            else []
        )
        paths.extend(gate_files)
        return paths

    def sync_task_artifacts(self, worktree_path: Path) -> list[Path]:
        """Copy spec/contract/gate artifacts from the host repo into the worktree.

        A fresh worktree from ``base_branch`` does not contain artifacts that were
        only written to the working tree; copying them is the deterministic fix
        for the ordering bug (docs/06 CODE-4).
        """
        copied: list[Path] = []
        for source in self.task_artifact_paths():
            relative = source.relative_to(self.repo_root)
            destination = worktree_path / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)
            copied.append(destination)
        if copied:
            subprocess.run(
                ["git", "add", "-A", "--", "specs", "tests/gates"],
                cwd=worktree_path,
                check=True,
                capture_output=True,
            )
            subprocess.run(
                ["git", "commit", "-qm", "chore(task): provision artifacts for gate authoring"],
                cwd=worktree_path,
                check=False,
                capture_output=True,
            )
        return copied

    def _verify_task_artifacts(self, worktree_path: Path) -> None:
        expected = self.task_artifact_paths()
        if not expected:
            raise WorktreeArtifactError(
                "No task artifacts found under specs/ or tests/gates/ in "
                f"{self.repo_root}; author contracts and gates "
                "(PIPELINE_PHASE=GATE_AUTHORING) before dispatch."
            )
        missing = [
            src.name
            for src in expected
            if not (worktree_path / src.relative_to(self.repo_root)).exists()
        ]
        if missing:
            raise WorktreeArtifactError(
                "Task artifacts missing in worktree "
                f"{worktree_path}: {missing}. Author contracts and gates "
                "(PIPELINE_PHASE=GATE_AUTHORING) before dispatch."
            )

    def run_sandbox_mode(
        self,
        task_id: str,
        worktree_path: Path,
        mode: str,
        extra_prompt: str | None = None,
    ) -> SandboxExecutionResult:
        """Execute a sandbox mode (``gate_authoring``/``implement``/``verify``/``review``)."""
        if mode not in {"gate_authoring", "implement", "verify", "review"}:
            raise ValueError(f"Unsupported sandbox mode: {mode}")
        if not self.sandbox_script.exists():
            raise FileNotFoundError(f"Sandbox launcher not found: {self.sandbox_script}")

        import os

        cmd = ["bash", str(self.sandbox_script), task_id, str(worktree_path), mode]
        env = os.environ.copy()
        env["PIPELINE_PHASE"] = {
            "gate_authoring": "GATE_AUTHORING",
            "implement": "IMPLEMENTATION",
            "verify": "VERIFY",
            "review": "VERIFY",
        }[mode]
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

    def preflight_red_phase(self, task: WorkflowTaskNode, worktree_path: Path) -> RedPhaseReport:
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

    def _tracked_gate_changes(self, worktree_path: Path) -> list[str]:
        """Tracked changes under protected paths since the worktree baseline."""
        baseline = self._baseline_commits.get(worktree_path) or self._head_commit(worktree_path)
        proc = subprocess.run(
            [
                "git",
                "diff",
                "--name-only",
                f"{baseline}..HEAD",
                "--",
                "tests/gates",
                "specs",
            ],
            cwd=worktree_path,
            capture_output=True,
            text=True,
            check=True,
        )
        return [line for line in proc.stdout.splitlines() if line.strip()]

    def _untracked_gate_files(self, worktree_path: Path) -> list[str]:
        proc = subprocess.run(
            ["git", "status", "--porcelain", "--", "tests/gates", "specs"],
            cwd=worktree_path,
            capture_output=True,
            text=True,
            check=True,
        )
        changed = []
        for line in proc.stdout.splitlines():
            if "__pycache__" in line or line.rstrip().endswith(".pyc"):
                continue
            changed.append(line)
        return changed

    def assert_gates_unmodified(self, worktree_path: Path) -> None:
        """Assert zero changes under ``tests/gates/`` or ``specs/`` in the worktree.

        Uses the CI-equivalent tracked diff (``base...HEAD``) plus untracked
        non-cache files, so local and CI judgements agree.
        """
        tracked = self._tracked_gate_changes(worktree_path)
        untracked = self._untracked_gate_files(worktree_path)
        changes = tracked + untracked
        if changes:
            raise PermissionError(
                f"Gate immutability violation in {worktree_path}:\n" + "\n".join(changes)
            )

    def open_pull_request(self, task: WorkflowTaskNode, worktree_path: Path) -> str:
        """Commit verified changes in the worktree and open a GitHub PR via ``gh``."""
        self.assert_gates_unmodified(worktree_path)
        # Resolve the branch from the worktree itself: `prepare_worktree` may have
        # been called with an id that differs from `task.task_id`, and a
        # reconstructed name would then not exist.
        branch_proc = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=worktree_path,
            capture_output=True,
            text=True,
            check=True,
        )
        branch_name = branch_proc.stdout.strip()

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
