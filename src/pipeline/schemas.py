"""Pydantic v2 contract schemas for Phase 2 Research & DAG Planning."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


class Citation(BaseModel):
    source_id: str = Field(..., description="arXiv ID, DOI, PubMed ID, or canonical URL")
    title: str
    authors: list[str] = Field(default_factory=list)
    year: int | None = None
    excerpt: str = Field(..., description="Verified supporting claim or derivation quote")


class NumericalInvariant(BaseModel):
    """An *executable* form of a verified equation.

    A plain-text ``expression_plaintext`` cannot be checked by a machine: nothing
    knows what ``sum(y_next) == sum(y_prev)`` calls. Declaring the invariant in
    this small typed vocabulary lets the gate author generate a real assertion
    instead of a comment.

    Every kind needs the same two facts -- which symbol to call and with which
    literal arguments -- so the generated gate can execute it deterministically:

    - ``approximates``           -- result equals ``expected`` within ``rtol``/``atol``
    - ``conserves_total``        -- ``sum(result) == sum(args[0])`` (mass/energy conservation)
    - ``conserves_row_totals``   -- every row of the returned table has the same total,
                                    equal to ``sum(args[0])`` when given
    - ``all_finite``             -- every returned value is finite
    - ``all_non_negative``       -- every returned value is >= 0

    ``args`` must be JSON literals (numbers, booleans, strings, nested lists) --
    never code -- so the generated gate stays deterministic and side-effect free.
    """

    kind: Literal[
        "approximates",
        "conserves_total",
        "conserves_row_totals",
        "all_finite",
        "all_non_negative",
    ]
    entry_point: str = Field(..., description="Symbol in the target module to call")
    args: list[Any] = Field(default_factory=list, description="Literal positional arguments")
    expected: Any = Field(default=None, description="Literal expected result (approximates only)")

    @model_validator(mode="after")
    def validate_invariant(self) -> NumericalInvariant:
        import ast

        if not self.entry_point.isidentifier():
            raise ValueError(f"entry_point must be a Python identifier, got {self.entry_point!r}")
        for value in [*self.args, self.expected]:
            try:
                ast.literal_eval(repr(value))
            except (ValueError, SyntaxError) as exc:
                raise ValueError(
                    f"invariant values must be JSON literals (no code, no objects): {value!r}"
                ) from exc
        if self.kind == "approximates" and self.expected is None:
            raise ValueError("kind='approximates' requires an 'expected' literal")
        return self


class VerifiedEquation(BaseModel):
    symbol: str = Field(..., description="Identifier such as 'navier_stokes_momentum'")
    expression_plaintext: str = Field(
        ..., description="Canonical equation in plain/Unicode notation"
    )
    variables: dict[str, str] = Field(
        default_factory=dict, description="Symbol -> physical units & definition"
    )
    tolerance_abs: float = Field(default=1e-6, gt=0.0)
    tolerance_rel: float = Field(default=1e-5, gt=0.0)
    citation_id: str
    invariant: NumericalInvariant | None = Field(
        default=None,
        description=(
            "Optional executable form of this equation. When present the generated gate "
            "asserts it for real; when absent the tolerance is only documented (a known "
            "limit -- see docs/06 Phase G)."
        ),
    )


class DatasetSchemaSpec(BaseModel):
    dataset_name: str
    format: Literal["parquet", "csv", "hdf5", "zarr", "json"]
    columns: dict[str, str] = Field(
        ..., description="Column name -> expected dtype / Pandera check"
    )
    invariants: list[str] = Field(default_factory=list)


class ResearchBrief(BaseModel):
    """Schema-validated output emitted by the LangGraph Research & Synthesis node."""

    brief_id: str
    research_question: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    summary: str
    methodology_steps: list[str] = Field(..., min_length=1)
    equations: list[VerifiedEquation] = Field(default_factory=list)
    dataset_schemas: list[DatasetSchemaSpec] = Field(default_factory=list)
    citations: list[Citation] = Field(..., min_length=1)
    negative_constraints: list[str] = Field(
        default_factory=list,
        description="Known pitfalls or failed approaches recalled from Hindsight bank_id=sci-pipeline",
    )

    @model_validator(mode="after")
    def validate_equation_citations(self) -> ResearchBrief:
        known_ids = {c.source_id for c in self.citations}
        for eq in self.equations:
            if eq.citation_id not in known_ids:
                raise ValueError(
                    f"Equation '{eq.symbol}' references unknown citation_id '{eq.citation_id}'"
                )
        return self


class GateRequirement(BaseModel):
    gate_type: Literal["pytest", "pandera", "hypothesis", "ruff", "mypy"]
    target_path: str
    description: str


class MemoryCompression(BaseModel):
    """Result of a Memorilla compression call over a document collection.

    ``text`` is the frozen decoder's readout for ``query`` given ``memory_tokens``
    latent tokens distilled from ``documents`` — see
    ``docs/07_Memorilla_Integration.md`` and arXiv:2610.21375.
    """

    query: str
    documents: int = Field(..., ge=0)
    memory_tokens: int = Field(..., gt=0)
    text: str = Field(..., min_length=1)


class WorkflowTaskNode(BaseModel):
    task_id: str = Field(..., pattern=r"^task-[a-z0-9-]+$")
    title: str
    description: str
    depends_on: list[str] = Field(default_factory=list)
    target_files: list[str] = Field(..., min_length=1)
    gate_files: list[str] = Field(..., min_length=1)
    gates: list[GateRequirement] = Field(..., min_length=1)
    required_symbols: list[str] = Field(default_factory=list)
    sandbox_mode: Literal["implement", "verify"] = "implement"
    derived_from: list[str] = Field(
        default_factory=list,
        description=(
            "Research provenance: which parts of the ResearchBrief this task "
            "implements, as 'methodology_step[2]', 'equation:INV-EXCHANGE' and "
            "'dataset:simulation_state' markers. Empty means hand-authored (no "
            "declared provenance); the task then inherits the full brief contract."
        ),
    )


class WorkflowDAG(BaseModel):
    """Acyclic task graph compiled into workflow.yaml and GitHub Issues."""

    workflow_name: str
    brief_id: str
    hindsight_bank_id: str = "sci-pipeline"
    tasks: list[WorkflowTaskNode] = Field(..., min_length=1)

    @model_validator(mode="after")
    def validate_disjoint_ownership(self) -> WorkflowDAG:
        """No two tasks may claim the same target file.

        Disjoint ownership is what lets tasks be dispatched (and merged) in
        parallel: a file claimed by two tasks is an unavoidable conflict.
        """
        owner: dict[str, str] = {}
        for task in self.tasks:
            for path in task.target_files:
                existing = owner.get(path)
                if existing is not None and existing != task.task_id:
                    raise ValueError(
                        f"Target file '{path}' is claimed by both '{existing}' and "
                        f"'{task.task_id}'; tasks must own disjoint files to be "
                        "dispatched in parallel."
                    )
                owner[path] = task.task_id
        return self

    @model_validator(mode="after")
    def validate_acyclic_dag(self) -> WorkflowDAG:
        task_map = {t.task_id: t for t in self.tasks}
        if len(task_map) != len(self.tasks):
            raise ValueError("Duplicate task_id detected in WorkflowDAG")

        for task in self.tasks:
            for dep in task.depends_on:
                if dep not in task_map:
                    raise ValueError(f"Task '{task.task_id}' depends on unknown task '{dep}'")
                if dep == task.task_id:
                    raise ValueError(f"Task '{task.task_id}' cannot depend on itself")

        # Kahn's algorithm cycle detection
        in_degree = {t.task_id: len(t.depends_on) for t in self.tasks}
        dependents: dict[str, list[str]] = {t.task_id: [] for t in self.tasks}
        for t in self.tasks:
            for dep in t.depends_on:
                dependents[dep].append(t.task_id)

        queue = [tid for tid, deg in in_degree.items() if deg == 0]
        visited = 0
        while queue:
            curr = queue.pop(0)
            visited += 1
            for nxt in dependents[curr]:
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    queue.append(nxt)

        if visited != len(self.tasks):
            raise ValueError("Cycle detected in WorkflowDAG dependencies")
        return self
