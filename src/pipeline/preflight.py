"""Red-phase pre-flight classification.

``WorktreeDispatcher.verify_red_phase`` used to accept *any* non-zero exit code
as a valid RED, which made vacuous gates pass: a missing sandbox script (exit
127), an empty ``tests/gates/`` (pytest exit 5), or a ruff/mypy failure all
counted as "correctly red".

This module classifies a verification run into a ``RedPhaseVerdict`` with the
reason, so only a genuine RED --- gates that fail because the target module is
not implemented --- unlocks implementation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

from src.pipeline.schemas import WorkflowTaskNode


class RedPhaseVerdict(str, Enum):
    """Outcome of the pre-flight red-phase check."""

    CORRECT_RED = "CORRECT_RED"
    VACUOUS_GREEN = "VACUOUS_GREEN"
    NO_TESTS_COLLECTED = "NO_TESTS_COLLECTED"
    SCRIPT_MISSING = "SCRIPT_MISSING"
    STATIC_ONLY_FAILURE = "STATIC_ONLY_FAILURE"
    GATE_FILE_MISSING = "GATE_FILE_MISSING"
    UNKNOWN_FAILURE = "UNKNOWN_FAILURE"


@dataclass(frozen=True)
class RedPhaseReport:
    """Structured outcome for the pre-flight check."""

    task_id: str
    verdict: RedPhaseVerdict
    detail: str

    @property
    def is_correct_red(self) -> bool:
        return self.verdict is RedPhaseVerdict.CORRECT_RED


_MISSING_MODULE = re.compile(
    r"ModuleNotFoundError|Red-phase gate failure|No module named", re.IGNORECASE
)
_NO_TESTS = re.compile(r"no tests ran|collected 0 items|ERROR: not found", re.IGNORECASE)
_STATIC_ONLY = re.compile(r"^\s*(ruff|mypy)\b|^Found \d+ errors?", re.IGNORECASE | re.MULTILINE)


def classify_red_phase(
    task: WorkflowTaskNode, exit_code: int, stdout: str, stderr: str, gate_file_exists: bool
) -> RedPhaseReport:
    """Classify a verify-mode run against the red-phase invariant."""
    output = f"{stdout}\n{stderr}"

    if exit_code == 0:
        return RedPhaseReport(
            task.task_id,
            RedPhaseVerdict.VACUOUS_GREEN,
            "Gates passed before implementation existed; gate suite is vacuous.",
        )
    if not gate_file_exists:
        return RedPhaseReport(
            task.task_id,
            RedPhaseVerdict.GATE_FILE_MISSING,
            f"No gate test file for {task.task_id}; author one under "
            "PIPELINE_PHASE=GATE_AUTHORING first.",
        )
    if exit_code == 127:
        return RedPhaseReport(
            task.task_id,
            RedPhaseVerdict.SCRIPT_MISSING,
            "Sandbox launcher or shell exited 127 (command not found); this is not a valid RED.",
        )
    if _NO_TESTS.search(output):
        return RedPhaseReport(
            task.task_id,
            RedPhaseVerdict.NO_TESTS_COLLECTED,
            "pytest collected 0 tests; an empty gate directory is not a valid RED.",
        )
    static_lines = [
        line for line in output.splitlines() if line.strip() and _STATIC_ONLY.search(line)
    ]
    pytest_ran = bool(
        re.search(r"(FAILED |ERROR at |AssertionError|failed,|\d+ failed|passed)", output)
    )
    if static_lines and not pytest_ran:
        return RedPhaseReport(
            task.task_id,
            RedPhaseVerdict.STATIC_ONLY_FAILURE,
            f"Failure came only from static checks ({static_lines[0].strip()}); "
            "the gate suite itself did not run.",
        )
    if _MISSING_MODULE.search(output):
        return RedPhaseReport(
            task.task_id,
            RedPhaseVerdict.CORRECT_RED,
            "Gates failed because the target module is not implemented.",
        )
    return RedPhaseReport(
        task.task_id,
        RedPhaseVerdict.UNKNOWN_FAILURE,
        "Gates failed for an unrecognized reason; inspect the output manually.",
    )
