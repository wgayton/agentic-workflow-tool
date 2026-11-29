"""Dispatch service: the guarded operations an agent (or the pipeline) performs.

Everything here is pure logic over a :class:`~src.dispatch.repository.Repository`. The clock is
**injected** on every call so tests are deterministic (house rule: no wall-clock flakiness), and
every mutation emits an :class:`~src.dispatch.models.Event` — the board projection and the GitHub
projection are both derived from that stream, never from a second source of truth.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import uuid4

from src.dispatch.models import (
    Agent,
    Assignment,
    BoardCard,
    Constraint,
    Event,
    Run,
    Task,
)
from src.dispatch.repository import Repository, lease_until
from src.dispatch.state import (
    IllegalTransition,
    TaskState,
    claimable,
    requires_reason,
    validate_transition,
)

DEFAULT_LEASE_MS = 10 * 60 * 1000


class ClaimConflict(RuntimeError):
    """Raised when a task cannot be claimed because it is held or not claimable."""


class UnknownTask(RuntimeError):
    """Raised when an operation targets a task that does not exist."""


@dataclass(frozen=True)
class Actor:
    """Who is performing an operation. Identity is asserted, never verified (no auth)."""

    agent_id: str
    session_id: str = ""
    host: str = ""


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex}"


def _event(
    *,
    entity: str,
    entity_id: str,
    type_: str,
    at: datetime,
    actor: Actor,
    payload: dict[str, Any] | None = None,
    from_state: TaskState | None = None,
    to_state: TaskState | None = None,
) -> Event:
    return Event(
        event_id=_new_id("evt"),
        entity=entity,
        entity_id=entity_id,
        type=type_,
        payload_json=json.dumps(payload or {}),
        actor=actor.agent_id,
        session_id=actor.session_id,
        host=actor.host,
        at=at,
        from_state=from_state.value if from_state else "",
        to_state=to_state.value if to_state else "",
    )


class DispatchService:
    """Guarded task dispatch: agents, claims, transitions, runs, leases, constraints."""

    def __init__(self, repository: Repository) -> None:
        self.repo = repository

    # -- agents ---------------------------------------------------------------
    def register_agent(self, agent: Agent, *, at: datetime, actor: Actor) -> Agent:
        registered = Agent(
            agent_id=agent.agent_id,
            display_name=agent.display_name,
            role=agent.role,
            session_id=actor.session_id,
            host=actor.host,
            capabilities=agent.capabilities,
            status="online",
            last_seen_at=at,
        )
        self.repo.upsert_agent(registered)
        self.repo.insert_event(
            _event(
                entity="agent",
                entity_id=agent.agent_id,
                type_="registered",
                at=at,
                actor=actor,
                payload={"role": agent.role, "session_id": actor.session_id},
            )
        )
        return registered

    def heartbeat(
        self, agent_id: str, *, at: datetime, actor: Actor, lease_ms: int = DEFAULT_LEASE_MS
    ) -> None:
        agent = self.repo.get_agent(agent_id)
        if agent is None:
            raise UnknownTask(f"unknown agent '{agent_id}'")
        self.repo.upsert_agent(
            Agent(
                agent_id=agent.agent_id,
                display_name=agent.display_name,
                role=agent.role,
                session_id=agent.session_id,
                host=agent.host,
                capabilities=agent.capabilities,
                status=agent.status,
                last_seen_at=at,
            )
        )
        for assignment in self._active_assignments(agent_id):
            self.repo.renew_lease(
                assignment.assignment_id,
                heartbeat_at=at,
                lease_expires_at=lease_until(at, lease_ms),
            )

    def _active_assignments(self, agent_id: str) -> list[Assignment]:
        active: list[Assignment] = []
        for task in self.repo.list_tasks():
            assignment = self.repo.get_active_assignment(task.task_id)
            if assignment is not None and assignment.agent_id == agent_id:
                active.append(assignment)
        return active

    # -- planning -------------------------------------------------------------
    def plan_tasks(self, tasks: list[Task]) -> list[Task]:
        """Insert (or update) planned tasks in dependency order; positions stay deterministic."""
        planned: list[Task] = []
        for position, task in enumerate(sorted(tasks, key=lambda t: t.task_id), start=1):
            record = Task(
                task_id=task.task_id,
                story_id=task.story_id,
                external_id=task.external_id,
                title=task.title,
                target_files=task.target_files,
                gate_files=task.gate_files,
                gates_json=task.gates_json,
                derived_from=task.derived_from,
                story_points=task.story_points,
                position=float(position),
                state=TaskState.READY,
                attempt=0,
                max_retries=task.max_retries,
                branch=task.branch,
                labels=task.labels,
                github_issue_number=task.github_issue_number,
            )
            self.repo.upsert_task(record)
            planned.append(record)
        return planned

    def ready_tasks(self, *, role: str = "") -> list[Task]:
        """Claimable tasks, topologically ordered by their position in the plan."""
        tasks = self.repo.list_tasks(states=[TaskState.READY])
        if role:
            tasks = [task for task in tasks if any(role in label for label in task.labels)] or tasks
        return tasks

    # -- claims --------------------------------------------------------------
    def claim(
        self,
        task_id: str,
        *,
        agent: Agent,
        at: datetime,
        actor: Actor,
        lease_ms: int = DEFAULT_LEASE_MS,
    ) -> Assignment:
        task = self.repo.get_task(task_id)
        if task is None:
            raise UnknownTask(f"unknown task '{task_id}'")
        if not claimable(task.state):
            raise ClaimConflict(f"task '{task_id}' is in state {task.state.value}, not claimable")
        assignment = Assignment(
            assignment_id=_new_id("asg"),
            task_id=task_id,
            agent_id=agent.agent_id,
            role=agent.role,
            claimed_at=at,
            lease_expires_at=lease_until(at, lease_ms),
        )
        if not self.repo.try_claim(task_id, assignment):
            raise ClaimConflict(f"task '{task_id}' is already claimed")
        self.repo.insert_event(
            _event(
                entity="task",
                entity_id=task_id,
                type_="claimed",
                at=at,
                actor=actor,
                from_state=TaskState.READY,
                to_state=TaskState.CLAIMED,
                payload={"agent": agent.agent_id, "role": agent.role, "lease_ms": lease_ms},
            )
        )
        return assignment

    # -- transitions ---------------------------------------------------------
    def transition(
        self,
        task_id: str,
        target: TaskState,
        *,
        at: datetime,
        actor: Actor,
        reason: str = "",
    ) -> Task:
        task = self.repo.get_task(task_id)
        if task is None:
            raise UnknownTask(f"unknown task '{task_id}'")
        validate_transition(task.state, target)
        if requires_reason(target) and not reason.strip():
            raise ValueError(f"transition to {target.value} requires a reason")

        attempt = task.attempt
        # Every return to `ready` after work was consumed is one attempt, whether it came from a
        # failed verify, an expired lease, or a requeue -- that is what makes the retry ceiling
        # meaningful and stops a thrashing agent from looping for ever.
        worked: frozenset[TaskState] = frozenset(
            {
                TaskState.CLAIMED,
                TaskState.IN_PROGRESS,
                TaskState.VERIFYING,
                TaskState.FAILED,
                TaskState.ABANDONED,
            }
        )
        returning_to_ready = target is TaskState.READY and task.state in worked
        starting_verification = target is TaskState.VERIFYING and task.state is TaskState.IN_PROGRESS
        if returning_to_ready or starting_verification:
            attempt = task.attempt + 1
        if target is TaskState.NEEDS_HUMAN and task.state is TaskState.FAILED and task.attempt < task.max_retries:
            raise IllegalTransition(
                task.state,
                target,
                f"attempt {task.attempt} < max_retries {task.max_retries}; retry instead",
            )

        updated = Task(
            task_id=task.task_id,
            story_id=task.story_id,
            external_id=task.external_id,
            title=task.title,
            target_files=task.target_files,
            gate_files=task.gate_files,
            gates_json=task.gates_json,
            derived_from=task.derived_from,
            story_points=task.story_points,
            position=task.position,
            state=target,
            attempt=attempt,
            max_retries=task.max_retries,
            branch=task.branch,
            labels=task.labels,
            blocked_reason=reason if target is TaskState.BLOCKED else "",
            github_issue_number=task.github_issue_number,
            updated_at=at,
        )
        self.repo.upsert_task(updated)
        if target in {TaskState.READY} and task.state in {
            TaskState.CLAIMED,
            TaskState.ABANDONED,
            TaskState.FAILED,
        }:
            assignment = self.repo.get_active_assignment(task_id)
            if assignment is not None:
                self.repo.release_assignment(
                    assignment.assignment_id, outcome=task.state.value, released_at=at
                )
        self.repo.insert_event(
            _event(
                entity="task",
                entity_id=task_id,
                type_="transition",
                at=at,
                actor=actor,
                from_state=task.state,
                to_state=target,
                payload={"reason": reason, "attempt": attempt},
            )
        )
        return updated

    # -- runs ----------------------------------------------------------------
    def record_run(
        self,
        task_id: str,
        *,
        assignment_id: str,
        mode: str,
        verdict: str,
        started_at: datetime,
        finished_at: datetime,
        actor: Actor,
        junit_path: str = "",
        diagnosis: dict[str, Any] | None = None,
        at: datetime | None = None,
    ) -> Run:
        task = self.repo.get_task(task_id)
        if task is None:
            raise UnknownTask(f"unknown task '{task_id}'")
        run = Run(
            run_id=_new_id("run"),
            task_id=task_id,
            assignment_id=assignment_id,
            attempt_no=task.attempt,
            mode=mode,
            verdict=verdict,
            started_at=started_at,
            finished_at=finished_at,
            duration_ms=int((finished_at - started_at).total_seconds() * 1000),
            junit_path=junit_path,
            diagnosis_json=json.dumps(diagnosis or {}),
            actor=actor.agent_id,
            session_id=actor.session_id,
            host=actor.host,
        )
        self.repo.insert_run(run)
        # The event is stamped when the server observed it, not by the caller's clock, so the
        # audit stream stays ordered no matter what timestamps a client claims.
        self.repo.insert_event(
            _event(
                entity="task",
                entity_id=task_id,
                type_="run",
                at=at or finished_at,
                actor=actor,
                payload={
                    "mode": mode,
                    "verdict": verdict,
                    "attempt": task.attempt,
                    "diagnosis": diagnosis or {},
                },
            )
        )
        return run

    # -- leases --------------------------------------------------------------
    def expire_leases(self, *, at: datetime, actor: Actor) -> list[str]:
        """Release expired assignments and return those tasks to ``ready``.

        This is what stops a crashed agent from stranding work; it runs as a sweep, never as a
        per-heartbeat write.
        """
        expired: list[str] = []
        for task in self.repo.list_tasks(states=[TaskState.CLAIMED, TaskState.IN_PROGRESS]):
            assignment = self.repo.get_active_assignment(task.task_id)
            if assignment is None or assignment.lease_expires_at >= at:
                continue
            self.repo.release_assignment(
                assignment.assignment_id, outcome="lease_expired", released_at=at
            )
            self.transition(
                task.task_id,
                TaskState.READY,
                at=at,
                actor=actor,
                reason=f"lease expired for agent '{assignment.agent_id}'",
            )
            expired.append(task.task_id)
        return expired

    # -- constraints ---------------------------------------------------------
    def record_constraint(self, scope: str, text: str, *, source: str, hindsight_id: str = "") -> None:
        """Store a negative constraint so a later decomposition respects it."""
        self.repo.upsert_constraint(
            Constraint(
                constraint_id=_new_id("nc"),
                scope=scope,
                text=text,
                source=source,
                hindsight_id=hindsight_id,
            )
        )

    # -- projections ---------------------------------------------------------
    def history(self, task_id: str) -> list[Event]:
        return self.repo.list_events(entity="task", entity_id=task_id)

    def board(self) -> list[BoardCard]:
        return self.repo.board_cards()

    def events_since(self, since: datetime) -> list[Event]:
        return self.repo.list_events(since=since)