"""Tests for deterministic research-brief -> task DAG decomposition (Phase 2.2).

The decomposer replaces the old fixed two-node template: every methodology step,
verified equation and dataset schema of a brief must be represented as at least
one task, deterministically, with disjoint file ownership.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from src.pipeline.gate_compiler import compile_task_artifacts
from src.pipeline.schemas import (
    DatasetSchemaSpec,
    GateRequirement,
    ResearchBrief,
    VerifiedEquation,
    WorkflowDAG,
    WorkflowTaskNode,
)
from src.pipeline.task_decomposer import (
    DecompositionError,
    _validate_coverage,
    decompose_research_brief,
    gate_path_for,
    slugify,
)

TASK_ID_PATTERN = re.compile(r"^task-[a-z0-9-]+$")

QUEUE_BRIEF = {
    "brief_id": "queue-brief-001",
    "research_question": "Implement a two-compartment mass-conserving exchange model.",
    "summary": "Dataset contract plus a mass-conserving exchange solver.",
    "methodology_steps": [
        "Define the simulation_state DataFrame contract (dtypes, invariants) and a loader.",
        "Implement a deterministic mass-conserving exchange step (sum(y_next) == sum(y_prev)).",
    ],
    "equations": [
        {
            "symbol": "INV-EXCHANGE",
            "expression_plaintext": "sum(y_next) == sum(y_prev)",
            "variables": {"y": "compartment masses"},
            "tolerance_abs": 1e-12,
            "tolerance_rel": 1e-10,
            "citation_id": "queue:note-1",
        }
    ],
    "dataset_schemas": [
        {
            "dataset_name": "simulation_state",
            "format": "parquet",
            "columns": {"step": "int64", "state_a": "float64", "state_b": "float64"},
            "invariants": ["state_a >= 0", "total_mass == state_a + state_b"],
        }
    ],
    "citations": [
        {"source_id": "queue:note-1", "title": "Note", "excerpt": "Skew-symmetric flux."}
    ],
    "negative_constraints": [],
}


def _brief(**overrides: object) -> ResearchBrief:
    payload = {**QUEUE_BRIEF, **overrides}
    return ResearchBrief.model_validate(payload)


def _steps(count: int) -> list[str]:
    return [
        f"Implement methodology step number {index} of the method." for index in range(1, count + 1)
    ]


def _equations(*symbols: str) -> list[VerifiedEquation]:
    return [
        VerifiedEquation(
            symbol=symbol,
            expression_plaintext=f"total({symbol}) == total_previous({symbol})",
            tolerance_abs=1e-12,
            tolerance_rel=1e-10,
            citation_id="queue:note-1",
        )
        for symbol in symbols
    ]


def _step_tasks(dag: WorkflowDAG) -> list[WorkflowTaskNode]:
    """Tasks implementing a methodology step (the integration node claims every marker)."""
    return [
        t
        for t in dag.tasks
        if not t.task_id.endswith("-integrate")
        and any(entry.startswith("methodology_step[") for entry in t.derived_from)
    ]


def _data_tasks(dag: WorkflowDAG) -> list[WorkflowTaskNode]:
    """Tasks implementing a dataset contract."""
    return [t for t in dag.tasks if t.target_files[0].startswith("src/data/")]


def test_every_methodology_step_becomes_a_task() -> None:
    brief = _brief(methodology_steps=_steps(5), equations=[])
    dag = decompose_research_brief(brief)

    step_markers = {
        entry
        for task in dag.tasks
        for entry in task.derived_from
        if entry.startswith("methodology_step[")
    }
    assert step_markers == {f"methodology_step[{index}]" for index in range(1, 6)}
    step_tasks = [t for t in _step_tasks(dag)]
    assert len(step_tasks) == 5


def test_every_equation_is_claimed_by_a_task() -> None:
    brief = _brief(equations=_equations("INV-EXCHANGE", "INV-OTHER"))
    dag = decompose_research_brief(brief)

    claimed = {
        entry.removeprefix("equation:")
        for task in dag.tasks
        for entry in task.derived_from
        if entry.startswith("equation:")
    }
    assert claimed == {"INV-EXCHANGE", "INV-OTHER"}


def test_every_dataset_schema_becomes_a_task() -> None:
    brief = _brief(
        dataset_schemas=[
            DatasetSchemaSpec(
                dataset_name="simulation_state",
                format="parquet",
                columns={"step": "int64"},
                invariants=[],
            ),
            DatasetSchemaSpec(
                dataset_name="calibration_readings",
                format="csv",
                columns={"sensor_id": "string"},
                invariants=[],
            ),
        ],
    )
    dag = decompose_research_brief(brief)

    data_tasks = _data_tasks(dag)
    assert len(data_tasks) == 2
    owned = [t.target_files[0] for t in data_tasks]
    assert owned == ["src/data/simulation-state.py", "src/data/calibration-readings.py"]


def test_equation_attaches_to_the_step_that_names_it() -> None:
    brief = _brief(
        methodology_steps=[
            "Set up the coordinate system and units.",
            "Implement the INV-EXCHANGE exchange update.",
            "Write the trajectory output routine.",
        ],
        equations=_equations("INV-EXCHANGE"),
    )
    dag = decompose_research_brief(brief)

    owning = [task for task in _step_tasks(dag) if "equation:INV-EXCHANGE" in task.derived_from]
    assert len(owning) == 1
    assert "INV-EXCHANGE" in owning[0].description
    assert owning[0].task_id.endswith("s02-implement-the-inv-exchange-exchange-update")


def test_equation_no_step_names_falls_back_to_the_final_step() -> None:
    brief = _brief(
        methodology_steps=["Prepare the solver inputs.", "Run the solver."],
        equations=_equations("INV-UNNAMED"),
    )
    dag = decompose_research_brief(brief)

    final_steps = [t for t in _step_tasks(dag) if t.task_id.endswith("s02-run-the-solver")]
    assert final_steps, "expected the final step task to exist"
    assert "equation:INV-UNNAMED" in final_steps[0].derived_from


def test_step_task_depends_on_the_dataset_contract_it_names() -> None:
    dag = decompose_research_brief(_brief())

    data_task = next(t for t in dag.tasks if t.task_id.endswith("data-simulation-state"))
    step_one = next(t for t in dag.tasks if "methodology_step[1]" in t.derived_from)
    assert data_task.task_id in step_one.depends_on


def test_steps_are_chained_in_brief_order() -> None:
    dag = decompose_research_brief(_brief(methodology_steps=_steps(3), equations=[]))

    step_tasks = sorted(_step_tasks(dag), key=lambda t: t.task_id)
    assert len(step_tasks) == 3
    assert step_tasks[0].depends_on == []
    assert [t.depends_on for t in step_tasks[1:]] == [
        [step_tasks[0].task_id],
        [step_tasks[1].task_id],
    ]


def test_integration_task_depends_on_every_other_task() -> None:
    dag = decompose_research_brief(_brief())
    integration = next(t for t in dag.tasks if t.task_id.endswith("-integrate"))

    assert set(integration.depends_on) == {t.task_id for t in dag.tasks if t is not integration}
    assert integration.target_files == ["src/integration/queue-brief-001.py"]


def test_single_task_dag_gets_no_integration_task() -> None:
    dag = decompose_research_brief(
        _brief(
            methodology_steps=["Implement the only step of this method."],
            equations=[],
            dataset_schemas=[],
        )
    )
    assert len(dag.tasks) == 1
    assert not any(t.task_id.endswith("-integrate") for t in dag.tasks)


def test_decomposition_is_deterministic() -> None:
    brief = _brief()
    assert (
        decompose_research_brief(brief).model_dump() == decompose_research_brief(brief).model_dump()
    )


def test_task_ids_match_the_schema_pattern_and_are_unique() -> None:
    brief = _brief(
        methodology_steps=_steps(4),
        equations=_equations("INV-A", "INV-B"),
        dataset_schemas=[
            DatasetSchemaSpec(dataset_name="alpha", format="csv", columns={"a": "int64"}),
            DatasetSchemaSpec(dataset_name="Beta_2", format="parquet", columns={"b": "float64"}),
        ],
    )
    dag = decompose_research_brief(brief)

    ids = [t.task_id for t in dag.tasks]
    assert len(set(ids)) == len(ids)
    for task_id in ids:
        assert TASK_ID_PATTERN.match(task_id), task_id


def test_ownership_is_disjoint_and_enforced() -> None:
    dag = decompose_research_brief(_brief(methodology_steps=_steps(3), equations=[]))

    owners: dict[str, str] = {}
    for task in dag.tasks:
        for path in task.target_files:
            assert path not in owners, f"{path} claimed by {owners.get(path)} and {task.task_id}"
            owners[path] = task.task_id

    # Two tasks claiming the same file must be rejected by the DAG schema.
    with pytest.raises(ValidationError, match="claimed by both"):
        WorkflowDAG(
            workflow_name="wf-conflict",
            brief_id="brief-test",
            tasks=[
                WorkflowTaskNode(
                    task_id="task-a",
                    title="A",
                    description="A",
                    target_files=["src/shared.py"],
                    gate_files=["tests/gates/test_a.py"],
                    gates=[GateRequirement(gate_type="pytest", target_path="t", description="d")],
                ),
                WorkflowTaskNode(
                    task_id="task-b",
                    title="B",
                    description="B",
                    target_files=["src/shared.py"],
                    gate_files=["tests/gates/test_b.py"],
                    gates=[GateRequirement(gate_type="pytest", target_path="t", description="d")],
                ),
            ],
        )


def test_identically_worded_steps_get_distinct_tasks_and_files() -> None:
    """Identical step text must still yield unique ids and unique modules."""
    dag = decompose_research_brief(_brief(methodology_steps=["Do the thing."] * 3, equations=[]))

    step_tasks = _step_tasks(dag)
    assert len(step_tasks) == 3
    assert [t.task_id.removeprefix("task-queue-brief-001-") for t in step_tasks] == [
        "s01-do-the-thing",
        "s02-do-the-thing",
        "s03-do-the-thing",
    ]
    assert [t.target_files[0] for t in step_tasks] == [
        "src/steps/01_do-the-thing.py",
        "src/steps/02_do-the-thing.py",
        "src/steps/03_do-the-thing.py",
    ]


def test_brief_ids_are_slugified_safely() -> None:
    brief = _brief(brief_id="Queue_Brief 001/IV", methodology_steps=["Only step."], equations=[])
    dag = decompose_research_brief(brief)

    for task in dag.tasks:
        assert TASK_ID_PATTERN.match(task.task_id), task.task_id
    assert dag.tasks[-1].task_id.endswith("-integrate")


def test_coverage_validator_fails_closed_when_output_is_dropped() -> None:
    brief = _brief()
    dag = decompose_research_brief(brief)

    def _drop_equation(task: WorkflowTaskNode) -> WorkflowTaskNode:
        return task.model_copy(
            update={
                "derived_from": [
                    entry for entry in task.derived_from if entry != "equation:INV-EXCHANGE"
                ]
            }
        )

    stripped = WorkflowDAG(
        workflow_name=dag.workflow_name,
        brief_id=dag.brief_id,
        tasks=[_drop_equation(task) for task in dag.tasks],
    )
    with pytest.raises(DecompositionError, match="verified equation 'INV-EXCHANGE'"):
        _validate_coverage(brief, stripped)


def test_gate_paths_follow_the_task_id_convention() -> None:
    assert gate_path_for("task-a-b") == "tests/gates/test_task_a_b.py"


def test_slugify_clips_on_token_boundaries() -> None:
    assert slugify("Define the simulation_state DataFrame contract (dtypes)", max_len=30) == (
        "define-the-simulation-state"
    )
    assert slugify("   ") == "item"


def test_decomposed_contracts_are_scoped_to_owned_research_output(tmp_path: Path) -> None:
    """Each task's contract carries only the equations/datasets it implements."""
    brief = _brief(
        methodology_steps=[
            "Define the simulation_state contract.",
            "Implement the INV-EXCHANGE exchange update.",
        ],
        equations=_equations("INV-EXCHANGE"),
    )
    contracts = compile_task_artifacts(
        workflow=decompose_research_brief(brief),
        brief=brief,
        specs_root=tmp_path / "specs",
        gates_root=tmp_path / "tests/gates",
        author_gates=False,
    )

    by_id = {c.task_id: c for c in contracts}
    data_task = next(tid for tid in by_id if "data-simulation-state" in tid)
    step_two = next(tid for tid in by_id if "s02-implement" in tid)

    assert by_id[data_task].numerical_tolerances == {}
    assert set(by_id[data_task].dataframe_contracts) == {"simulation_state"}
    # The step consumes the dataset contract of its ancestor but owns no equation
    # set of its own beyond INV-EXCHANGE.
    assert set(by_id[step_two].numerical_tolerances) == {"INV-EXCHANGE"}
    assert set(by_id[step_two].dataframe_contracts) == {"simulation_state"}


def test_hand_authored_tasks_inherit_the_full_brief_contract(tmp_path: Path) -> None:
    """Nodes without declared provenance keep the legacy (unscoped) contract."""
    brief = _brief()
    dag = WorkflowDAG(
        workflow_name="wf-legacy",
        brief_id=brief.brief_id,
        tasks=[
            WorkflowTaskNode(
                task_id="task-legacy",
                title="Legacy node",
                description="Hand-authored node.",
                target_files=["src/legacy.py"],
                gate_files=["tests/gates/test_legacy.py"],
                gates=[GateRequirement(gate_type="pytest", target_path="t", description="d")],
            )
        ],
    )
    contracts = compile_task_artifacts(
        workflow=dag,
        brief=brief,
        specs_root=tmp_path / "specs",
        gates_root=tmp_path / "tests/gates",
        author_gates=False,
    )
    assert set(contracts[0].numerical_tolerances) == {"INV-EXCHANGE"}
    assert set(contracts[0].dataframe_contracts) == {"simulation_state"}


def test_spec_markdown_records_research_provenance(tmp_path: Path) -> None:
    brief = _brief()
    compile_task_artifacts(
        workflow=decompose_research_brief(brief),
        brief=brief,
        specs_root=tmp_path / "specs",
        gates_root=tmp_path / "tests/gates",
        author_gates=False,
    )
    step_spec = next(
        (tmp_path / "specs").glob("*/spec.md"),
        None,
    )
    assert step_spec is not None
    text = step_spec.read_text(encoding="utf-8")
    assert "## Research Provenance" in text
    assert "## Required Symbols" in text


def test_decomposed_gate_suite_is_correctly_red_before_implementation(tmp_path: Path) -> None:
    """Decomposed tasks must unlock implementation with a CORRECT_RED pre-flight."""
    import subprocess
    import sys

    from src.pipeline.preflight import RedPhaseVerdict, classify_red_phase

    brief = _brief()
    dag = decompose_research_brief(brief)
    compile_task_artifacts(
        workflow=dag,
        brief=brief,
        specs_root=tmp_path / "specs",
        gates_root=tmp_path / "tests/gates",
    )
    gate = (
        tmp_path
        / "tests/gates/test_task_queue_brief_001_s02_implement_a_deterministic_mass_conserving.py"
    )
    assert gate.exists()

    env = {
        "PATH": "/usr/bin:/bin",
        "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
        "HOME": str(tmp_path),
    }
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", str(gate), "-q"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    task = next(t for t in dag.tasks if "s02-implement" in t.task_id)
    report = classify_red_phase(
        task=task,
        exit_code=proc.returncode,
        stdout=proc.stdout,
        stderr=proc.stderr,
        gate_file_exists=True,
    )
    assert report.verdict is RedPhaseVerdict.CORRECT_RED, report.detail


def test_generated_gate_for_a_task_without_equations_is_not_self_defeating(tmp_path: Path) -> None:
    """A step with no verified equation must still be RED-before, GREEN-after."""
    brief = _brief(
        methodology_steps=["Implement the output writer only."],
        equations=[],
        dataset_schemas=[],
    )
    dag = decompose_research_brief(brief)
    compile_task_artifacts(
        workflow=dag,
        brief=brief,
        specs_root=tmp_path / "specs",
        gates_root=tmp_path / "tests/gates",
    )
    gate = (
        tmp_path / "tests/gates/test_task_queue_brief_001_s01_implement_the_output_writer_only.py"
    )
    assert gate.exists()
    source = gate.read_text(encoding="utf-8")
    assert "contract declares no tolerances" not in source
    contract = json.loads(
        (tmp_path / "specs" / dag.tasks[0].task_id / "gate_contract.json").read_text(
            encoding="utf-8"
        )
    )
    assert contract["numerical_tolerances"] == {}
    assert contract["dataframe_contracts"] == {}
