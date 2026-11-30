"""Tests for per-task gate selection in the sandbox verify launcher.

A decomposed DAG runs several tasks, each with its own gate suite. Verify mode
must run only the dispatched task's suite (the contract's ``test_file``), because
sibling tasks are legitimately still RED; running the whole ``tests/gates/``
directory would fail every task. The launcher is exercised with a fake ``podman``
on PATH so no container is started.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts/sandbox/run_worktree_sandbox.sh"

TASK_ID = "task-alpha-solver"


@pytest.fixture
def worktree(tmp_path: Path) -> Path:
    root = tmp_path / "worktree"
    (root / "specs" / TASK_ID).mkdir(parents=True)
    (root / "tests/gates").mkdir(parents=True)
    (root / f"specs/{TASK_ID}/gate_contract.json").write_text(
        json.dumps({"test_file": f"tests/gates/test_{TASK_ID.replace('-', '_')}.py"}) + "\n",
        encoding="utf-8",
    )
    gate = root / f"tests/gates/test_{TASK_ID.replace('-', '_')}.py"
    gate.write_text("def test_placeholder() -> None:\n    pass\n", encoding="utf-8")
    return root


def _run_launcher(tmp_path: Path, worktree: Path, mode: str = "verify") -> list[str]:
    """Run the launcher with a fake ``podman`` and return the args it was called with."""
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir(exist_ok=True)
    args_file = tmp_path / "podman-args.txt"
    fake_podman = fake_bin / "podman"
    fake_podman.write_text(
        "#!/usr/bin/env bash\nprintf '%s\\n' \"$@\" > " + str(args_file) + "\nexit 0\n",
        encoding="utf-8",
    )
    fake_podman.chmod(0o755)

    env = {
        **os.environ,
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
    }
    proc = subprocess.run(
        ["bash", str(SCRIPT), TASK_ID, str(worktree), mode],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return args_file.read_text(encoding="utf-8").splitlines()


def test_verify_runs_only_the_task_gate_file(worktree: Path, tmp_path: Path) -> None:
    args = _run_launcher(tmp_path, worktree)
    command = " ".join(args)

    gate_target = f"/workspace/tests/gates/test_{TASK_ID.replace('-', '_')}.py"
    assert gate_target in command, command
    assert "pytest /workspace/tests/gates --timeout=60" not in command
    assert "--network=none" in args


def test_verify_falls_back_to_the_gate_directory_without_a_contract(
    worktree: Path, tmp_path: Path
) -> None:
    (worktree / f"specs/{TASK_ID}/gate_contract.json").unlink()
    (worktree / "specs/gate_contract.json").unlink(missing_ok=True)

    args = _run_launcher(tmp_path, worktree)

    assert "pytest /workspace/tests/gates --timeout=60" in " ".join(args)


def test_verify_ignores_a_contract_test_file_absent_from_the_worktree(
    worktree: Path, tmp_path: Path
) -> None:
    contract = worktree / f"specs/{TASK_ID}/gate_contract.json"
    contract.write_text(
        json.dumps({"test_file": "tests/gates/test_missing.py"}) + "\n", encoding="utf-8"
    )

    args = _run_launcher(tmp_path, worktree)

    assert "pytest /workspace/tests/gates --timeout=60" in " ".join(args)


def test_review_mode_mounts_the_workspace_read_only_and_has_no_network(
    worktree: Path, tmp_path: Path
) -> None:
    args = _run_launcher(tmp_path, worktree, mode="review")
    command = " ".join(args)

    assert f"{worktree}:/workspace:ro,Z" in args
    assert f"{worktree}:/workspace:Z" not in args
    # The gate/spec sub-mounts are redundant under a read-only workspace.
    assert "/workspace/tests/gates:ro,Z" not in command
    assert "--network=none" in args
    assert "opencode run" in command


def test_review_mode_carries_prior_findings_into_the_prompt(worktree: Path, tmp_path: Path) -> None:
    import os
    import subprocess

    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir(exist_ok=True)
    args_file = tmp_path / "podman-args.txt"
    fake_podman = fake_bin / "podman"
    fake_podman.write_text(
        '#!/usr/bin/env bash\nprintf "%s\\n" "$@" > ' + str(args_file) + "\nexit 0\n",
        encoding="utf-8",
    )
    fake_podman.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "TASK_DIAGNOSTIC_FEEDBACK": "INV-EXCHANGE is not asserted.",
    }
    proc = subprocess.run(
        ["bash", str(SCRIPT), TASK_ID, str(worktree), "review"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    command = " ".join(args_file.read_text(encoding="utf-8").splitlines())
    assert "INV-EXCHANGE is not asserted." in command


def test_launcher_rejects_missing_arguments(tmp_path: Path) -> None:
    proc = subprocess.run(
        ["bash", str(SCRIPT)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert "Usage:" in proc.stderr


def test_launcher_parses_cleanly() -> None:
    proc = subprocess.run(
        ["bash", "-n", str(SCRIPT)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
