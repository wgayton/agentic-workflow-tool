"""Tests for executable research tolerances (Phase 3.2 / Phase G).

A tolerance used to reach the generated gate as a *comment*. These tests prove the
invariant vocabulary produces real assertions: the generated suite is RED for the
right reason before implementation, GREEN after a correct implementation, and RED
again against a wrong one -- so the gate is not vacuous either way.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from src.pipeline.gate_authoring import (
    executable_invariants,
    invariant_test_name,
    render_gate_source,
    verify_mapping,
)
from src.pipeline.gate_compiler import compile_task_artifacts
from src.pipeline.schemas import (
    Citation,
    GateRequirement,
    NumericalInvariant,
    ResearchBrief,
    VerifiedEquation,
    WorkflowDAG,
    WorkflowTaskNode,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _task(task_id: str = "task-alpha") -> WorkflowTaskNode:
    return WorkflowTaskNode(
        task_id=task_id,
        title="Alpha task",
        description="Implement the alpha step.",
        target_files=["src/solver.py"],
        gate_files=[f"tests/gates/test_{task_id.replace('-', '_')}.py"],
        gates=[GateRequirement(gate_type="pytest", target_path="tests/gates/x", description="d")],
    )


def _contract(kind: str, **invariant: object) -> dict[str, object]:
    entry: dict[str, object] = {"kind": kind, "entry_point": "step", "args": [[1.0, 2.0], 0.1]}
    entry.update(invariant)
    return {
        "task_id": "task-alpha",
        "title": "Alpha task",
        "target_module": "src/solver.py",
        "test_file": "tests/gates/test_task_alpha.py",
        "required_symbols": ["step"],
        "max_runtime_seconds": 60,
        "numerical_tolerances": {
            "INV-EXCHANGE": {
                "equation": "sum(y_next) == sum(y_prev)",
                "rtol": 1e-10,
                "atol": 1e-12,
                "invariant": entry,
            }
        },
        "dataframe_contracts": {},
    }


def _run_gate(source: str, tmp_path: Path, *, module_body: str | None) -> tuple[int, str]:
    """Write the generated gate plus a target module into tmp_path and run pytest."""
    (tmp_path / "specs" / "task-alpha").mkdir(parents=True, exist_ok=True)
    (tmp_path / "specs" / "task-alpha" / "gate_contract.json").write_text(
        json.dumps(_contract("conserves_total")) + "\n", encoding="utf-8"
    )
    (tmp_path / "src").mkdir(parents=True, exist_ok=True)
    (tmp_path / "src" / "__init__.py").write_text("", encoding="utf-8")
    if module_body is not None:
        (tmp_path / "src" / "solver.py").write_text(module_body, encoding="utf-8")
    (tmp_path / "tests").mkdir(exist_ok=True)
    (tmp_path / "tests" / "test_gate.py").write_text(source, encoding="utf-8")
    env = {
        "PATH": "/usr/bin:/bin",
        "PYTHONPATH": str(tmp_path),
        "HOME": str(tmp_path),
    }
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", str(tmp_path / "tests" / "test_gate.py"), "-q"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode, proc.stdout + proc.stderr


GOOD_MODULE = '''"""A minimal, correct mass-conserving step."""

from __future__ import annotations


def step(y: list[float], dt: float) -> list[float]:
    return [float(value) for value in y]
'''

BAD_MODULE = '''"""A step that does not conserve mass."""

from __future__ import annotations


def step(y: list[float], dt: float) -> list[float]:
    return [y[0] + 1.0, y[1]]
'''


def test_generated_suite_is_red_before_implementation(tmp_path: Path) -> None:
    source = render_gate_source(_task(), _contract("conserves_total"))
    code, output = _run_gate(source, tmp_path, module_body=None)
    assert code != 0
    assert "Red-phase gate failure" in output


def test_generated_suite_is_green_with_a_correct_implementation(tmp_path: Path) -> None:
    source = render_gate_source(_task(), _contract("conserves_total"))
    code, output = _run_gate(source, tmp_path, module_body=GOOD_MODULE)
    assert code == 0, output


def test_generated_suite_is_red_against_a_wrong_implementation(tmp_path: Path) -> None:
    """The assertion must be real: a non-conserving step fails it."""
    source = render_gate_source(_task(), _contract("conserves_total"))
    code, output = _run_gate(source, tmp_path, module_body=BAD_MODULE)
    assert code != 0
    assert "total drifted" in output


def test_approximates_asserts_the_expected_value(tmp_path: Path) -> None:
    contract = _contract("approximates", expected=[3.0, 3.0])
    source = render_gate_source(_task(), contract)
    assert "np.testing.assert_allclose" in source
    code, output = _run_gate(source, tmp_path, module_body=GOOD_MODULE)
    assert code != 0  # GOOD_MODULE returns [1.0, 2.0], not [3.0, 3.0]
    assert "Mismatched elements" in output or "Not equal to tolerance" in output


def test_approximates_passes_with_the_expected_value(tmp_path: Path) -> None:
    contract = _contract("approximates", expected=[1.0, 2.0])
    source = render_gate_source(_task(), contract)
    code, output = _run_gate(source, tmp_path, module_body=GOOD_MODULE)
    assert code == 0, output


def test_all_non_negative_fails_on_a_negative_result(tmp_path: Path) -> None:
    contract = _contract("all_non_negative")
    source = render_gate_source(_task(), contract)
    code, output = _run_gate(
        source,
        tmp_path,
        module_body="def step(y, dt):\n    return [-1.0, 2.0]\n",
    )
    assert code != 0
    assert "negative values" in output


def test_free_text_tolerance_documents_but_does_not_assert() -> None:
    contract = _contract("conserves_total")
    del contract["numerical_tolerances"]["INV-EXCHANGE"]["invariant"]  # type: ignore[union-attr]
    source = render_gate_source(_task(), contract)

    assert executable_invariants(contract) == []
    assert "def test_invariant_" not in source
    assert "# No executable invariants were declared" in source
    # The marker check still gives a non-vacuous RED (module must exist).
    assert "test_contract_markers_present" in source


def test_verify_mapping_flags_a_missing_invariant_test() -> None:
    contract = _contract("conserves_total")
    source = render_gate_source(_task(), contract)
    assert verify_mapping(_task(), contract, source) == []

    stripped = source.replace(
        "def test_invariant_INV_EXCHANGE_conserves_total", "def test_invariant_disabled"
    )
    unmapped = verify_mapping(_task(), contract, stripped)
    assert "executable invariant not asserted: INV-EXCHANGE" in unmapped


def test_generated_module_is_valid_python_for_every_kind() -> None:
    for kind in [
        "approximates",
        "conserves_total",
        "conserves_row_totals",
        "all_finite",
        "all_non_negative",
    ]:
        contract = _contract(kind, expected=[1.0, 2.0])
        source = render_gate_source(_task(), contract)
        ast.parse(source)  # the generated suite must always compile
        assert f"def test_invariant_INV_EXCHANGE_{kind}" in source


def test_invariant_rejects_non_literal_values() -> None:
    with pytest.raises(ValidationError, match="JSON literals"):
        NumericalInvariant(kind="all_finite", entry_point="step", args=[object()])
    with pytest.raises(ValidationError, match="identifier"):
        NumericalInvariant(kind="all_finite", entry_point="not-an-identifier")


def test_approximates_requires_an_expected_value() -> None:
    with pytest.raises(ValidationError, match="requires an 'expected'"):
        NumericalInvariant(kind="approximates", entry_point="step", args=[1.0])


def test_invariant_test_names_are_stable_and_safe() -> None:
    assert invariant_test_name("INV-EXCHANGE", "conserves_total") == (
        "test_invariant_INV_EXCHANGE_conserves_total"
    )
    assert invariant_test_name("INV 1/2.A", "all_finite") == "test_invariant_INV_1_2_A_all_finite"


def test_contract_and_gate_carry_the_invariant_end_to_end(tmp_path: Path) -> None:
    """Brief -> contract -> generated gate: the invariant survives the whole trip."""
    brief = ResearchBrief(
        brief_id="queue-brief-001",
        research_question="q",
        summary="s",
        methodology_steps=["Implement the deterministic mass-conserving exchange step."],
        equations=[
            VerifiedEquation(
                symbol="INV-EXCHANGE",
                expression_plaintext="sum(y_next) == sum(y_prev)",
                tolerance_abs=1e-12,
                tolerance_rel=1e-10,
                citation_id="queue:note-1",
                invariant=NumericalInvariant(
                    kind="conserves_total",
                    entry_point="step",
                    args=[[1.0, 2.0], 0.1],
                ),
            )
        ],
        citations=[Citation(source_id="queue:note-1", title="t", excerpt="e")],
    )
    dag = WorkflowDAG(
        workflow_name="wf",
        brief_id=brief.brief_id,
        tasks=[_task("task-queue-brief-001-s01-implement-the-deterministic")],
    )
    contracts = compile_task_artifacts(
        workflow=dag,
        brief=brief,
        specs_root=tmp_path / "specs",
        gates_root=tmp_path / "tests/gates",
    )
    stored = json.loads(
        (tmp_path / "specs" / dag.tasks[0].task_id / "gate_contract.json").read_text(
            encoding="utf-8"
        )
    )
    assert stored["numerical_tolerances"]["INV-EXCHANGE"]["invariant"]["kind"] == "conserves_total"

    gate = tmp_path / "tests/gates/test_task_queue_brief_001_s01_implement_the_deterministic.py"
    source = gate.read_text(encoding="utf-8")
    assert "def test_invariant_INV_EXCHANGE_conserves_total" in source
    assert "sum(y_next) == sum(y_prev)" in source
    assert contracts[0].numerical_tolerances["INV-EXCHANGE"]["invariant"]["entry_point"] == "step"


def test_repo_generated_gates_stay_ruff_clean() -> None:
    """A generated suite lands in tests/gates/, so CI's `ruff check src/ tests/` must pass on it.

    The file is linted from inside the repo (a temp dir under tests/), because that is the
    only place the repo's isort config applies -- linting a bare temp dir uses ruff's
    defaults and produces false I001 findings on the first-party import.
    """
    import shutil

    source = render_gate_source(_task(), _contract("conserves_total"))
    scratch = REPO_ROOT / "tests" / "_generated_lintcheck"
    scratch.mkdir(parents=True, exist_ok=True)
    try:
        target = scratch / "test_generated_gate.py"
        target.write_text(source, encoding="utf-8")
        proc = subprocess.run(
            ["ruff", "check", "tests/_generated_lintcheck"],
            capture_output=True,
            text=True,
            check=False,
            cwd=REPO_ROOT,
        )
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
