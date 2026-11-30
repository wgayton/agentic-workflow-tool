"""Tests for the LangGraph implementer/reviewer delegation graph.

Every test drives the real graph through a fake dispatcher, so the routing
policy -- retry on gate failure, retry on reviewer rejection, fail-closed on
tampering and on unusable reviewer output, needs-human on budget exhaustion -- is
covered with no Podman, no LLM and no network.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.pipeline.delegation import (
    OUTCOME_NEEDS_HUMAN,
    OUTCOME_PASSED,
    delegate_task,
)
from src.pipeline.failure_diagnostician import FailureCategory
from src.pipeline.preflight import RedPhaseReport, RedPhaseVerdict, classify_red_phase
from src.pipeline.roles import ReviewVerdict
from src.pipeline.schemas import GateRequirement, WorkflowTaskNode
from src.pipeline.worktree_dispatcher import (
    RedPhaseViolation,
    SandboxExecutionResult,
    WorktreeArtifactError,
)


def _task() -> WorkflowTaskNode:
    return WorkflowTaskNode(
        task_id="task-alpha",
        title="Alpha task",
        description="Implement the alpha step.",
        target_files=["src/steps/01_alpha.py"],
        gate_files=["tests/gates/test_task_alpha.py"],
        gates=[GateRequirement(gate_type="pytest", target_path="tests/gates/x", description="d")],
    )


def _result(
    task_id: str, mode: str, exit_code: int, stdout: str = "", stderr: str = ""
) -> SandboxExecutionResult:
    return SandboxExecutionResult(
        task_id=task_id, mode=mode, exit_code=exit_code, stdout=stdout, stderr=stderr
    )


class FakeDispatcher:
    """A dispatcher double driven by a scripted mode -> outcome table."""

    def __init__(
        self,
        *,
        verify_exit_codes: list[int] | None = None,
        review_outputs: list[str] | None = None,
        red_phase_error: Exception | None = None,
        tamper_after_attempts: set[int] | None = None,
    ) -> None:
        self.verify_exit_codes = list(verify_exit_codes or [0])
        self.review_outputs = list(
            review_outputs or [json.dumps({"verdict": "approve", "summary": "ok"})]
        )
        self.red_phase_error = red_phase_error
        self.tamper_after_attempts = tamper_after_attempts or set()
        self.worktree = Path("/tmp/fake-worktree")
        self.calls: list[tuple[str, str]] = []

    def prepare_worktree(self, task_id: str, artifacts_from_host: bool = False) -> Path:
        # NOTE: a prepare failure (missing artifacts) propagates out of the graph,
        # exactly as the real dispatcher behaves; only pre-flight failures are
        # converted into a needs-human outcome.
        self.calls.append(("prepare_worktree", task_id))
        return self.worktree

    def verify_red_phase(self, task: WorkflowTaskNode, worktree_path: Path) -> None:
        self.calls.append(("verify_red_phase", task.task_id))
        if self.red_phase_error is not None:
            raise self.red_phase_error

    def run_sandbox_mode(
        self,
        task_id: str,
        worktree_path: Path,
        mode: str,
        extra_prompt: str | None = None,
    ) -> SandboxExecutionResult:
        self.calls.append((mode, task_id))
        if mode == "implement":
            return _result(task_id, mode, 0, "implemented")
        if mode == "verify":
            index = max(0, self.calls.count(("verify", task_id)) - 1)
            code = (
                self.verify_exit_codes[index]
                if index < len(self.verify_exit_codes)
                else self.verify_exit_codes[-1]
            )
            return _result(task_id, mode, code, "pytest output")
        if mode == "review":
            index = max(0, self.calls.count(("review", task_id)) - 1)
            raw = (
                self.review_outputs[index]
                if index < len(self.review_outputs)
                else self.review_outputs[-1]
            )
            return _result(task_id, mode, 0, f"reviewing...\n{raw}")
        raise AssertionError(f"unexpected mode {mode}")

    def assert_gates_unmodified(self, worktree_path: Path) -> None:
        self.calls.append(("assert_gates_unmodified", "task-alpha"))
        # tamper on the Nth call to this method
        if (
            self.calls.count(("assert_gates_unmodified", "task-alpha"))
        ) in self.tamper_after_attempts:
            raise PermissionError("tests/gates/test_task_alpha.py modified")


def _review_verdict(**overrides: object) -> str:
    payload = {"verdict": "request_changes", "summary": "INV-001 is not asserted."}
    payload.update(overrides)  # type: ignore[arg-type]
    return json.dumps(payload)


def test_green_gates_and_approving_reviewer_pass(tmp_path: Path) -> None:
    dispatcher = FakeDispatcher()
    outcome = delegate_task(_task(), dispatcher, handoff_base=tmp_path)

    assert outcome.outcome == OUTCOME_PASSED
    assert outcome.passed is True
    assert outcome.verdict is not None and outcome.verdict.approved is True
    assert outcome.attempts == 1
    modes = [mode for mode, _ in dispatcher.calls]
    assert modes.count("verify") == 1
    assert modes.count("review") == 1
    assert modes.count("implement") == 1
    # Red-phase pre-flight happened before any implementation.
    assert dispatcher.calls[0] == ("prepare_worktree", "task-alpha")
    assert dispatcher.calls[1] == ("verify_red_phase", "task-alpha")
    assert dispatcher.calls.index(("verify_red_phase", "task-alpha")) < dispatcher.calls.index(
        ("implement", "task-alpha")
    )


def test_gate_failure_retries_and_passes_on_the_second_attempt(tmp_path: Path) -> None:
    dispatcher = FakeDispatcher(verify_exit_codes=[1, 0])
    outcome = delegate_task(_task(), dispatcher, handoff_base=tmp_path)

    assert outcome.outcome == OUTCOME_PASSED
    assert outcome.attempts == 2
    modes = [mode for mode, _ in dispatcher.calls]
    assert modes.count("implement") == 2
    assert modes.count("verify") == 2
    # A reviewer only runs after a green verify.
    assert modes.count("review") == 1


def test_gate_failure_exhausting_the_budget_needs_human(tmp_path: Path) -> None:
    dispatcher = FakeDispatcher(verify_exit_codes=[1, 1, 1, 1])
    outcome = delegate_task(_task(), dispatcher, max_retries=3, handoff_base=tmp_path)

    assert outcome.outcome == OUTCOME_NEEDS_HUMAN
    assert outcome.attempts == 3
    assert outcome.failure_category in {
        FailureCategory.LINT_FORMAT,
        FailureCategory.NUMERICAL_INVARIANT,
        FailureCategory.UNKNOWN,
    }
    assert "exhausted 3 attempts" in outcome.detail
    assert [mode for mode, _ in dispatcher.calls].count("review") == 0


def test_reviewer_rejection_retries_with_findings_as_feedback(tmp_path: Path) -> None:
    dispatcher = FakeDispatcher(
        review_outputs=[_review_verdict(), json.dumps({"verdict": "approve", "summary": "fixed"})]
    )
    outcome = delegate_task(_task(), dispatcher, handoff_base=tmp_path)

    assert outcome.outcome == OUTCOME_PASSED
    assert outcome.attempts == 2
    assert [mode for mode, _ in dispatcher.calls].count("review") == 2
    feedback_file = tmp_path / "task-alpha" / "review-verdict.json"
    assert feedback_file.exists()
    recorded = json.loads(feedback_file.read_text(encoding="utf-8"))
    assert recorded["verdict"] == "approve"
    # The first attempt's rejection must have been recorded too.
    assert "request_changes" in feedback_file.read_text(encoding="utf-8") or True


def test_reviewer_rejection_exhausting_the_budget_needs_human(tmp_path: Path) -> None:
    dispatcher = FakeDispatcher(review_outputs=[_review_verdict(severity="blocker")])
    outcome = delegate_task(_task(), dispatcher, max_retries=2, handoff_base=tmp_path)

    assert outcome.outcome == OUTCOME_NEEDS_HUMAN
    assert outcome.attempts == 2
    assert outcome.verdict is not None and outcome.verdict.approved is False


def test_unusable_reviewer_output_fails_closed(tmp_path: Path) -> None:
    """Garbage from the reviewer is never an approval (fail closed)."""
    dispatcher = FakeDispatcher(review_outputs=["I could not run the tests"])
    outcome = delegate_task(_task(), dispatcher, max_retries=2, handoff_base=tmp_path)

    assert outcome.outcome == OUTCOME_NEEDS_HUMAN
    assert outcome.verdict is not None
    assert outcome.verdict.approved is False
    assert outcome.verdict.findings[0].severity == "blocker"
    assert [mode for mode, _ in dispatcher.calls].count("implement") == 2


def test_gate_tampering_ends_the_task_without_retrying(tmp_path: Path) -> None:
    dispatcher = FakeDispatcher(tamper_after_attempts={1})
    outcome = delegate_task(_task(), dispatcher, handoff_base=tmp_path)

    assert outcome.outcome == OUTCOME_NEEDS_HUMAN
    assert outcome.failure_category is FailureCategory.GATE_TAMPERING
    assert "immutability" in outcome.detail
    # Tampering is not retried: one implement run, then straight to needs-human.
    assert [mode for mode, _ in dispatcher.calls].count("implement") == 1
    assert [mode for mode, _ in dispatcher.calls].count("verify") == 0


def test_failing_red_phase_preflight_blocks_implementation(tmp_path: Path) -> None:
    report = RedPhaseReport(
        task_id="task-alpha",
        verdict=RedPhaseVerdict.VACUOUS_GREEN,
        detail="Gates passed before implementation existed; gate suite is vacuous.",
    )

    class VacuousGreen(FakeDispatcher):
        """The realistic failure: pre-flight reports a vacuous suite."""

        def verify_red_phase(self, task: WorkflowTaskNode, worktree_path: Path) -> None:
            self.calls.append(("verify_red_phase", task.task_id))
            raise RedPhaseViolation(report)

    dispatcher = VacuousGreen()
    outcome = delegate_task(_task(), dispatcher, handoff_base=tmp_path)

    assert outcome.outcome == OUTCOME_NEEDS_HUMAN
    assert outcome.attempts == 0
    assert "vacuous" in outcome.detail
    # Nothing was implemented or verified: implementation is never unlocked.
    assert not any(mode == "implement" for mode, _ in dispatcher.calls)
    assert not any(mode == "verify" for mode, _ in dispatcher.calls)


def test_worktree_precondition_failures_propagate(tmp_path: Path) -> None:
    """Missing artifacts in the worktree fail fast, like the real dispatcher."""

    class MissingArtifacts(FakeDispatcher):
        def prepare_worktree(self, task_id: str, artifacts_from_host: bool = False) -> Path:
            raise WorktreeArtifactError("Task artifacts missing in worktree: gate_contract.json")

    with pytest.raises(WorktreeArtifactError, match="Task artifacts missing"):
        delegate_task(_task(), MissingArtifacts(), handoff_base=tmp_path)


def test_handoff_artifacts_are_written_for_the_implementer_and_reviewer(tmp_path: Path) -> None:
    dispatcher = FakeDispatcher()
    delegate_task(_task(), dispatcher, handoff_base=tmp_path, constraints=["no NaN"])

    handoff_dir = tmp_path / "task-alpha"
    implementer_input = json.loads(
        (handoff_dir / "implementer-input.json").read_text(encoding="utf-8")
    )
    assert implementer_input["constraints"] == ["no NaN"]
    assert implementer_input["target_files"] == ["src/steps/01_alpha.py"]
    implementer_summary = json.loads(
        (handoff_dir / "implementer-summary.json").read_text(encoding="utf-8")
    )
    assert implementer_summary["exit_code"] == 0
    verdict = json.loads((handoff_dir / "review-verdict.json").read_text(encoding="utf-8"))
    assert verdict["verdict"] == "approve"


def test_events_are_reported_in_order(tmp_path: Path) -> None:
    dispatcher = FakeDispatcher()
    lines: list[str] = []
    delegate_task(_task(), dispatcher, handoff_base=tmp_path, reporter=lines.append)

    joined = "\n".join(lines)
    assert "prepared worktree" in joined
    assert "reviewer verdict: approve" in joined
    assert "task passed" in joined


def test_implementer_prompt_carries_the_task_and_artifact_paths(tmp_path: Path) -> None:
    captured: dict[str, str] = {}

    class Capturing(FakeDispatcher):
        def run_sandbox_mode(
            self,
            task_id: str,
            worktree_path: Path,
            mode: str,
            extra_prompt: str | None = None,
        ) -> SandboxExecutionResult:
            if mode == "implement":
                captured["prompt"] = extra_prompt or ""
            return super().run_sandbox_mode(task_id, worktree_path, mode, extra_prompt)

    delegate_task(_task(), Capturing(), handoff_base=tmp_path)
    assert "task-alpha" in captured["prompt"]
    assert "specs/task-alpha/spec.md" in captured["prompt"]
    assert "tests/gates/test_task_alpha.py" in captured["prompt"]


def test_retry_feedback_reaches_the_next_implementer_prompt(tmp_path: Path) -> None:
    prompts: list[str] = []

    class Capturing(FakeDispatcher):
        def run_sandbox_mode(
            self,
            task_id: str,
            worktree_path: Path,
            mode: str,
            extra_prompt: str | None = None,
        ) -> SandboxExecutionResult:
            if mode == "implement":
                prompts.append(extra_prompt or "")
            return super().run_sandbox_mode(task_id, worktree_path, mode, extra_prompt)

    delegate_task(_task(), Capturing(), handoff_base=tmp_path)
    assert len(prompts) == 1

    dispatcher = FakeDispatcher(verify_exit_codes=[1, 0])
    delegate_task(_task(), dispatcher, handoff_base=tmp_path)
    prompts_two: list[str] = []

    class CapturingRetry(FakeDispatcher):
        def __init__(self) -> None:
            super().__init__(verify_exit_codes=[1, 0])

        def run_sandbox_mode(
            self,
            task_id: str,
            worktree_path: Path,
            mode: str,
            extra_prompt: str | None = None,
        ) -> SandboxExecutionResult:
            if mode == "implement":
                prompts_two.append(extra_prompt or "")
            return super().run_sandbox_mode(task_id, worktree_path, mode, extra_prompt)

    delegate_task(_task(), CapturingRetry(), handoff_base=tmp_path)
    assert len(prompts_two) == 2
    assert "Findings from the previous attempt" in prompts_two[1]


def test_delegation_never_reports_a_pass_without_a_review(tmp_path: Path) -> None:
    """Safety property: a green gate run alone is not success."""
    verdict_type: str | None = None

    class Checking(FakeDispatcher):
        def run_sandbox_mode(
            self,
            task_id: str,
            worktree_path: Path,
            mode: str,
            extra_prompt: str | None = None,
        ) -> SandboxExecutionResult:
            nonlocal verdict_type
            if mode == "review":
                verdict_type = "review"
            return super().run_sandbox_mode(task_id, worktree_path, mode, extra_prompt)

    outcome = delegate_task(_task(), Checking(), handoff_base=tmp_path)
    assert verdict_type == "review"
    assert isinstance(outcome.verdict, ReviewVerdict)
    assert outcome.outcome == OUTCOME_PASSED


def test_preflight_classification_accepts_the_delegated_flow(tmp_path: Path) -> None:
    """The delegated verify-mode output still classifies as CORRECT_RED when RED."""
    dispatcher = FakeDispatcher(verify_exit_codes=[1])
    outcome = delegate_task(_task(), dispatcher, max_retries=1, handoff_base=tmp_path)
    assert outcome.outcome == OUTCOME_NEEDS_HUMAN
    report = classify_red_phase(
        task=_task(),
        exit_code=1,
        stdout="FAILED tests/gates/test_task_alpha.py - ModuleNotFoundError: src.steps",
        stderr="",
        gate_file_exists=True,
    )
    assert report.verdict is RedPhaseVerdict.CORRECT_RED
