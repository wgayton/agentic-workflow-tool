"""Tests for scripts/gates/verify_task.sh -- the per-task deterministic gate runner.

The script is what an operator (or the docs/09 how-to guide) runs to check one
task, so its preconditions must fail with a clear message rather than a confusing
linter error.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts/gates/verify_task.sh"


def _run(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["bash", str(SCRIPT), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "REPORTS_DIR": str(cwd / "reports")},
    )
    return proc


def test_usage_without_a_task_id() -> None:
    proc = _run(REPO_ROOT)
    assert proc.returncode == 2
    assert "Usage:" in proc.stderr


def test_requires_a_tree_with_src(tmp_path: Path) -> None:
    """A scratch dir without src/ must fail clearly, not with a linter E902."""
    proc = _run(tmp_path, "task-anything")
    assert proc.returncode == 2
    assert "no src/ directory" in proc.stderr
    assert "repository root or from a task worktree" in proc.stderr


def test_green_task_passes_and_writes_a_junit_report(tmp_path: Path) -> None:
    """A task meeting its contract exits 0 and reports failures=0."""
    (tmp_path / "src").mkdir(parents=True)
    (tmp_path / "src" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "tests" / "gates").mkdir(parents=True)
    (tmp_path / "tests" / "gates" / "test_task_green.py").write_text(
        "def test_green() -> None:\n    assert True\n", encoding="utf-8"
    )
    (tmp_path / "specs" / "task-green").mkdir(parents=True)
    (tmp_path / "specs" / "task-green" / "gate_contract.json").write_text(
        '{"test_file": "tests/gates/test_task_green.py"}', encoding="utf-8"
    )

    proc = _run(tmp_path, "task-green")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "[gate] PASSED task-green" in proc.stdout
    report = tmp_path / "reports" / "task-green.xml"
    assert report.exists()
    assert 'failures="0"' in report.read_text(encoding="utf-8")


def test_red_task_exits_non_zero(tmp_path: Path) -> None:
    """A failing task must exit non-zero: the task does not meet its contract."""
    (tmp_path / "src").mkdir(parents=True)
    (tmp_path / "src" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "tests" / "gates").mkdir(parents=True)
    (tmp_path / "tests" / "gates" / "test_task_red.py").write_text(
        "def test_red() -> None:\n    assert False\n", encoding="utf-8"
    )
    (tmp_path / "specs" / "task-red").mkdir(parents=True)
    (tmp_path / "specs" / "task-red" / "gate_contract.json").write_text(
        '{"test_file": "tests/gates/test_task_red.py"}', encoding="utf-8"
    )

    proc = _run(tmp_path, "task-red")
    assert proc.returncode != 0
    assert 'failures="1"' in (tmp_path / "reports" / "task-red.xml").read_text(encoding="utf-8")


def test_contract_test_file_is_authoritative_over_the_directory(tmp_path: Path) -> None:
    """Only the task's own gate file runs, never the whole tests/gates/ directory."""
    (tmp_path / "src").mkdir(parents=True)
    (tmp_path / "src" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "tests" / "gates").mkdir(parents=True)
    (tmp_path / "tests" / "gates" / "test_task_mine.py").write_text(
        "def test_mine() -> None:\n    assert True\n", encoding="utf-8"
    )
    # A sibling gate that is legitimately still RED must not fail this task.
    (tmp_path / "tests" / "gates" / "test_task_sibling.py").write_text(
        "def test_sibling() -> None:\n    raise AssertionError('not implemented yet')\n",
        encoding="utf-8",
    )
    (tmp_path / "specs" / "task-mine").mkdir(parents=True)
    (tmp_path / "specs" / "task-mine" / "gate_contract.json").write_text(
        '{"test_file": "tests/gates/test_task_mine.py"}', encoding="utf-8"
    )

    proc = _run(tmp_path, "task-mine")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "test_task_sibling" not in proc.stdout
