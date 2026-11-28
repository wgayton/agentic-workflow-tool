"""Classification tests for the failure diagnostician (ordering found by E2E, #23)."""

from __future__ import annotations

import pytest

from src.pipeline.failure_diagnostician import FailureCategory, classify_gate_failure
from src.pipeline.worktree_dispatcher import SandboxExecutionResult


def _result(stdout: str, stderr: str = "", exit_code: int = 1) -> SandboxExecutionResult:
    return SandboxExecutionResult(
        task_id="task-01-solver",
        mode="verify",
        exit_code=exit_code,
        stdout=stdout,
        stderr=stderr,
    )


CASES = [
    (
        "Gate immutability violation: tests/gates/x.py",
        FailureCategory.GATE_TAMPERING,
    ),
    (
        "Forbidden imports detected in src/models/ode_stepper.py: {'socket'}",
        FailureCategory.FORBIDDEN_IMPORT,
    ),
    (
        "E   AssertionError: Not equal to tolerance\nE   Mismatch: 1.2e-06\nE   schema check failed",
        FailureCategory.NUMERICAL_INVARIANT,  # root cause is numerical even though pandera fired
    ),
    (
        "E   pandera.errors.SchemaError\nE   column 'total_mass' failed",
        FailureCategory.SCHEMA_CONTRACT,
    ),
    (
        "src/models/ode_stepper.py:12: error: Incompatible return valueType",
        FailureCategory.STATIC_TYPE,
    ),
    ("ruff check .\nFound 3 errors.\nE501 line too long", FailureCategory.LINT_FORMAT),
    ("E   Failed: Timeout >30.0s", FailureCategory.RUNTIME_TIMEOUT),
    ("some unexplained output", FailureCategory.UNKNOWN),
]


@pytest.mark.parametrize(("output", "expected"), CASES)
def test_classification(output: str, expected: FailureCategory) -> None:
    diagnosis = classify_gate_failure("task-01-solver", 1, _result(output))
    assert diagnosis.category is expected, (diagnosis.category, output[:80])
    assert diagnosis.repair_instructions
    assert diagnosis.negative_constraint_entry.startswith("[task-01-solver | ")
