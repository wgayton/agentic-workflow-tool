"""LangGraph delegation graph for implementer/reviewer agent roles (Phase 4).

The old Phase 4 loop ran one generic prompt and treated a green gate run as
success. This graph keeps the deterministic parts deterministic and makes the
*policy* explicit and testable:

```
prepare (worktree + red-phase pre-flight + handoff)
   └─▶ implement ─▶ check_immutability ─▶ verify ──fail──▶ diagnose ─┐
                          │ tampered            │ pass              │
                          ▼                     ▼                   │
                    needs_human              review ──reject────────┤
                                                  │ approve          │
                                                  ▼                  ▼
                                                done              decide ─ retry ─▶ implement
                                                                     │ attempts left? no
                                                                     ▼
                                                               needs_human
```

Two failure sources feed the same decide node -- gate failures (classified by the
existing :func:`~src.pipeline.failure_diagnostician.classify_gate_failure`) and
reviewer rejections (a structured :class:`~src.pipeline.roles.ReviewVerdict`) --
and both consume the same retry budget, so ``Attempt N/3`` keeps its meaning.

Everything the graph needs from the outside world is behind a Protocol, so the
whole graph -- including the retry, tamper and reviewer-rejection paths -- is
testable with no Podman, no LLM and no network (mirroring the ``Synthesizer``
seam in :mod:`src.pipeline.research_node`).
"""

from __future__ import annotations

import operator
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Final, Protocol, TypedDict

from langgraph.graph import END, StateGraph

from src.pipeline.failure_diagnostician import (
    FailureCategory,
    classify_gate_failure,
    record_negative_constraint,
)
from src.pipeline.roles import (
    ROLE_IMPLEMENTER,
    ROLE_REVIEWER,
    ReviewVerdict,
    get_role,
    handoff_root,
    implementer_handoff_payload,
    parse_review_verdict,
    render_role_prompt,
    write_handoff,
)
from src.pipeline.schemas import WorkflowTaskNode
from src.pipeline.worktree_dispatcher import (
    RedPhaseViolation,
    SandboxExecutionResult,
)

#: Node names (stable strings so the graph can be inspected and tested by name).
NODE_PREPARE: Final = "prepare"
NODE_IMPLEMENT: Final = "implement"
NODE_IMMUTABILITY: Final = "check_immutability"
NODE_VERIFY: Final = "verify"
NODE_REVIEW: Final = "review"
NODE_DIAGNOSE: Final = "diagnose"
NODE_DECIDE: Final = "decide"
NODE_BUMP_ATTEMPT: Final = "bump_attempt"

OUTCOME_PASSED: Final = "passed"
OUTCOME_NEEDS_HUMAN: Final = "needs_human"

#: Hard ceiling on graph steps; a routing bug must fail loudly, not spin.
MAX_GRAPH_STEPS: Final = 64


class DispatcherProtocol(Protocol):
    """What the graph needs from a dispatcher (the real one or a test double)."""

    def prepare_worktree(self, task_id: str, artifacts_from_host: bool = False) -> Path: ...

    def verify_red_phase(self, task: WorkflowTaskNode, worktree_path: Path) -> None: ...

    def run_sandbox_mode(
        self,
        task_id: str,
        worktree_path: Path,
        mode: str,
        extra_prompt: str | None = None,
    ) -> SandboxExecutionResult: ...

    def assert_gates_unmodified(self, worktree_path: Path) -> None: ...


@dataclass(frozen=True)
class DelegationOutcome:
    """What one delegated task attempt-series produced.

    ``attempts`` counts implementer invocations (0 when pre-flight blocked work,
    ``max_retries`` at exhaustion), not the attempt *number*.
    """

    task_id: str
    outcome: str
    attempts: int
    worktree_path: Path | None
    verdict: ReviewVerdict | None
    failure_category: FailureCategory | None
    detail: str

    @property
    def passed(self) -> bool:
        return self.outcome == OUTCOME_PASSED


class DelegationState(TypedDict, total=False):
    """Graph state. ``events`` accumulates via a reducer, everything else is replaced."""

    task: WorkflowTaskNode
    task_id: str
    attempt: int
    max_retries: int
    implement_runs: int
    worktree_path: str
    handoff_dir: str
    constraints: list[str]
    feedback: str | None
    spec_path: str
    contract_path: str
    gate_path: str
    implement_result: SandboxExecutionResult | None
    verify_result: SandboxExecutionResult | None
    review_raw: str
    verdict: ReviewVerdict | None
    failure_category: FailureCategory | None
    tampered: bool
    events: Annotated[list[str], operator.add]
    outcome: str
    detail: str


def _artifacts_for(task: WorkflowTaskNode) -> dict[str, str]:
    """Resolve the spec/contract/gate paths a role prompt must reference."""
    spec = Path("specs") / task.task_id / "spec.md"
    contract = Path("specs") / task.task_id / "gate_contract.json"
    gate = Path(task.gate_files[0]) if task.gate_files else Path("tests/gates")
    return {
        "spec_path": str(spec),
        "contract_path": str(contract),
        "gate_path": str(gate),
    }


def build_delegation_graph(dispatcher: DispatcherProtocol):
    """Compile the delegation graph against ``dispatcher``."""

    def prepare(state: DelegationState) -> DelegationState:
        task: WorkflowTaskNode = state["task"]
        worktree = dispatcher.prepare_worktree(task.task_id)
        artifacts = _artifacts_for(task)
        write_handoff(
            Path(state["handoff_dir"]),
            "implementer-input.json",
            implementer_handoff_payload(
                task,
                spec_path=artifacts["spec_path"],
                contract_path=artifacts["contract_path"],
                gate_path=artifacts["gate_path"],
                constraints=state["constraints"],
            ),
        )
        new: DelegationState = {
            **state,
            "spec_path": artifacts["spec_path"],
            "contract_path": artifacts["contract_path"],
            "gate_path": artifacts["gate_path"],
            "worktree_path": str(worktree),
            "events": ["prepared worktree, handoff and artifacts"],
        }
        try:
            dispatcher.verify_red_phase(task=task, worktree_path=worktree)
        except RedPhaseViolation as exc:
            new["outcome"] = OUTCOME_NEEDS_HUMAN
            new["detail"] = f"Red-phase pre-flight failed: {exc.report.detail}"
            new["events"] = [f"red-phase violation: {exc.report.detail}"]
        return new

    def implement(state: DelegationState) -> DelegationState:
        task: WorkflowTaskNode = state["task"]
        role = get_role(ROLE_IMPLEMENTER)
        prompt = render_role_prompt(
            role,
            task=task,
            spec_path=state["spec_path"],
            contract_path=state["contract_path"],
            gate_path=state["gate_path"],
            worktree=state["worktree_path"],
            handoff_dir=state["handoff_dir"],
            feedback=state["feedback"],
            constraints=state["constraints"],
        )
        result = dispatcher.run_sandbox_mode(
            task_id=task.task_id,
            worktree_path=Path(state["worktree_path"]),
            mode=role.sandbox_mode,
            extra_prompt=prompt,
        )
        write_handoff(
            Path(state["handoff_dir"]),
            "implementer-summary.json",
            {
                "attempt": state["attempt"],
                "exit_code": result.exit_code,
                "stdout_tail": result.stdout[-2000:],
                "stderr_tail": result.stderr[-2000:],
            },
        )
        return {
            **state,
            "implement_result": result,
            "implement_runs": int(state.get("implement_runs", 0)) + 1,
            "events": [f"implementer attempt {state['attempt']} of {state['max_retries']}"],
        }

    def check_immutability(state: DelegationState) -> DelegationState:
        try:
            dispatcher.assert_gates_unmodified(Path(state["worktree_path"]))
        except PermissionError as exc:
            return {
                **state,
                "tampered": True,
                "failure_category": FailureCategory.GATE_TAMPERING,
                "outcome": OUTCOME_NEEDS_HUMAN,
                "detail": f"Gate immutability violation: {exc}",
                "events": ["gate tampering detected"],
            }
        return {**state, "events": ["gates unmodified"]}

    def verify(state: DelegationState) -> DelegationState:
        task: WorkflowTaskNode = state["task"]
        result = dispatcher.run_sandbox_mode(
            task_id=task.task_id,
            worktree_path=Path(state["worktree_path"]),
            mode="verify",
        )
        return {**state, "verify_result": result, "events": ["offline verification run"]}

    def review(state: DelegationState) -> DelegationState:
        task: WorkflowTaskNode = state["task"]
        role = get_role(ROLE_REVIEWER)
        prompt = render_role_prompt(
            role,
            task=task,
            spec_path=state["spec_path"],
            contract_path=state["contract_path"],
            gate_path=state["gate_path"],
            worktree=state["worktree_path"],
            feedback=state["feedback"],
            constraints=state["constraints"],
        )
        result = dispatcher.run_sandbox_mode(
            task_id=task.task_id,
            worktree_path=Path(state["worktree_path"]),
            mode=role.sandbox_mode,
            extra_prompt=prompt,
        )
        verdict = parse_review_verdict(f"{result.stdout}\n{result.stderr}")
        write_handoff(
            Path(state["handoff_dir"]),
            "review-verdict.json",
            {
                "attempt": state["attempt"],
                "reviewer_exit_code": result.exit_code,
                "verdict": verdict.verdict,
                "summary": verdict.summary,
                "findings": [finding.model_dump() for finding in verdict.findings],
                "handoff_refs": verdict.handoff_refs,
            },
        )
        return {
            **state,
            "review_raw": result.stdout,
            "verdict": verdict,
            "events": [f"reviewer verdict: {verdict.verdict}"],
        }

    def diagnose(state: DelegationState) -> DelegationState:
        task: WorkflowTaskNode = state["task"]
        verdict: ReviewVerdict | None = state["verdict"]
        if verdict is not None and not verdict.approved:
            return {
                **state,
                "feedback": verdict.as_feedback(),
                "failure_category": FailureCategory.SCHEMA_CONTRACT,
                "events": [f"reviewer requested changes: {verdict.summary}"],
            }
        verify_result: SandboxExecutionResult | None = state["verify_result"]
        if verify_result is None:
            return {
                **state,
                "feedback": "no verification result to diagnose",
                "events": ["diagnose called without a verify result"],
            }
        diagnosis = classify_gate_failure(
            task_id=task.task_id, attempt=state["attempt"], result=verify_result
        )
        record_negative_constraint(diagnosis)
        return {
            **state,
            "feedback": diagnosis.repair_instructions,
            "failure_category": diagnosis.category,
            "events": [f"gate failure classified: {diagnosis.category.value}"],
        }

    def decide(state: DelegationState) -> DelegationState:
        verdict: ReviewVerdict | None = state["verdict"]
        verify_result: SandboxExecutionResult | None = state["verify_result"]
        passed = bool(
            verify_result is not None
            and verify_result.exit_code == 0
            and verdict is not None
            and verdict.approved
        )
        if passed:
            return {
                **state,
                "outcome": OUTCOME_PASSED,
                "detail": "gates green and reviewer approved",
                "events": ["task passed"],
            }
        if state["attempt"] < state["max_retries"]:
            return {
                **state,
                "events": [f"retrying (attempt {state['attempt']} of {state['max_retries']})"],
            }
        return {
            **state,
            "outcome": OUTCOME_NEEDS_HUMAN,
            "detail": (
                f"exhausted {state['max_retries']} attempts; last feedback: "
                f"{(state['feedback'] or '')[:300]}"
            ),
            "events": ["attempt budget exhausted"],
        }

    def bump_attempt(state: DelegationState) -> DelegationState:
        return {
            **state,
            "attempt": state["attempt"] + 1,
            "events": [f"attempt -> {state['attempt'] + 1}"],
        }

    def route_after_prepare(state: DelegationState) -> str:
        return END if state["outcome"] == OUTCOME_NEEDS_HUMAN else NODE_IMPLEMENT

    def route_after_immutability(state: DelegationState) -> str:
        return NODE_DECIDE if state["tampered"] else NODE_VERIFY

    def route_after_verify(state: DelegationState) -> str:
        verify_result: SandboxExecutionResult | None = state["verify_result"]
        if verify_result is not None and verify_result.exit_code == 0:
            return NODE_REVIEW
        return NODE_DIAGNOSE

    def route_after_review(state: DelegationState) -> str:
        verdict: ReviewVerdict | None = state["verdict"]
        if verdict is not None and verdict.approved:
            return NODE_DECIDE
        return NODE_DIAGNOSE

    def route_after_diagnose(state: DelegationState) -> str:
        return NODE_DECIDE

    def route_after_decide(state: DelegationState) -> str:
        if state["outcome"]:
            return END
        return NODE_BUMP_ATTEMPT

    graph: StateGraph = StateGraph(DelegationState)  # type: ignore[type-arg]
    graph.add_node(NODE_PREPARE, prepare)
    graph.add_node(NODE_IMPLEMENT, implement)
    graph.add_node(NODE_IMMUTABILITY, check_immutability)
    graph.add_node(NODE_VERIFY, verify)
    graph.add_node(NODE_REVIEW, review)
    graph.add_node(NODE_DIAGNOSE, diagnose)
    graph.add_node(NODE_DECIDE, decide)
    graph.add_node(NODE_BUMP_ATTEMPT, bump_attempt)

    graph.set_entry_point(NODE_PREPARE)
    graph.add_conditional_edges(
        NODE_PREPARE, route_after_prepare, {END: END, NODE_IMPLEMENT: NODE_IMPLEMENT}
    )
    graph.add_edge(NODE_IMPLEMENT, NODE_IMMUTABILITY)
    graph.add_conditional_edges(
        NODE_IMMUTABILITY,
        route_after_immutability,
        {NODE_VERIFY: NODE_VERIFY, NODE_DECIDE: NODE_DECIDE},
    )
    graph.add_conditional_edges(
        NODE_VERIFY, route_after_verify, {NODE_REVIEW: NODE_REVIEW, NODE_DIAGNOSE: NODE_DIAGNOSE}
    )
    graph.add_conditional_edges(
        NODE_REVIEW, route_after_review, {NODE_DECIDE: NODE_DECIDE, NODE_DIAGNOSE: NODE_DIAGNOSE}
    )
    graph.add_conditional_edges(NODE_DIAGNOSE, route_after_diagnose, {NODE_DECIDE: NODE_DECIDE})
    graph.add_conditional_edges(
        NODE_DECIDE, route_after_decide, {END: END, NODE_BUMP_ATTEMPT: NODE_BUMP_ATTEMPT}
    )
    graph.add_edge(NODE_BUMP_ATTEMPT, NODE_IMPLEMENT)
    return graph.compile()


def delegate_task(
    task: WorkflowTaskNode,
    dispatcher: DispatcherProtocol,
    *,
    max_retries: int = 3,
    constraints: list[str] | None = None,
    handoff_base: Path | None = None,
    reporter: Any = None,
) -> DelegationOutcome:
    """Run one task through the implementer/reviewer delegation graph.

    ``handoff_base`` relocates the handoff artifacts (tests point it at a tmp
    dir); the default is ``reports/handoffs/<task_id>/`` on the host.
    ``reporter`` receives one human-readable line per graph event (the CLI passes
    ``print``); it stays outside the graph so the state machine remains pure.
    """
    if reporter is None:

        def reporter(_line: str) -> None:
            return None

    graph = build_delegation_graph(dispatcher)
    handoff_dir = handoff_root(task.task_id, base=handoff_base)
    initial = DelegationState(
        task=task,
        task_id=task.task_id,
        attempt=1,
        max_retries=max_retries,
        worktree_path="",
        handoff_dir=str(handoff_dir),
        constraints=list(constraints or []),
        feedback=None,
        implement_result=None,
        verify_result=None,
        review_raw="",
        verdict=None,
        failure_category=None,
        tampered=False,
        events=[],
        outcome="",
        detail="",
    )
    final: dict[str, Any] = graph.invoke(initial)
    for event in final.get("events") or []:
        reporter(f"[delegate:{task.task_id}] {event}")

    outcome = final.get("outcome") or OUTCOME_NEEDS_HUMAN
    if not final.get("outcome") and (final.get("events") or []):
        # The graph ran to END without deciding: a routing bug, never a success.
        outcome = OUTCOME_NEEDS_HUMAN
        final["detail"] = "graph ended without a decision (routing bug); not a pass"
    return DelegationOutcome(
        task_id=task.task_id,
        outcome=outcome,
        attempts=int(final.get("implement_runs", 0)),
        worktree_path=Path(final["worktree_path"]) if final.get("worktree_path") else None,
        verdict=final.get("verdict"),
        failure_category=final.get("failure_category"),
        detail=final.get("detail", ""),
    )
