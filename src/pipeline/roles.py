"""Agent role catalog, prompts, handoff artifacts and the reviewer verdict.

Phase 4 used to run one generic ``opencode run`` prompt per task: the same agent
that wrote the code was the only judge of it. This module defines roles as
**data** -- a role is a prompt template plus the phase/sandbox mode it runs in
and the handoff artifacts it reads and writes -- so the delegation graph
(:mod:`src.pipeline.delegation`) can be a deterministic state machine over
roles, and so a reviewer is a *separate invocation with its own context*
rather than the implementer talking to itself.

Two hard rules encoded here:

1. **Handoffs never land in protected paths.** Artifacts go to
   ``reports/handoffs/<task_id>/`` (gitignored, regenerable). ``specs/**`` and
   ``tests/gates/**`` stay immutable (AGENTS.md rule 1), so they cannot carry
   inter-agent messages.
2. **The reviewer fails closed.** :func:`parse_review_verdict` never returns an
   approval for output it cannot parse: unusable reviewer output becomes
   ``request_changes`` with a blocker finding, never a silent pass.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from string import Formatter
from typing import Any, Final, Literal

from pydantic import BaseModel, Field, model_validator

from src.pipeline.schemas import WorkflowTaskNode

#: Role ids. The catalog is deliberately small: only roles the delegation graph
#: actually invokes are declared, so there is no configuration that nothing runs.
ROLE_IMPLEMENTER: Final = "implementer"
ROLE_REVIEWER: Final = "reviewer"

#: Pipeline phase vocabulary (``AGENTS.md`` / ``docs/04`` -- canonical, one set).
PipelinePhase = Literal["GATE_AUTHORING", "IMPLEMENTATION", "VERIFY"]

#: Sandbox modes the launcher supports (``scripts/sandbox/run_worktree_sandbox.sh``).
SandboxMode = Literal["gate_authoring", "implement", "verify", "review"]

#: Placeholders a role prompt may reference. Unknown placeholders fail closed at
#: catalog-validation time rather than at run time.
PROMPT_PLACEHOLDERS: Final[frozenset[str]] = frozenset(
    {
        "task_id",
        "title",
        "description",
        "spec_path",
        "contract_path",
        "gate_path",
        "worktree",
        "feedback",
        "constraints",
        "handoff_dir",
    }
)

#: Path prefixes no role artifact may ever be written to (protected paths).
PROTECTED_PREFIXES: Final[tuple[str, ...]] = ("specs/", "tests/gates/", "tests/")


class RoleDefinitionError(ValueError):
    """Raised when a role definition is malformed (fail-closed at load time)."""


class ReviewVerdictError(ValueError):
    """Raised when a reviewer's raw output cannot be interpreted at all."""


class ReviewFinding(BaseModel):
    """One concrete finding from an independent review."""

    severity: Literal["blocker", "major", "minor", "note"]
    summary: str = Field(..., min_length=1)
    evidence: str = Field(default="", description="File/line/test output supporting the finding")


class ReviewVerdict(BaseModel):
    """Structured reviewer outcome. ``approve`` requires zero blocker/major findings."""

    verdict: Literal["approve", "request_changes"]
    summary: str = Field(..., min_length=1)
    findings: list[ReviewFinding] = Field(default_factory=list)
    handoff_refs: list[str] = Field(default_factory=list)
    raw: str = Field(default="", description="The reviewer's raw output tail, for the audit trail")

    @model_validator(mode="after")
    def approve_requires_no_blocking_findings(self) -> ReviewVerdict:
        blocking = [f for f in self.findings if f.severity in {"blocker", "major"}]
        if self.verdict == "approve" and blocking:
            raise ValueError(
                "A verdict of 'approve' cannot carry blocker/major findings: "
                f"{[f.summary for f in blocking]}"
            )
        return self

    @property
    def approved(self) -> bool:
        return self.verdict == "approve"

    def as_feedback(self) -> str:
        """Render the verdict as implementer feedback for the next attempt."""
        lines = [f"Reviewer verdict: {self.verdict}", self.summary]
        for finding in self.findings:
            lines.append(
                f"- [{finding.severity}] {finding.summary}"
                + (f" (evidence: {finding.evidence})" if finding.evidence else "")
            )
        return "\n".join(lines)


class RoleDefinition(BaseModel):
    """One agent role: where it runs, what it reads/writes, and what it must output."""

    role_id: str = Field(..., pattern=r"^[a-z][a-z0-9_]*$")
    display_name: str = Field(..., min_length=1)
    description: str = Field(default="")
    pipeline_phase: PipelinePhase
    sandbox_mode: SandboxMode
    prompt_template: str = Field(..., min_length=1)
    reads: list[str] = Field(default_factory=list, description="Handoff artifact names it consumes")
    writes: list[str] = Field(
        default_factory=list, description="Handoff artifact names it produces (host-side)"
    )
    produces_verdict: bool = False
    readonly_workspace: bool = Field(
        default=False,
        description="True for reviewers: the sandbox mounts the worktree read-only",
    )

    @model_validator(mode="after")
    def validate_role(self) -> RoleDefinition:
        placeholders = {
            field for _, field, _, _ in Formatter().parse(self.prompt_template) if field
        }
        unknown = sorted(placeholders - PROMPT_PLACEHOLDERS)
        if unknown:
            raise RoleDefinitionError(
                f"Role '{self.role_id}' prompt references unknown placeholders {unknown}; "
                f"allowed: {sorted(PROMPT_PLACEHOLDERS)}"
            )
        for name in [*self.reads, *self.writes]:
            if not re.fullmatch(r"[A-Za-z0-9._-]+", name):
                raise RoleDefinitionError(
                    f"Role '{self.role_id}' handoff name '{name}' must be a bare file name "
                    "(no directories, no traversal)"
                )
        if self.produces_verdict and not self.readonly_workspace:
            raise RoleDefinitionError(
                f"Role '{self.role_id}' produces a verdict but is not read-only; a reviewer "
                "must not be able to change what it reviews"
            )
        return self


_IMPLEMENTER_TEMPLATE = """You are the implementer for task {task_id} ({title}).

Objective:
{description}

Read these first, in order:
- task spec: {spec_path}
- machine-readable contract: {contract_path}
- gate suite (read-only): {gate_path}
- handoff inputs: {handoff_dir}
{constraints}
{feedback}
Rules:
- Implement only inside this worktree; never modify files under tests/gates/ or specs/.
- Pure deterministic computation: no network, no subprocess, no os.system in target modules.
- Before finishing, run: ruff check src/ tests/ && mypy src/ && python -m pytest {gate_path}
- Report a short summary of what you changed and the exact test result.
"""

_REVIEWER_TEMPLATE = """You are the reviewer for task {task_id} ({title}). You did NOT write this
code under review; you are an independent reviewer with your own context.

Read these first, in order:
- task spec: {spec_path}
- machine-readable contract: {contract_path}
- gate suite (read-only): {gate_path}
- implementation and its changes in the worktree: {worktree}
{feedback}

Review checklist, in order:
1. Every requirement in the spec is actually met (not partially, not stubbed).
2. The gate suite genuinely tests each requirement and cannot pass vacuously.
3. Code is type-annotated and ruff-clean; numerics are float64 and deterministic.
4. No fabricated values, hard-coded answers, or weakened assertions.

You are READ-ONLY: do not modify, create or delete any file.
Finish with EXACTLY one JSON object as the last thing you output:
{{"verdict": "approve" | "request_changes", "summary": "<one paragraph>",
  "findings": [{{"severity": "blocker|major|minor|note", "summary": "<what>",
                 "evidence": "<file/line/test output>"}}], "handoff_refs": ["<artifact>"]}}
Approve only when there is no blocker and no major finding.
"""


def _default_catalog() -> dict[str, RoleDefinition]:
    return {
        ROLE_IMPLEMENTER: RoleDefinition(
            role_id=ROLE_IMPLEMENTER,
            display_name="Implementer",
            description="Implements the task in an isolated worktree against the read-only gates.",
            pipeline_phase="IMPLEMENTATION",
            sandbox_mode="implement",
            prompt_template=_IMPLEMENTER_TEMPLATE,
            reads=["implementer-input.json"],
            writes=[],
        ),
        ROLE_REVIEWER: RoleDefinition(
            role_id=ROLE_REVIEWER,
            display_name="Independent Reviewer",
            description=(
                "Reviews the implemented worktree as a separate read-only invocation and "
                "returns a structured verdict. Fail-closed: unparseable output is never approval."
            ),
            pipeline_phase="VERIFY",
            sandbox_mode="review",
            prompt_template=_REVIEWER_TEMPLATE,
            reads=["implementer-input.json", "implementer-summary.json"],
            writes=["review-verdict.json"],
            produces_verdict=True,
            readonly_workspace=True,
        ),
    }


#: Roles the delegation graph invokes. Extend deliberately: an uninvoked role is dead weight.
ROLE_CATALOG: Final[dict[str, RoleDefinition]] = _default_catalog()


def get_role(role_id: str) -> RoleDefinition:
    """Look up a role, failing closed on an unknown id."""
    try:
        return ROLE_CATALOG[role_id]
    except KeyError as exc:
        raise RoleDefinitionError(
            f"Unknown role '{role_id}'; known roles: {sorted(ROLE_CATALOG)}"
        ) from exc


def render_role_prompt(
    role: RoleDefinition,
    *,
    task: WorkflowTaskNode,
    spec_path: str,
    contract_path: str,
    gate_path: str,
    worktree: str = "",
    handoff_dir: str = "",
    feedback: str | None = None,
    constraints: list[str] | None = None,
) -> str:
    """Render a role's prompt from a task and its artifacts.

    Deterministic: the same inputs always produce the same prompt, which is what
    keeps retry feedback reproducible.
    """
    constraints_list = list(constraints or [])
    constraints_block = (
        "\nPrior failure constraints (Hindsight) to respect:\n"
        + "\n".join(f"- {constraint}" for constraint in constraints_list)
        if constraints_list
        else ""
    )
    feedback_block = (
        "\nFindings from the previous attempt (fix all of them):\n" + feedback if feedback else ""
    )
    return role.prompt_template.format(
        task_id=task.task_id,
        title=task.title,
        description=task.description,
        spec_path=spec_path,
        contract_path=contract_path,
        gate_path=gate_path,
        worktree=worktree,
        handoff_dir=handoff_dir,
        feedback=feedback_block,
        constraints=constraints_block,
    )


def handoff_root(task_id: str, base: Path | None = None) -> Path:
    """Host-side handoff directory for a task (never a protected path)."""
    root = base if base is not None else Path("reports/handoffs")
    return root / task_id


def assert_unprotected(path: Path) -> Path:
    """Refuse to write role artifacts into protected paths.

    Matched on path *segments*, so both repo-relative and absolute paths (e.g. a
    tmp dir nested under ``specs/``) are rejected.
    """
    parts = path.parts
    for prefix in PROTECTED_PREFIXES:
        wanted = tuple(part for part in prefix.split("/") if part)
        span = len(wanted)
        for index in range(len(parts) - span + 1):
            if parts[index : index + span] == wanted:
                raise RoleDefinitionError(
                    f"Refusing to write a handoff artifact to protected path '{path}'; "
                    "role artifacts belong under reports/handoffs/"
                )
    return path


def write_handoff(directory: Path, name: str, payload: dict[str, Any]) -> Path:
    """Write one handoff artifact (sorted keys => byte-identical reruns)."""
    assert_unprotected(directory / name)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def read_handoff(directory: Path, name: str) -> dict[str, Any]:
    """Read one handoff artifact; a missing/unreadable artifact raises."""
    path = directory / name
    if not path.exists():
        raise ReviewVerdictError(f"Handoff artifact missing: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ReviewVerdictError(f"Handoff artifact {path} is not valid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ReviewVerdictError(f"Handoff artifact {path} is not a JSON object")
    return payload


def implementer_handoff_payload(
    task: WorkflowTaskNode,
    *,
    spec_path: str,
    contract_path: str,
    gate_path: str,
    constraints: list[str] | None = None,
) -> dict[str, Any]:
    """The implementer's input artifact: everything it needs, nothing invented."""
    return {
        "task_id": task.task_id,
        "title": task.title,
        "description": task.description,
        "target_files": list(task.target_files),
        "gate_files": list(task.gate_files),
        "spec_path": spec_path,
        "contract_path": contract_path,
        "gate_path": gate_path,
        "constraints": list(constraints or []),
        "derived_from": list(task.derived_from),
    }


_JSON_LINE = re.compile(r"^\s*\{.*\}\s*$")


def parse_review_verdict(raw: str) -> ReviewVerdict:
    """Parse a reviewer's raw output into a :class:`ReviewVerdict`.

    Fail-closed by construction: the last JSON object in the output is used, and
    anything that is not a valid ``approve``/``request_changes`` verdict becomes
    ``request_changes`` with a blocker finding recording the parse failure. There
    is no code path here that returns an approval it could not verify.
    """
    blob = raw or ""
    candidate = ""
    for line in reversed(blob.splitlines()):
        if _JSON_LINE.match(line):
            candidate = line
            break
    if not candidate:
        for start in (index for index, char in enumerate(blob) if char == "{"):
            depth = 0
            for end in range(start, len(blob)):
                if blob[end] == "{":
                    depth += 1
                elif blob[end] == "}":
                    depth -= 1
                    if depth == 0:
                        candidate = blob[start : end + 1]
                        break
            if candidate:
                break
    if not candidate:
        return _unusable_verdict(blob, "no JSON object in the reviewer output")
    try:
        payload = json.loads(candidate)
        verdict = ReviewVerdict.model_validate({**payload, "raw": blob[-2000:]})
    except ValueError as exc:
        return _unusable_verdict(blob, f"reviewer output was not a valid verdict: {exc}")
    return verdict


def _unusable_verdict(blob: str, reason: str) -> ReviewVerdict:
    """Fail closed: unusable reviewer output is a change request, never an approval."""
    return ReviewVerdict(
        verdict="request_changes",
        summary=f"Reviewer output unusable, treated as a change request ({reason}).",
        findings=[
            ReviewFinding(
                severity="blocker",
                summary=f"Unusable reviewer output: {reason}",
                evidence=blob[-500:],
            )
        ],
        raw=blob[-2000:],
    )
