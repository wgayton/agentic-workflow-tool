"""Phase 4 Failure Diagnostician & Bounded Retry Loop.

Classifies deterministic verification failures (`ruff`, `mypy`, `Pandera`,
`Hypothesis`, numerical tolerances, or AST violations), logs `negative_constraint`
entries back to Hindsight (`bank_id: sci-pipeline`), and drives a bounded
retry loop (max 3 attempts) inside the isolated worktree sandbox.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from urllib import request

from src.pipeline.worktree_dispatcher import (
    DispatchConfig,
    SandboxExecutionError,
    WorktreePaths,
    dispatch_task_in_worktree,
)

FailureCategory = Literal[
    "LINT_FORMAT",
    "STATIC_TYPE",
    "SCHEMA_CONTRACT",
    "NUMERICAL_INVARIANT",
    "FORBIDDEN_IMPORT",
    "GATE_TAMPERING",
    "RUNTIME_TIMEOUT",
    "UNKNOWN",
]


@dataclass(frozen=True)
class FailureDiagnosis:
    """Structured diagnosis produced from a failed gate run."""

    task_id: str
    attempt: int
    category: FailureCategory
    summary: str
    remediation_hint: str
    raw_excerpt: str = field(repr=False)

    def to_negative_constraint(self) -> str:
        """Format diagnosis as a reusable Hindsight negative_constraint string."""
        return (
            f"[{self.task_id} | {self.category}] {self.summary} "
            f"Remediation: {self.remediation_hint}"
        )


def classify_failure(task_id: str, attempt: int, error_output: str) -> FailureDiagnosis:
    """Classify deterministic gate output into an actionable FailureDiagnosis."""
    excerpt = error_output[-2000:]

    if "Gate tampering detected" in error_output:
        return FailureDiagnosis(
            task_id=task_id,
            attempt=attempt,
            category="GATE_TAMPERING",
            summary="Attempted modification to read-only `tests/gates/**` or `specs/**`.",
            remediation_hint="Only modify files under `src/`; never alter gate tests or contracts.",
            raw_excerpt=excerpt,
        )

    if "Forbidden imports detected" in error_output:
        return FailureDiagnosis(
            task_id=task_id,
            attempt=attempt,
            category="FORBIDDEN_IMPORT",
            summary="Target module imported blocked subprocess or network libraries.",
            remediation_hint="Remove `subprocess`, `os.system`, `requests`, or `urllib` imports.",
            raw_excerpt=excerpt,
        )

    if "SchemaError" in error_output or "pandera" in error_output.lower():
        return FailureDiagnosis(
            task_id=task_id,
            attempt=attempt,
            category="SCHEMA_CONTRACT",
            summary="Output DataFrame violated Pandera column dtype, nullability, or domain bounds.",
            remediation_hint="Enforce exact column names, float64 dtypes, and non-null finite values.",
            raw_excerpt=excerpt,
        )

    if (
        "Not equal to tolerance" in error_output
        or "AssertionError" in error_output
        or "Falsifying example" in error_output
    ):
        return FailureDiagnosis(
            task_id=task_id,
            attempt=attempt,
            category="NUMERICAL_INVARIANT",
            summary="Numerical tolerance or Hypothesis property invariant failed.",
            remediation_hint="Check conservation laws, floating-point accumulation, and boundary edge cases.",
            raw_excerpt=excerpt,
        )

    if re.search(r"error: .*\[[a-z\-]+\]", error_output):
        return FailureDiagnosis(
            task_id=task_id,
            attempt=attempt,
            category="STATIC_TYPE",
            summary="mypy static type check reported type mismatches or missing annotations.",
            remediation_hint="Add explicit Python 3.11+ type annotations and fix incompatible return types.",
            raw_excerpt=excerpt,
        )

    if "ruff" in error_output.lower() or re.search(r"\b[EFW]\d{3,4}\b", error_output):
        return FailureDiagnosis(
            task_id=task_id,
            attempt=attempt,
            category="LINT_FORMAT",
            summary="Ruff linting or formatting check failed.",
            remediation_hint="Run `ruff check --fix` and `ruff format` on `src/` before finishing.",
            raw_excerpt=excerpt,
        )

    if "Timeout" in error_output or "timed out" in error_output.lower():
        return FailureDiagnosis(
            task_id=task_id,
            attempt=attempt,
            category="RUNTIME_TIMEOUT",
            summary="Gate execution exceeded the 60-second Podman sandbox timeout.",
            remediation_hint="Vectorize NumPy/SciPy operations and eliminate unbounded loops.",
            raw_excerpt=excerpt,
        )

    return FailureDiagnosis(
        task_id=task_id,
        attempt=attempt,
        category="UNKNOWN",
        summary="Deterministic gate run exited with an unclassified error.",
        remediation_hint="Inspect pytest traceback and verify all required symbols are exported.",
        raw_excerpt=excerpt,
    )


def log_constraint_to_hindsight(
    diagnosis: FailureDiagnosis,
    bank_id: str = "sci-pipeline",
    hindsight_url: str | None = None,
) -> bool:
    """Persist a negative_constraint entry to Hindsight; returns True on HTTP 2xx."""
    base_url = hindsight_url or os.getenv("HINDSIGHT_URL", "http://127.0.0.1:8888")
    api_key = os.getenv("HINDSIGHT_API_KEY", "")
    endpoint = f"{base_url.rstrip('/')}/v1/banks/{bank_id}/memories"

    payload = json.dumps(
        {
            "category": "negative_constraint",
            "task_id": diagnosis.task_id,
            "failure_type": diagnosis.category,
            "content": diagnosis.to_negative_constraint(),
        }
    ).encode("utf-8")

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = request.Request(endpoint, data=payload, headers=headers, method="POST")
    try:
        with request.urlopen(req, timeout=5) as resp:  # nosec B310
            return 200 <= resp.status < 300
    except Exception:
        return False


def append_feedback_to_spec(worktree: Path, diagnosis: FailureDiagnosis) -> None:
    """Append structured failure remediation guidance to the worktree's spec.md."""
    spec_candidates = list((worktree / "specs").rglob("spec.md"))
    for spec_path in spec_candidates:
        existing = spec_path.read_text(encoding="utf-8")
        block = (
            f"

### Retry Attempt {diagnosis.attempt} Diagnosis ({diagnosis.category})
"
            f"- **Observed Failure:** {diagnosis.summary}
"
            f"- **Required Fix:** {diagnosis.remediation_hint}
"
        )
        spec_path.write_text(existing + block, encoding="utf-8")


def execute_with_retry(
    task_id: str,
    task_title: str,
    config: DispatchConfig = DispatchConfig(),
    max_attempts: int = 3,
) -> tuple[WorktreePaths, list[FailureDiagnosis]]:
    """Run worktree dispatch with up to `max_attempts` bounded diagnostic retries."""
    diagnoses: list[FailureDiagnosis] = []
    last_error: SandboxExecutionError | None = None

    for attempt in range(1, max_attempts + 1):
        try:
            paths = dispatch_task_in_worktree(
                task_id=task_id,
                task_title=task_title,
                config=config,
            )
            return paths, diagnoses
        except SandboxExecutionError as exc:
            last_error = exc
            diagnosis = classify_failure(
                task_id=task_id,
                attempt=attempt,
                error_output=str(exc),
            )
            diagnoses.append(diagnosis)
            log_constraint_to_hindsight(diagnosis)

            if diagnosis.category == "GATE_TAMPERING":
                raise RuntimeError(
                    f"Aborted `{task_id}` immediately due to gate tampering."
                ) from exc

            worktree_dir = config.worktrees_root / task_id
            if attempt < max_attempts and worktree_dir.exists():
                append_feedback_to_spec(worktree_dir, diagnosis)

    raise RuntimeError(
        f"Task `{task_id}` exhausted all {max_attempts} diagnostic retry attempts."
    ) from last_error
