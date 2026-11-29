"""Deterministic decomposition of a validated ``ResearchBrief`` into a task DAG.

Phase 2.2 is where the *output of scientific research* becomes dispatchable work.
The original planner emitted a fixed two-node template (``task-data-schema`` +
``task-core-solver``) and ignored ``ResearchBrief.methodology_steps`` entirely, so
a brief describing an eight-step method still produced two tasks and most of the
research output was never represented as work.

This decomposer is **deterministic and structural** -- no LLM call, no invented
content (AGENTS.md rule 5):

* one task per ``dataset_schemas`` entry (a dataset-contract task),
* one task per ``methodology_steps`` entry, chained in the order the method
  states them, each also depending on every dataset-contract task whose dataset
  the step text names,
* one integration task depending on every other node when the DAG is wider than
  a single task,
* every ``equations`` entry attached to the step whose text names it (by symbol
  or by expression), otherwise to the final step, so no verified equation is
  silently dropped.

Every generated node records its research provenance in ``derived_from``
(``methodology_step[2]``, ``equation:INV-EXCHANGE``, ``dataset:simulation_state``)
and claims **disjoint** ``target_files`` under the ``src/`` layout convention
documented in ``docs/02``, so tasks can later be dispatched and merged in
parallel without file conflicts.

Function symbols are deliberately **not** invented here: names, signatures and
shapes are a spec-authoring decision made once the equations, dtypes and
interfaces are known (Phase 3), so ``required_symbols`` starts empty.
"""

from __future__ import annotations

import re
from typing import Final

from src.pipeline.schemas import (
    DatasetSchemaSpec,
    GateRequirement,
    ResearchBrief,
    VerifiedEquation,
    WorkflowDAG,
    WorkflowTaskNode,
)

#: Maximum length of a generated slug component (keeps branches/paths readable).
MAX_SLUG_LEN: Final = 48
#: Words of a methodology step used to build its slug and short title.
MAX_STEP_WORDS: Final = 6
#: Maximum length of a dataset-name slug component.
MAX_DATASET_SLUG_LEN: Final = 24


class DecompositionError(RuntimeError):
    """Raised when a brief cannot be decomposed into a complete, valid task DAG."""


def _clip_tokens(tokens: list[str], max_len: int) -> str:
    """Join tokens with ``-`` without exceeding ``max_len`` (never mid-token)."""
    parts: list[str] = []
    length = 0
    for token in tokens:
        extra = len(token) + (1 if parts else 0)
        if length + extra > max_len:
            break
        parts.append(token)
        length += extra
    return "-".join(parts)


def slugify(text: str, *, max_len: int = MAX_SLUG_LEN) -> str:
    """Return a lowercase ``[a-z0-9-]`` slug for ``text`` (empty input -> ``item``).

    Clipping happens on token boundaries so generated ids stay readable; a single
    token longer than ``max_len`` is truncated as a last resort.
    """
    tokens = [token for token in re.split(r"[^A-Za-z0-9]+", text.lower()) if token]
    slug = _clip_tokens(tokens, max_len) or "".join(tokens)[:max_len]
    slug = slug.strip("-")
    return slug or "item"


def gate_path_for(task_id: str) -> str:
    """Gate test path for ``task_id`` under the ``tests/gates`` convention."""
    return f"tests/gates/test_{task_id.replace('-', '_')}.py"


def _step_slug(step: str) -> str:
    """Slug a methodology step from its first significant words."""
    return slugify(" ".join(step.split()[:MAX_STEP_WORDS]))


def _first_line(step: str, limit: int = 64) -> str:
    """First line of a step, clipped to ``limit`` characters on a word boundary."""
    lines = [line for line in step.splitlines() if line.strip()]
    text = lines[0] if lines else ""
    if len(text) <= limit:
        return text
    words: list[str] = []
    length = 0
    for word in text.split():
        extra = len(word) + (1 if words else 0)
        if length + extra > limit:
            break
        words.append(word)
        length += extra
    return " ".join(words) + "..." if words else text[:limit]


def _mentions(text: str, *needles: str) -> bool:
    """True when any non-empty needle appears in ``text`` (case-insensitive)."""
    haystack = text.lower()
    return any(needle and needle.lower() in haystack for needle in needles)


class _IdRegistry:
    """Hands out deterministic, unique ``task-*`` identifiers."""

    def __init__(self) -> None:
        self._seen: set[str] = set()

    def claim(self, candidate: str) -> str:
        unique = candidate
        suffix = 2
        while unique in self._seen:
            unique = f"{candidate}-{suffix}"
            suffix += 1
        self._seen.add(unique)
        return unique


def _data_task(
    slug: str,
    dataset: DatasetSchemaSpec,
    registry: _IdRegistry,
) -> WorkflowTaskNode:
    """Build the dataset-contract task for one ``DatasetSchemaSpec``."""
    dataset_slug = slugify(dataset.dataset_name, max_len=MAX_DATASET_SLUG_LEN)
    task_id = registry.claim(f"task-{slug}-data-{dataset_slug}")
    module = f"src/data/{dataset_slug}.py"
    gate_path = gate_path_for(task_id)
    columns = ", ".join(f"{name}: {dtype}" for name, dtype in dataset.columns.items())
    invariants = ", ".join(dataset.invariants) or "none declared"
    return WorkflowTaskNode(
        task_id=task_id,
        title=f"Dataset contract: {dataset.dataset_name} ({dataset.format})",
        description=(
            f"Implement the Pandera schema and validated loader for the "
            f"'{dataset.dataset_name}' dataset ({dataset.format}).\n"
            f"Columns: {columns}.\n"
            f"Declared invariants: {invariants}."
        ),
        depends_on=[],
        target_files=[module],
        gate_files=[gate_path],
        gates=[
            GateRequirement(
                gate_type="pandera",
                target_path=gate_path,
                description=(
                    f"Validate {dataset.dataset_name} column dtypes, nullability "
                    "and declared invariants."
                ),
            ),
            GateRequirement(
                gate_type="mypy",
                target_path=module,
                description="Enforce strict static typing on the contract module.",
            ),
        ],
        derived_from=[f"dataset:{dataset.dataset_name}"],
    )


def _step_task(
    slug: str,
    index: int,
    total: int,
    step: str,
    equations: list[VerifiedEquation],
    upstream: list[WorkflowTaskNode],
    negative_constraints: list[str],
    registry: _IdRegistry,
) -> WorkflowTaskNode:
    """Build the implementation task for one methodology step."""
    task_id = registry.claim(f"task-{slug}-s{index:02d}-{_step_slug(step)}")
    module = f"src/steps/{index:02d}_{_step_slug(step)}.py"
    gate_path = gate_path_for(task_id)

    detail = [f"Methodology step {index} of {total}: {step}"]
    if equations:
        rendered = "\n".join(
            f"- {equation.symbol}: {equation.expression_plaintext} "
            f"(rtol={equation.tolerance_rel}, atol={equation.tolerance_abs}, "
            f"citation={equation.citation_id})"
            for equation in equations
        )
        detail.append(f"Verified equations this step must implement:\n{rendered}")
    if upstream:
        detail.append(
            "Upstream modules this step builds on:\n"
            + "\n".join(f"- {t.title} ({', '.join(t.target_files)})" for t in upstream)
        )
    if negative_constraints:
        detail.append(
            "Prior failure constraints (Hindsight) to respect:\n"
            + "\n".join(f"- {constraint}" for constraint in negative_constraints)
        )

    return WorkflowTaskNode(
        task_id=task_id,
        title=f"Step {index}/{total}: {_first_line(step)}",
        description="\n\n".join(detail),
        depends_on=[t.task_id for t in upstream],
        target_files=[module],
        gate_files=[gate_path],
        gates=[
            GateRequirement(
                gate_type="pytest",
                target_path=gate_path,
                description="Verify the step against its analytical benchmarks and tolerances.",
            ),
            GateRequirement(
                gate_type="hypothesis",
                target_path=gate_path,
                description="Fuzz conservation laws, positivity and boundary stability.",
            ),
            GateRequirement(
                gate_type="ruff",
                target_path=module,
                description="Enforce Ruff lint and formatting rules.",
            ),
        ],
        derived_from=[f"methodology_step[{index}]"]
        + [f"equation:{equation.symbol}" for equation in equations],
    )


def _integration_task(
    slug: str,
    upstream: list[WorkflowTaskNode],
    registry: _IdRegistry,
) -> WorkflowTaskNode:
    """Build the assembly task that wires every implemented module together."""
    task_id = registry.claim(f"task-{slug}-integrate")
    module = f"src/integration/{slug}.py"
    gate_path = gate_path_for(task_id)
    provenance = sorted({entry for task in upstream for entry in task.derived_from})
    return WorkflowTaskNode(
        task_id=task_id,
        title=f"Integrate the {slug} workflow",
        description=(
            "Assemble the decomposed methodology into a single runnable entry point "
            "over the upstream step and dataset-contract modules.\n\n"
            "Upstream modules:\n"
            + "\n".join(f"- {t.title} ({', '.join(t.target_files)})" for t in upstream)
        ),
        depends_on=[t.task_id for t in upstream],
        target_files=[module],
        gate_files=[gate_path],
        gates=[
            GateRequirement(
                gate_type="pytest",
                target_path=gate_path,
                description="End-to-end run over the assembled workflow.",
            ),
            GateRequirement(
                gate_type="mypy",
                target_path=module,
                description="Enforce strict static typing on the entry point.",
            ),
            GateRequirement(
                gate_type="ruff",
                target_path=module,
                description="Enforce Ruff lint and formatting rules.",
            ),
        ],
        derived_from=provenance,
    )


def _attach_equations(brief: ResearchBrief) -> dict[int, list[VerifiedEquation]]:
    """Map 1-based methodology-step index -> equations the step must implement.

    An equation is attached to the first step whose text names its symbol or its
    expression; equations that no step names fall to the final step, so nothing
    is dropped.
    """
    steps = brief.methodology_steps
    attached: dict[int, list[VerifiedEquation]] = {index: [] for index in range(1, len(steps) + 1)}
    for equation in brief.equations:
        target_index = len(steps)
        for index, step in enumerate(steps, start=1):
            if _mentions(step, equation.symbol, equation.expression_plaintext):
                target_index = index
                break
        attached[target_index].append(equation)
    return attached


def _validate_coverage(brief: ResearchBrief, dag: WorkflowDAG) -> None:
    """Fail closed when research output is not fully represented as tasks."""
    provenance = {entry for task in dag.tasks for entry in task.derived_from}

    for index in range(1, len(brief.methodology_steps) + 1):
        marker = f"methodology_step[{index}]"
        if marker not in provenance:
            raise DecompositionError(f"Decomposition dropped {marker}: no task claims it")
    for equation in brief.equations:
        if f"equation:{equation.symbol}" not in provenance:
            raise DecompositionError(
                f"Decomposition dropped verified equation '{equation.symbol}': no task claims it"
            )
    for dataset in brief.dataset_schemas:
        if f"dataset:{dataset.dataset_name}" not in provenance:
            raise DecompositionError(
                f"Decomposition dropped dataset schema '{dataset.dataset_name}': no task claims it"
            )


def _dataset_names_of(task: WorkflowTaskNode) -> list[str]:
    """Dataset names a task claims in its provenance (its ``dataset:`` markers)."""
    return [
        entry.removeprefix("dataset:")
        for entry in task.derived_from
        if entry.startswith("dataset:")
    ]


def decompose_research_brief(
    brief: ResearchBrief,
    *,
    brief_slug: str | None = None,
) -> WorkflowDAG:
    """Decompose a validated ``ResearchBrief`` into an acyclic ``WorkflowDAG``.

    Deterministic: the same brief always yields the same DAG (same task ids,
    edges and target files), which is what keeps issue creation and artifact
    generation idempotent. Fails closed with :class:`DecompositionError` if any
    methodology step, verified equation or dataset schema would be left without
    a task.

    A brief that lists a dataset schema *and* a methodology step describing the
    same schema yields both a dataset task and that step task: the step task
    depends on the contract task and builds the consuming code. Redundant work
    is preferable to silently dropping research output; consolidation is a
    spec-authoring decision, not a structural guess.
    """
    slug = brief_slug or slugify(brief.brief_id, max_len=32)
    registry = _IdRegistry()

    tasks: list[WorkflowTaskNode] = []
    for dataset in brief.dataset_schemas:
        tasks.append(_data_task(slug, dataset, registry))

    attached = _attach_equations(brief)
    total_steps = len(brief.methodology_steps)
    dataset_tasks = list(tasks)
    step_tasks: list[WorkflowTaskNode] = []
    for index, step in enumerate(brief.methodology_steps, start=1):
        upstream_data = [
            task
            for task in dataset_tasks
            if any(_mentions(step, name) for name in _dataset_names_of(task))
        ]
        task = _step_task(
            slug=slug,
            index=index,
            total=total_steps,
            step=step,
            equations=attached[index],
            upstream=[*step_tasks[-1:], *upstream_data],
            negative_constraints=brief.negative_constraints,
            registry=registry,
        )
        step_tasks.append(task)
        tasks.append(task)

    if len(tasks) > 1:
        tasks.append(_integration_task(slug, list(tasks), registry))

    dag = WorkflowDAG(
        workflow_name=f"workflow-{slug}",
        brief_id=brief.brief_id,
        hindsight_bank_id="sci-pipeline",
        tasks=tasks,
    )
    _validate_coverage(brief, dag)
    return dag
