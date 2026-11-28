"""Phase 4 Failure Diagnostician & Bounded Retry Loop.

Classifies deterministic verification failures (``ruff``, ``mypy``, Pandera,
Hypothesis, numerical tolerances, or AST violations), records
``negative_constraint`` entries, and drives a bounded retry loop (max 3
attempts) inside the isolated worktree sandbox.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from src.pipeline.schemas import WorkflowTaskNode
from src.pipeline.worktree_dispatcher import SandboxExecutionResult, WorktreeDispatcher


class FailureCategory(str, Enum):
    """Coarse classification of deterministic gate failures."""

    LINT_FORMAT = "LINT_FORMAT"
    STATIC_TYPE = "STATIC_TYPE"
    SCHEMA_CONTRACT = "SCHEMA_CONTRACT"
    NUMERICAL_INVARIANT = "NUMERICAL_INVARIANT"
    FORBIDDEN_IMPORT = "FORBIDDEN_IMPORT"
    GATE_TAMPERING = "GATE_TAMPERING"
    RUNTIME_TIMEOUT = "RUNTIME_TIMEOUT"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class FailureDiagnosis:
    """Structured diagnosis emitted after a failed Podman verification gate."""

    task_id: str
    attempt: int
    category: FailureCategory
    summary: str
    repair_instructions: str
    negative_constraint_entry: str


def classify_gate_failure(
    task_id: str,
    attempt: int,
    result: SandboxExecutionResult,
) -> FailureDiagnosis:
    """Parse pytest / ruff / mypy / Pandera / Hypothesis output into a diagnosis."""
    combined = f"{result.stdout}\n{result.stderr}"

    if "Gate tampering" in combined or "Gate immutability violation" in combined:
        category = FailureCategory.GATE_TAMPERING
        summary = "Attempted modification to read-only `tests/gates/**` or `specs/**`."
        repair = "Only modify files under `src/`; never alter gate tests or contracts."
    elif "Forbidden imports detected" in combined:
        category = FailureCategory.FORBIDDEN_IMPORT
        summary = "AST static gate detected forbidden subprocess or network imports."
        repair = (
            "Remove all imports of `subprocess`, `os.system`, `requests`, or `urllib` "
            "from target modules under `src/`. Perform pure deterministic computation only."
        )
    elif "AssertionError" in combined and (
        "Not equal to tolerance" in combined
        or "invariant" in combined.lower()
        or "Falsifying example" in combined
    ):
        # Numerical violations frequently surface through Pandera/Hypothesis first
        # (a mass-conservation bug shows up as a schema mismatch); classify by root
        # cause when tolerance/invariant language is present.
        category = FailureCategory.NUMERICAL_INVARIANT
        summary = "Numerical tolerance or Hypothesis property invariant violated."
        repair = (
            "Check floating-point precision (use `np.float64`), conservation laws, "
            "step-size stability bounds, and edge cases in the Hypothesis falsifying example."
        )
    elif "SchemaError" in combined or "pandera" in combined.lower():
        category = FailureCategory.SCHEMA_CONTRACT
        summary = "Pandera DataFrame schema contract validation failed."
        repair = (
            "Inspect column names, float64/int64 dtypes, nullability, and domain bounds "
            "in `specs/gate_contract.json` and align the returned DataFrame columns exactly."
        )
    elif "mypy" in combined.lower() or re.search(r": error: ", combined):
        category = FailureCategory.STATIC_TYPE
        summary = "Static type checking (`mypy`) reported type signature errors."
        repair = (
            "Add explicit PEP 484 type annotations to all functions and variables in `src/` "
            "and resolve all `mypy` type mismatches."
        )
    elif "ruff" in combined.lower() or re.search(r"\b[FEW]\d{3,4}\b", combined):
        category = FailureCategory.LINT_FORMAT
        summary = "Ruff linter or formatter rules failed."
        repair = "Run `ruff check --fix src/` and `ruff format src/` to satisfy style rules."
    elif result.exit_code in {124, 137} or "Timeout" in combined:
        category = FailureCategory.RUNTIME_TIMEOUT
        summary = "Sandbox execution exceeded CPU/memory quota or the pytest timeout."
        repair = (
            "Vectorize numerical loops with NumPy/SciPy and eliminate unbounded recursion "
            "or excessive memory allocations."
        )
    else:
        category = FailureCategory.UNKNOWN
        summary = f"Gate verification failed with exit code {result.exit_code}."
        repair = (
            "Review the pytest traceback below, ensure all required symbols exist in `src/`, "
            "and satisfy every assertion in `tests/gates/`."
        )

    tail_lines = "\n".join(combined.strip().splitlines()[-25:])
    constraint_entry = (
        f"[{task_id} | {category.value}] {summary} Avoid repeating: {tail_lines[:300]}"
    )
    return FailureDiagnosis(
        task_id=task_id,
        attempt=attempt,
        category=category,
        summary=summary,
        repair_instructions=f"{repair}\nRecent Gate Output:\n{tail_lines}",
        negative_constraint_entry=constraint_entry,
    )


def record_negative_constraint(
    diagnosis: FailureDiagnosis,
    log_path: Path = Path("reports/hindsight_negative_constraints.jsonl"),
) -> str:
    """Persist a ``negative_constraint`` record.

    Hindsight is the primary store; the local JSONL is a fallback queue used when
    Hindsight is unconfigured or answers non-2xx, so an entry is never silently
    lost (issue #18). Returns the sink used: ``"hindsight"`` or ``"jsonl"``.
    """
    from .hindsight import HindsightClient, HindsightEntry, HindsightUnavailable

    entry = HindsightEntry(
        task_id=diagnosis.task_id,
        category="negative_constraint",
        content=diagnosis.negative_constraint_entry,
        metadata={"attempt": diagnosis.attempt, "failure_type": diagnosis.category},
    )
    client = HindsightClient.from_env()
    if client.configured:
        try:
            if client.retain(entry):
                return "hindsight"
        except HindsightUnavailable:
            pass  # fall through to the local queue
    bank_id = client.bank_id
    log_path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "bank_id": bank_id,
        "type": "negative_constraint",
        "task_id": diagnosis.task_id,
        "attempt": diagnosis.attempt,
        "category": diagnosis.category,
        "content": diagnosis.negative_constraint_entry,
    }
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record) + "\n")
    return "jsonl"


def execute_task_with_retry(
    task: WorkflowTaskNode,
    dispatcher: WorktreeDispatcher,
    max_retries: int = 3,
    open_pr_on_success: bool = False,
) -> tuple[bool, Path, list[FailureDiagnosis]]:
    """Run Red-phase check, Podman implementation, and a bounded verification retry loop."""
    worktree_path = dispatcher.prepare_worktree(task.task_id)
    dispatcher.verify_red_phase(task=task, worktree_path=worktree_path)

    diagnoses: list[FailureDiagnosis] = []
    extra_feedback: str | None = None

    for attempt in range(1, max_retries + 1):
        dispatcher.run_sandbox_mode(
            task_id=task.task_id,
            worktree_path=worktree_path,
            mode="implement",
            extra_prompt=extra_feedback,
        )
        dispatcher.assert_gates_unmodified(worktree_path)
        verify_res = dispatcher.run_sandbox_mode(
            task_id=task.task_id,
            worktree_path=worktree_path,
            mode="verify",
        )

        if verify_res.passed:
            if open_pr_on_success:
                dispatcher.open_pull_request(task=task, worktree_path=worktree_path)
            return True, worktree_path, diagnoses

        diagnosis = classify_gate_failure(
            task_id=task.task_id,
            attempt=attempt,
            result=verify_res,
        )
        diagnoses.append(diagnosis)
        record_negative_constraint(diagnosis)
        extra_feedback = diagnosis.repair_instructions

        if diagnosis.category is FailureCategory.GATE_TAMPERING:
            raise RuntimeError(f"Aborted `{task.task_id}` immediately due to gate tampering.")

    return False, worktree_path, diagnoses
