"""Guarded dispatch behaviour: claims, transitions, retries, leases, audit."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from src.dispatch.models import Agent, Task
from src.dispatch.repository import SqliteRepository
from src.dispatch.service import Actor, ClaimConflict, DispatchService, UnknownTask
from src.dispatch.state import IllegalTransition, TaskState

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)


def _service() -> DispatchService:
    return DispatchService(SqliteRepository())


def _agent(agent_id: str = "impl-1") -> Agent:
    return Agent(agent_id=agent_id, display_name=f"Agent {agent_id}", role="implementer")


def _actor(agent_id: str = "impl-1") -> Actor:
    return Actor(agent_id=agent_id, session_id="session-1", host="host-1")


def _task(task_id: str = "task-a", *, state: TaskState = TaskState.READY) -> Task:
    return Task(
        task_id=task_id,
        story_id="story-1",
        external_id="",
        title="AC-1: paddle stays in bounds",
        target_files=(f"src/features/{task_id}.py",),
        gate_files=(f"tests/gates/test_{task_id}.py",),
        gates_json="[]",
        derived_from=("epic:epic-pong", "story:story-1", "ac:1"),
        story_points=2,
        position=1.0,
        state=state,
    )


def _plan(service: DispatchService, *task_ids: str) -> None:
    service.plan_tasks([_task(task_id) for task_id in task_ids])


def test_plan_makes_tasks_ready_with_deterministic_positions() -> None:
    service = _service()
    service.plan_tasks([_task("task-b"), _task("task-a")])
    tasks = {task.task_id: task for task in service.ready_tasks()}
    assert set(tasks) == {"task-a", "task-b"}
    assert tasks["task-a"].position == 1.0
    assert tasks["task-b"].position == 2.0
    assert all(task.state is TaskState.READY for task in tasks.values())


def test_claim_is_exclusive_and_records_the_agent() -> None:
    service = _service()
    _plan(service, "task-a")
    first = service.claim("task-a", agent=_agent(), at=NOW, actor=_actor())
    with pytest.raises(ClaimConflict):
        service.claim("task-a", agent=_agent("impl-2"), at=NOW, actor=_actor("impl-2"))

    card = service.board()[0]
    assert card.state is TaskState.CLAIMED
    assert card.assignee == "impl-1"
    assert first.lease_expires_at == NOW + timedelta(minutes=10)


def test_transition_is_guarded_and_events_are_appended() -> None:
    service = _service()
    _plan(service, "task-a")
    service.claim("task-a", agent=_agent(), at=NOW, actor=_actor())
    with pytest.raises(IllegalTransition):
        service.transition("task-a", TaskState.DONE, at=NOW, actor=_actor())
    service.transition("task-a", TaskState.IN_PROGRESS, at=NOW, actor=_actor())
    service.transition("task-a", TaskState.VERIFYING, at=NOW, actor=_actor())
    service.transition("task-a", TaskState.DONE, at=NOW, actor=_actor())

    kinds = [(event.type, event.from_state, event.to_state) for event in service.history("task-a")]
    assert kinds == [
        ("claimed", "ready", "claimed"),
        ("transition", "claimed", "in_progress"),
        ("transition", "in_progress", "verifying"),
        ("transition", "verifying", "done"),
    ]


def test_retry_reenters_ready_with_an_incremented_attempt() -> None:
    service = _service()
    _plan(service, "task-a")
    service.claim("task-a", agent=_agent(), at=NOW, actor=_actor())
    service.transition("task-a", TaskState.IN_PROGRESS, at=NOW, actor=_actor())
    service.transition("task-a", TaskState.VERIFYING, at=NOW, actor=_actor())
    service.transition("task-a", TaskState.FAILED, at=NOW, actor=_actor())
    retried = service.transition("task-a", TaskState.READY, at=NOW, actor=_actor(), reason="retry")
    assert retried.state is TaskState.READY
    assert retried.attempt == 2
    assert service.repo.get_active_assignment("task-a") is None
    assert "task-a" in [task.task_id for task in service.ready_tasks()]


def test_escalation_requires_the_retry_budget_to_be_exhausted() -> None:
    service = _service()
    _plan(service, "task-a")
    task = _task("task-a")
    service.repo.upsert_task(
        Task(**{**task.__dict__, "state": TaskState.FAILED, "attempt": 3, "max_retries": 3})
    )
    service.transition(
        "task-a", TaskState.NEEDS_HUMAN, at=NOW, actor=_actor(), reason="3 failures, needs review"
    )
    assert service.repo.get_task("task-a").state is TaskState.NEEDS_HUMAN
    assert service.repo.get_task("task-a").blocked_reason == ""

    service.repo.upsert_task(
        Task(**{**task.__dict__, "state": TaskState.FAILED, "attempt": 1, "max_retries": 3})
    )
    with pytest.raises(IllegalTransition, match="retry instead"):
        service.transition("task-a", TaskState.NEEDS_HUMAN, at=NOW, actor=_actor(), reason="too early")


def test_reason_is_required_for_blocked_and_terminal_moves() -> None:
    service = _service()
    _plan(service, "task-a")
    with pytest.raises(ValueError, match="requires a reason"):
        service.transition("task-a", TaskState.BLOCKED, at=NOW, actor=_actor())
    blocked = service.transition("task-a", TaskState.BLOCKED, at=NOW, actor=_actor(), reason="waiting on API")
    assert blocked.blocked_reason == "waiting on API"
    assert service.repo.get_active_assignment("task-a") is None


def test_expired_lease_returns_the_task_to_ready() -> None:
    service = _service()
    _plan(service, "task-a")
    service.claim("task-a", agent=_agent(), at=NOW, actor=_actor(), lease_ms=1000)
    service.transition("task-a", TaskState.IN_PROGRESS, at=NOW, actor=_actor())

    # A fresh service over the same repository is how the sweep runs (no shared state).
    sweeper = DispatchService(service.repo)
    expired = sweeper.expire_leases(at=NOW + timedelta(seconds=30), actor=_actor("sweeper"))

    assert expired == ["task-a"]
    assert service.repo.get_task("task-a").state is TaskState.READY
    assert service.repo.get_task("task-a").attempt == 1
    assignment = service.repo.get_active_assignment("task-a")
    assert assignment is None
    closed = [e for e in service.history("task-a") if e.to_state == TaskState.READY.value]
    assert closed[-1].payload_json.__contains__("lease expired")


def test_live_lease_is_not_expired() -> None:
    service = _service()
    _plan(service, "task-a")
    service.claim("task-a", agent=_agent(), at=NOW, actor=_actor(), lease_ms=600_000)
    assert service.expire_leases(at=NOW + timedelta(minutes=1), actor=_actor()) == []
    assert service.repo.get_task("task-a").state is TaskState.CLAIMED


def test_heartbeat_renews_the_active_lease() -> None:
    service = _service()
    service.register_agent(_agent(), at=NOW, actor=_actor())
    _plan(service, "task-a")
    service.claim("task-a", agent=_agent(), at=NOW, actor=_actor(), lease_ms=1000)
    service.heartbeat(_agent().agent_id, at=NOW + timedelta(minutes=1), actor=_actor(), lease_ms=60000)
    assignment = service.repo.get_active_assignment("task-a")
    assert assignment is not None
    assert assignment.lease_expires_at == NOW + timedelta(minutes=1) + timedelta(minutes=1)


def test_unknown_task_is_rejected() -> None:
    service = _service()
    with pytest.raises(UnknownTask):
        service.transition("task-nope", TaskState.READY, at=NOW, actor=_actor())


def test_record_run_writes_the_run_and_the_diagnosis() -> None:
    service = _service()
    _plan(service, "task-a")
    assignment = service.claim("task-a", agent=_agent(), at=NOW, actor=_actor())
    service.transition("task-a", TaskState.IN_PROGRESS, at=NOW, actor=_actor())
    service.transition("task-a", TaskState.VERIFYING, at=NOW, actor=_actor())
    run = service.record_run(
        "task-a",
        assignment_id=assignment.assignment_id,
        mode="verify",
        verdict="RED",
        started_at=NOW,
        finished_at=NOW + timedelta(seconds=30),
        actor=_actor(),
        junit_path="reports/task-a.xml",
        diagnosis={"classification": "MISSING_MODULE"},
    )
    assert run.duration_ms == 30_000
    assert run.attempt_no == 1
    runs = service.repo.list_runs("task-a")
    assert runs[0].verdict == "RED"
    assert [event.type for event in service.history("task-a") if event.type == "run"]


def test_constraints_are_scoped_and_retrievable() -> None:
    service = _service()
    service.record_constraint("story-paddle-motion", "do not use a variable timestep", source="diagnostician")
    service.record_constraint("story-ball-physics", "energy must be conserved", source="diagnostician")
    assert len(service.repo.list_constraints()) == 2
    assert len(service.repo.list_constraints(scope="story-paddle-motion")) == 1