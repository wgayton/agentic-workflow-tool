"""Unit + integration tests for Phase 3.2 red-phase gate authoring (issue #13)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from src.pipeline.gate_authoring import (
    gate_module_name,
    render_gate_source,
    verify_mapping,
)
from src.pipeline.gate_compiler import compile_task_artifacts
from src.pipeline.preflight import RedPhaseVerdict, classify_red_phase
from src.pipeline.schemas import (
    Citation,
    GateRequirement,
    ResearchBrief,
    VerifiedEquation,
    WorkflowDAG,
    WorkflowTaskNode,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _brief() -> ResearchBrief:
    return ResearchBrief(
        brief_id="brief-test",
        research_question="Test question",
        summary="Test summary",
        methodology_steps=["step"],
        equations=[
            VerifiedEquation(
                symbol="INV-TEST",
                expression_plaintext="sum(y_next) == sum(y_prev)",
                tolerance_abs=1e-12,
                tolerance_rel=1e-10,
                citation_id="test:1",
            )
        ],
        dataset_schemas=[],
        citations=[Citation(source_id="test:1", title="T", excerpt="e")],
    )


def _dag() -> WorkflowDAG:
    return WorkflowDAG(
        workflow_name="wf-test",
        brief_id="brief-test",
        tasks=[
            WorkflowTaskNode(
                task_id="task-alpha",
                title="Alpha task",
                description="Implement alpha.",
                target_files=["src/models/alpha.py"],
                gate_files=["tests/gates/test_alpha.py"],
                gates=[
                    GateRequirement(
                        gate_type="pytest",
                        target_path="tests/gates/test_alpha.py",
                        description="Alpha gates",
                    )
                ],
                required_symbols=["alpha"],
            )
        ],
    )


def test_compile_artifacts_author_gate_tests(tmp_path: Path) -> None:
    contracts = compile_task_artifacts(
        workflow=_dag(),
        brief=_brief(),
        specs_root=tmp_path / "specs",
        gates_root=tmp_path / "tests/gates",
    )
    gate_path = tmp_path / "tests/gates/test_alpha.py"  # declared in the DAG node
    assert gate_path.exists(), "gate authoring must write the task's declared gate file"
    contract = json.loads(
        (tmp_path / "specs/task-alpha/gate_contract.json").read_text(encoding="utf-8")
    )
    assert contract["required_symbols"] == ["alpha"]
    assert contracts[0].task_id == "task-alpha"
    assert verify_mapping(_dag().tasks[0], contract, gate_path.read_text()) == []


def test_authoring_is_idempotent_and_verifies_mapping(tmp_path: Path) -> None:
    compile_task_artifacts(
        workflow=_dag(),
        brief=_brief(),
        specs_root=tmp_path / "specs",
        gates_root=tmp_path / "tests/gates",
    )
    # Second run must not clobber an existing gate and must verify its mapping.
    compile_task_artifacts(
        workflow=_dag(),
        brief=_brief(),
        specs_root=tmp_path / "specs",
        gates_root=tmp_path / "tests/gates",
    )
    gate = tmp_path / "tests/gates/test_alpha.py"
    assert gate.exists()
    # A hand-mangled (vacuous) gate must be detected when regenerating.
    gate.write_text("def test_nothing() -> None:\n    pass\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unmapped contract entries"):
        compile_task_artifacts(
            workflow=_dag(),
            brief=_brief(),
            specs_root=tmp_path / "specs",
            gates_root=tmp_path / "tests/gates",
        )


def test_verify_mapping_reports_unmapped_symbols() -> None:
    contract = {
        "target_module": "src/models/alpha.py",
        "required_symbols": ["alpha", "beta"],
        "numerical_tolerances": {},
        "dataframe_contracts": {},
    }
    source = render_gate_source(_dag().tasks[0], contract)
    unmapped = verify_mapping(_dag().tasks[0], contract, source)
    assert unmapped == [], f"generated gate must map all contract entries: {unmapped}"
    assert 'contract["required_symbols"]' in source  # symbols asserted structurally
    assert gate_module_name(_dag().tasks[0]) == "test_task_alpha.py"


def test_generated_gate_is_correctly_red(tmp_path: Path) -> None:
    """The authored suite must fail with the right reason on an unimplemented target."""
    compile_task_artifacts(
        workflow=_dag(),
        brief=_brief(),
        specs_root=tmp_path / "specs",
        gates_root=tmp_path / "tests/gates",
    )
    env = {
        "PATH": "/usr/bin:/bin",
        "PYTHONPATH": str(REPO_ROOT),
        "HOME": str(tmp_path),
    }
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            str(tmp_path / "tests/gates/test_alpha.py"),
            "-x",
            "-q",
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0, "generated gate must be RED before implementation"
    assert "Red-phase gate failure" in proc.stdout + proc.stderr


@pytest.mark.parametrize(
    ("exit_code", "stdout", "stderr", "gate_exists", "expected"),
    [
        (0, "4 passed", "", True, RedPhaseVerdict.VACUOUS_GREEN),
        (5, "collected 0 items", "", True, RedPhaseVerdict.NO_TESTS_COLLECTED),
        (127, "bash: nope: command not found", "", True, RedPhaseVerdict.SCRIPT_MISSING),
        (1, "ruff: Found 2 errors", "", True, RedPhaseVerdict.STATIC_ONLY_FAILURE),
        (1, "", "no gate file at all", False, RedPhaseVerdict.GATE_FILE_MISSING),
        (
            1,
            "FAILED tests/gates/test_x.py::test_y - ModuleNotFoundError: src.models.x",
            "",
            True,
            RedPhaseVerdict.CORRECT_RED,
        ),
        (
            1,
            "FAILED test - AssertionError: something else",
            "",
            True,
            RedPhaseVerdict.UNKNOWN_FAILURE,
        ),
    ],
)
def test_preflight_classification(
    exit_code: int, stdout: str, stderr: str, gate_exists: bool, expected: RedPhaseVerdict
) -> None:
    report = classify_red_phase(
        task=_dag().tasks[0],
        exit_code=exit_code,
        stdout=stdout,
        stderr=stderr,
        gate_file_exists=gate_exists,
    )
    assert report.verdict is expected, report.detail
    if expected is RedPhaseVerdict.CORRECT_RED:
        assert report.is_correct_red
    else:
        assert not report.is_correct_red
