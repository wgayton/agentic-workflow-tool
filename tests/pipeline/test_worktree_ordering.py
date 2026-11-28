"""Unit/integration tests for worktree artifact ordering (#16)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from src.pipeline.schemas import GateRequirement, WorkflowTaskNode
from src.pipeline.worktree_dispatcher import (
    DispatchPreconditionError,
    WorktreeArtifactError,
    WorktreeDispatcher,
)

GIT_ENV = {
    **os.environ,
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@e",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@e",
}


def _init_repo(root: Path) -> None:
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=root, check=True, env=GIT_ENV)
    subprocess.run(["git", "remote", "add", "origin", str(root)], cwd=root, check=True, env=GIT_ENV)
    (root / "README.md").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=root, check=True, env=GIT_ENV)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=root, check=True, env=GIT_ENV)


def _write_artifacts(root: Path) -> None:
    (root / "specs").mkdir(exist_ok=True)
    (root / "specs/gate_contract.json").write_text("{}\n", encoding="utf-8")
    (root / "specs/task_spec.md").write_text("spec\n", encoding="utf-8")
    (root / "tests/gates").mkdir(parents=True, exist_ok=True)
    (root / "tests/gates/test_scientific_gates.py").write_text(
        "def test_x():\n    pass\n", encoding="utf-8"
    )


def _task() -> WorkflowTaskNode:
    return WorkflowTaskNode(
        task_id="task-alpha",
        title="Alpha",
        description="d",
        target_files=["src/models/alpha.py"],
        gate_files=["tests/gates/test_scientific_gates.py"],
        gates=[
            GateRequirement(gate_type="pytest", target_path="tests/gates/t.py", description="g")
        ],
    )


def _commit_artifacts(root: Path) -> None:
    subprocess.run(["git", "add", "-A"], cwd=root, check=True, env=GIT_ENV)
    subprocess.run(["git", "commit", "-qm", "artifacts"], cwd=root, check=True, env=GIT_ENV)


def test_prepare_worktree_syncs_and_verifies_artifacts(tmp_path: Path) -> None:
    _init_repo(tmp_path)
    _write_artifacts(tmp_path)
    _commit_artifacts(tmp_path)
    dispatcher = WorktreeDispatcher(
        repo_root=tmp_path,
        worktrees_base=Path("../worktrees"),
        sandbox_script=Path("scripts/sandbox/run_worktree_sandbox.sh"),
    )
    wt = dispatcher.prepare_worktree("task-alpha")
    # Artifacts merged to the base branch must exist inside the worktree.
    assert (wt / "specs/gate_contract.json").exists()
    assert (wt / "tests/gates/test_scientific_gates.py").exists()
    dispatcher.assert_gates_unmodified(wt)
    # Nothing in the worktree is dirty purely because of provisioning.
    status = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=wt,
        capture_output=True,
        text=True,
        check=True,
        env=GIT_ENV,
    )
    assert status.stdout.strip() == ""


def test_missing_artifacts_raise_before_dispatch(tmp_path: Path) -> None:
    _init_repo(tmp_path)
    dispatcher = WorktreeDispatcher(repo_root=tmp_path, worktrees_base=Path("../worktrees"))
    with pytest.raises(WorktreeArtifactError, match="No task artifacts found"):
        dispatcher.prepare_worktree("task-alpha")


def test_gate_authoring_dispatch_provisions_host_artifacts(tmp_path: Path) -> None:
    _init_repo(tmp_path)
    _write_artifacts(tmp_path)  # working-tree only, not committed
    dispatcher = WorktreeDispatcher(repo_root=tmp_path, worktrees_base=Path("../worktrees"))
    wt = dispatcher.prepare_worktree("task-alpha", artifacts_from_host=True)
    assert (wt / "specs/gate_contract.json").exists()
    assert (wt / "tests/gates/test_scientific_gates.py").exists()
    dispatcher.assert_gates_unmodified(wt)


def test_gate_modification_in_worktree_is_detected(tmp_path: Path) -> None:
    _init_repo(tmp_path)
    _write_artifacts(tmp_path)
    _commit_artifacts(tmp_path)
    dispatcher = WorktreeDispatcher(repo_root=tmp_path, worktrees_base=Path("../worktrees"))
    wt = dispatcher.prepare_worktree("task-alpha")
    dispatcher.assert_gates_unmodified(wt)
    (wt / "tests/gates/test_scientific_gates.py").write_text(
        "def test_y():\n    pass\n", encoding="utf-8"
    )
    with pytest.raises(PermissionError, match="immutability violation"):
        dispatcher.assert_gates_unmodified(wt)
    (wt / "tests/gates/new_untracked.py").write_text("x\n", encoding="utf-8")
    with pytest.raises(PermissionError):
        dispatcher.assert_gates_unmodified(wt)


def test_missing_git_identity_fails_fast(tmp_path: Path) -> None:
    _init_repo(tmp_path)
    isolated = dict(os.environ)
    isolated.update({"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"})
    subprocess.run(
        ["git", "config", "--unset", "user.email"], cwd=tmp_path, check=False, env=isolated
    )
    subprocess.run(
        ["git", "config", "--unset", "user.name"], cwd=tmp_path, check=False, env=isolated
    )
    for key in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
        isolated.pop(key, None)
    original_environ = os.environ
    os.environ.clear()
    os.environ.update(isolated)
    try:
        with pytest.raises(DispatchPreconditionError, match="user.email"):
            WorktreeDispatcher(repo_root=tmp_path, worktrees_base=Path("../worktrees"))
    finally:
        os.environ.clear()
        os.environ.update(original_environ)
