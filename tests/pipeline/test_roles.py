"""Tests for the role catalog, prompt rendering, handoffs and reviewer verdicts."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from src.pipeline.roles import (
    PROMPT_PLACEHOLDERS,
    ROLE_CATALOG,
    ROLE_IMPLEMENTER,
    ROLE_REVIEWER,
    ReviewVerdict,
    ReviewVerdictError,
    RoleDefinition,
    RoleDefinitionError,
    assert_unprotected,
    get_role,
    handoff_root,
    implementer_handoff_payload,
    parse_review_verdict,
    read_handoff,
    render_role_prompt,
    write_handoff,
)
from src.pipeline.schemas import GateRequirement, WorkflowTaskNode


def _task() -> WorkflowTaskNode:
    return WorkflowTaskNode(
        task_id="task-alpha",
        title="Alpha task",
        description="Implement the alpha step.",
        target_files=["src/steps/01_alpha.py"],
        gate_files=["tests/gates/test_task_alpha.py"],
        gates=[GateRequirement(gate_type="pytest", target_path="tests/gates/x", description="d")],
    )


def test_catalog_declares_only_invoked_roles() -> None:
    assert sorted(ROLE_CATALOG) == [ROLE_IMPLEMENTER, ROLE_REVIEWER]
    for role in ROLE_CATALOG.values():
        assert role.prompt_template
        assert role.sandbox_mode


def test_reviewer_is_read_only_and_produces_a_verdict() -> None:
    reviewer = get_role(ROLE_REVIEWER)
    assert reviewer.readonly_workspace is True
    assert reviewer.produces_verdict is True
    assert reviewer.sandbox_mode == "review"
    assert reviewer.pipeline_phase == "VERIFY"


def test_implementer_runs_in_the_implementation_phase() -> None:
    implementer = get_role(ROLE_IMPLEMENTER)
    assert implementer.pipeline_phase == "IMPLEMENTATION"
    assert implementer.readonly_workspace is False
    assert implementer.produces_verdict is False


def test_role_prompts_only_use_known_placeholders() -> None:
    for role in ROLE_CATALOG.values():
        from string import Formatter

        used = {field for _, field, _, _ in Formatter().parse(role.prompt_template) if field}
        assert used <= PROMPT_PLACEHOLDERS, f"{role.role_id}: {sorted(used - PROMPT_PLACEHOLDERS)}"


def test_unknown_placeholder_is_rejected() -> None:
    with pytest.raises(ValidationError, match="unknown placeholders"):
        RoleDefinition(
            role_id="bad",
            display_name="Bad",
            pipeline_phase="IMPLEMENTATION",
            sandbox_mode="implement",
            prompt_template="Hello {not_a_placeholder}",
        )


def test_verdict_role_must_be_read_only() -> None:
    with pytest.raises(ValidationError, match="not read-only"):
        RoleDefinition(
            role_id="sloppy_reviewer",
            display_name="Sloppy",
            pipeline_phase="VERIFY",
            sandbox_mode="implement",
            prompt_template="Review {task_id}",
            produces_verdict=True,
        )


def test_handoff_names_must_be_bare_file_names() -> None:
    with pytest.raises(ValidationError, match="bare file name"):
        RoleDefinition(
            role_id="sneaky",
            display_name="Sneaky",
            pipeline_phase="IMPLEMENTATION",
            sandbox_mode="implement",
            prompt_template="Do {task_id}",
            writes=["../escape.json"],
        )


def test_get_role_fails_closed_on_unknown_id() -> None:
    with pytest.raises(RoleDefinitionError, match="Unknown role"):
        get_role("nonexistent")


def test_render_role_prompt_is_deterministic_and_folds_feedback() -> None:
    role = get_role(ROLE_IMPLEMENTER)
    first = render_role_prompt(
        role,
        task=_task(),
        spec_path="specs/task-alpha/spec.md",
        contract_path="specs/task-alpha/gate_contract.json",
        gate_path="tests/gates/test_task_alpha.py",
        handoff_dir="reports/handoffs/task-alpha",
    )
    second = render_role_prompt(
        role,
        task=_task(),
        spec_path="specs/task-alpha/spec.md",
        contract_path="specs/task-alpha/gate_contract.json",
        gate_path="tests/gates/test_task_alpha.py",
        handoff_dir="reports/handoffs/task-alpha",
    )
    assert first == second
    assert "task-alpha" in first
    assert "Findings from the previous attempt" not in first

    with_feedback = render_role_prompt(
        role,
        task=_task(),
        spec_path="specs/task-alpha/spec.md",
        contract_path="specs/task-alpha/gate_contract.json",
        gate_path="tests/gates/test_task_alpha.py",
        feedback="Reviewer: INV-001 not asserted",
        constraints=["never loosen a tolerance"],
    )
    assert "Reviewer: INV-001 not asserted" in with_feedback
    assert "never loosen a tolerance" in with_feedback


def test_reviewer_prompt_demands_a_json_verdict_and_readonly() -> None:
    prompt = render_role_prompt(
        get_role(ROLE_REVIEWER),
        task=_task(),
        spec_path="specs/task-alpha/spec.md",
        contract_path="specs/task-alpha/gate_contract.json",
        gate_path="tests/gates/test_task_alpha.py",
        worktree="../worktrees/task-alpha",
    )
    assert '"verdict": "approve" | "request_changes"' in prompt
    assert "READ-ONLY" in prompt
    assert "did NOT write this" in prompt


def test_handoffs_never_land_in_protected_paths(tmp_path: Path) -> None:
    for protected in [Path("specs/task-a.json"), Path("tests/gates/t.py"), Path("tests/x.py")]:
        with pytest.raises(RoleDefinitionError, match="protected path"):
            assert_unprotected(tmp_path / protected)
    safe = assert_unprotected(tmp_path / "reports/handoffs/task-a/input.json")
    assert safe == tmp_path / "reports/handoffs/task-a/input.json"


def test_write_and_read_handoff_is_json_and_deterministic(tmp_path: Path) -> None:
    directory = handoff_root("task-alpha", base=tmp_path)
    path = write_handoff(directory, "implementer-input.json", {"b": 2, "a": 1})
    assert path == tmp_path / "task-alpha" / "implementer-input.json"
    assert read_handoff(directory, "implementer-input.json") == {"a": 1, "b": 2}
    # Byte-identical rewrite (sorted keys) keeps reruns reproducible.
    write_handoff(directory, "implementer-input.json", {"a": 1, "b": 2})
    assert json.loads(path.read_text(encoding="utf-8")) == {"a": 1, "b": 2}


def test_read_handoff_fails_closed_on_missing_or_invalid(tmp_path: Path) -> None:
    directory = tmp_path / "handoffs"
    with pytest.raises(ReviewVerdictError, match="missing"):
        read_handoff(directory, "nope.json")
    directory.mkdir(parents=True)
    (directory / "bad.json").write_text("not json", encoding="utf-8")
    with pytest.raises(ReviewVerdictError, match="not valid JSON"):
        read_handoff(directory, "bad.json")


def test_implementer_handoff_payload_carries_only_known_facts() -> None:
    payload = implementer_handoff_payload(
        _task(),
        spec_path="specs/task-alpha/spec.md",
        contract_path="specs/task-alpha/gate_contract.json",
        gate_path="tests/gates/test_task_alpha.py",
        constraints=["no NaN"],
    )
    assert payload["task_id"] == "task-alpha"
    assert payload["target_files"] == ["src/steps/01_alpha.py"]
    assert payload["constraints"] == ["no NaN"]


APPROVE_TAIL = json.dumps(
    {
        "verdict": "approve",
        "summary": "Meets the contract; gates are non-vacuous.",
        "findings": [{"severity": "note", "summary": "docstring could cite the source"}],
        "handoff_refs": ["review-verdict.json"],
    }
)


def test_parse_review_verdict_accepts_a_valid_approval() -> None:
    verdict = parse_review_verdict(f"[reviewer] reading spec\n[reviewer] done\n{APPROVE_TAIL}\n")
    assert verdict.approved is True
    assert verdict.verdict == "approve"
    assert verdict.findings[0].severity == "note"


def test_parse_review_verdict_rejects_request_changes() -> None:
    raw = "notes\n" + json.dumps(
        {
            "verdict": "request_changes",
            "summary": "INV-EXCHANGE is not asserted.",
            "findings": [
                {"severity": "blocker", "summary": "tolerance not checked", "evidence": "line 42"}
            ],
        }
    )
    verdict = parse_review_verdict(raw)
    assert verdict.approved is False
    assert verdict.findings[0].severity == "blocker"


def test_parse_review_verdict_fails_closed_on_garbage() -> None:
    for garbage in ["", "I think it looks fine", "{not json", '{"verdict": "maybe"}']:
        verdict = parse_review_verdict(garbage)
        assert verdict.approved is False, garbage
        assert verdict.findings[0].severity == "blocker"


def test_approve_with_blocking_findings_is_rejected() -> None:
    with pytest.raises(ValidationError, match="cannot carry blocker"):
        ReviewVerdict(
            verdict="approve",
            summary="fine",
            findings=[{"severity": "blocker", "summary": "actually broken"}],
        )


def test_verdict_renders_as_implementer_feedback() -> None:
    verdict = ReviewVerdict(
        verdict="request_changes",
        summary="Two problems.",
        findings=[
            {"severity": "blocker", "summary": "no conservation check", "evidence": "test line 9"}
        ],
    )
    feedback = verdict.as_feedback()
    assert "request_changes" in feedback
    assert "no conservation check" in feedback
    assert "test line 9" in feedback
