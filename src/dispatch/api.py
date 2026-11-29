"""The dispatch-plane REST API (no authentication -- loopback/Caddy only by design).

The future kanban UI, the MCP server and the pipeline dispatcher are all clients of this API.
Postgres is authoritative; this service only guards transitions, records events and projects
state. Binding defaults to loopback because agent identity is asserted, never verified: see
``docs/08_Intent_and_Dispatch_Plane.md`` §2 rule 4 for the accepted risk.
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from src.dispatch.models import Agent, BoardCard, Task
from src.dispatch.repository import Repository, SqliteRepository
from src.dispatch.service import Actor, ClaimConflict, DispatchService, UnknownTask
from src.dispatch.state import IllegalTransition, TaskState

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8787


# -- request / response models ------------------------------------------------
class AgentIn(BaseModel):
    agent_id: str = Field(..., min_length=1)
    display_name: str = Field(..., min_length=1)
    role: str = Field(..., min_length=1)
    capabilities: list[str] = Field(default_factory=list)


class ClaimIn(BaseModel):
    agent_id: str = Field(..., min_length=1)
    lease_ms: int = Field(default=600_000, gt=0)


class TransitionIn(BaseModel):
    to: TaskState
    reason: str = ""


class TaskIn(BaseModel):
    task_id: str = Field(..., pattern=r"^task-[a-z0-9-]+$")
    story_id: str = Field(..., min_length=1)
    title: str = Field(..., min_length=1)
    target_files: list[str] = Field(..., min_length=1)
    gate_files: list[str] = Field(default_factory=list)
    gates_json: str = "[]"
    derived_from: list[str] = Field(default_factory=list)
    story_points: int = Field(default=0, ge=0)
    attempt: int = Field(default=0, ge=0)
    max_retries: int = Field(default=3, ge=1)
    branch: str = ""
    labels: list[str] = Field(default_factory=list)
    github_issue_number: int | None = None


class RunIn(BaseModel):
    mode: str = Field(..., min_length=1)
    verdict: str = Field(..., min_length=1)
    started_at: datetime
    finished_at: datetime
    junit_path: str = ""
    diagnosis: dict[str, Any] = Field(default_factory=dict)


class ConstraintIn(BaseModel):
    scope: str = Field(..., min_length=1)
    text: str = Field(..., min_length=1)
    source: str = Field(..., min_length=1)
    hindsight_id: str = ""


def create_app(repository: Repository | None = None) -> FastAPI:
    """Build the API. ``repository`` injection is what lets tests run on SQLite."""

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> Any:
        yield
        app.state.dispatch_service.repo.close()

    app = FastAPI(
        title="Intent & Dispatch Plane",
        description="Story-based intent, recursive decomposition, and the dispatch/assignment plane.",
        version="0.1.0",
        lifespan=lifespan,
    )
    repo = repository or SqliteRepository()
    app.state.dispatch_service = DispatchService(repo)

    def service() -> DispatchService:
        return app.state.dispatch_service  # type: ignore[no-any-return]

    def actor() -> Actor:
        """Identity asserted by the caller (no auth), so the headers are the audit trail."""
        return Actor(
            agent_id=os.environ.get("DISPATCH_ACTOR", "api"),
            session_id=os.environ.get("DISPATCH_SESSION", ""),
            host=os.environ.get("DISPATCH_HOST", ""),
        )

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    # -- agents ---------------------------------------------------------------
    @app.post("/agents/register", status_code=201)
    def register_agent(
        body: AgentIn,
        svc: DispatchService = Depends(service),
        caller: Actor = Depends(actor),
    ) -> dict[str, Any]:
        registered = svc.register_agent(
            Agent(
                agent_id=body.agent_id,
                display_name=body.display_name,
                role=body.role,
                capabilities=tuple(body.capabilities),
            ),
            at=datetime.now(tz=None).astimezone(),
            actor=caller,
        )
        return {"agent_id": registered.agent_id, "role": registered.role, "status": registered.status}

    @app.post("/agents/{agent_id}/heartbeat")
    def heartbeat(
        agent_id: str,
        svc: DispatchService = Depends(service),
        caller: Actor = Depends(actor),
        lease_ms: int = 600_000,
    ) -> dict[str, str]:
        try:
            svc.heartbeat(agent_id, at=datetime.now(tz=None).astimezone(), actor=caller, lease_ms=lease_ms)
        except UnknownTask as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"agent_id": agent_id, "status": "ok"}

    @app.get("/agents")
    def list_agents(svc: DispatchService = Depends(service)) -> list[dict[str, Any]]:
        return [
            {
                "agent_id": agent.agent_id,
                "display_name": agent.display_name,
                "role": agent.role,
                "status": agent.status,
                "last_seen_at": agent.last_seen_at,
            }
            for agent in svc.repo.list_agents()
        ]

    # -- planning -------------------------------------------------------------
    @app.post("/tasks/plan")
    def plan_tasks(
        bodies: list[TaskIn],
        svc: DispatchService = Depends(service),
        caller: Actor = Depends(actor),
    ) -> dict[str, Any]:
        tasks = [
            Task(
                task_id=body.task_id,
                story_id=body.story_id,
                external_id=body.task_id,
                title=body.title,
                target_files=tuple(body.target_files),
                gate_files=tuple(body.gate_files),
                gates_json=body.gates_json,
                derived_from=tuple(body.derived_from),
                story_points=body.story_points,
                position=0.0,
                state=TaskState.READY,
                attempt=body.attempt,
                max_retries=body.max_retries,
                branch=body.branch,
                labels=tuple(body.labels),
                github_issue_number=body.github_issue_number,
            )
            for body in bodies
        ]
        planned = svc.plan_tasks(tasks)
        svc.repo.insert_event(
            __import__("src.dispatch.models", fromlist=["Event"]).Event(
                event_id=_event_id(),
                entity="plan",
                entity_id=",".join(task.task_id for task in planned),
                type="planned",
                payload_json="{}",
                actor=caller.agent_id,
                session_id=caller.session_id,
                host=caller.host,
                at=datetime.now(tz=None).astimezone(),
            )
        )
        return {"planned": len(planned), "tasks": [task.task_id for task in planned]}

    @app.get("/tasks/ready")
    def ready_tasks(svc: DispatchService = Depends(service), role: str = "") -> list[dict[str, Any]]:
        return [_card_view(task) for task in svc.ready_tasks(role=role)]

    # -- claims and transitions ----------------------------------------------
    @app.post("/tasks/{task_id}/claim", status_code=201)
    def claim_task(
        task_id: str,
        body: ClaimIn,
        svc: DispatchService = Depends(service),
        caller: Actor = Depends(actor),
    ) -> dict[str, Any]:
        agent = svc.repo.get_agent(body.agent_id)
        if agent is None:
            raise HTTPException(status_code=404, detail=f"unknown agent '{body.agent_id}'")
        try:
            assignment = svc.claim(
                task_id, agent=agent, at=datetime.now(tz=None).astimezone(), actor=caller, lease_ms=body.lease_ms
            )
        except ClaimConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except UnknownTask as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            "assignment_id": assignment.assignment_id,
            "task_id": task_id,
            "agent_id": body.agent_id,
            "lease_expires_at": assignment.lease_expires_at,
        }

    @app.post("/tasks/{task_id}/transition")
    def transition_task(
        task_id: str,
        body: TransitionIn,
        svc: DispatchService = Depends(service),
        caller: Actor = Depends(actor),
    ) -> dict[str, Any]:
        try:
            updated = svc.transition(
                task_id, body.to, at=datetime.now(tz=None).astimezone(), actor=caller, reason=body.reason
            )
        except UnknownTask as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except IllegalTransition as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return _card_view(updated)

    @app.post("/tasks/{task_id}/runs", status_code=201)
    def record_run(
        task_id: str,
        body: RunIn,
        svc: DispatchService = Depends(service),
        caller: Actor = Depends(actor),
    ) -> dict[str, Any]:
        assignment = svc.repo.get_active_assignment(task_id)
        assignment_id = assignment.assignment_id if assignment else ""
        try:
            run = svc.record_run(
                task_id,
                assignment_id=assignment_id,
                mode=body.mode,
                verdict=body.verdict,
                started_at=body.started_at,
                finished_at=body.finished_at,
                actor=caller,
                at=datetime.now(tz=None).astimezone(),
                junit_path=body.junit_path,
                diagnosis=body.diagnosis,
            )
        except UnknownTask as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            "run_id": run.run_id,
            "task_id": task_id,
            "attempt_no": run.attempt_no,
            "verdict": run.verdict,
            "duration_ms": run.duration_ms,
        }

    @app.get("/tasks/{task_id}/history")
    def task_history(task_id: str, svc: DispatchService = Depends(service)) -> list[dict[str, Any]]:
        return [
            {
                "event_id": event.event_id,
                "type": event.type,
                "from_state": event.from_state,
                "to_state": event.to_state,
                "actor": event.actor,
                "at": event.at,
                "payload": event.payload_json,
            }
            for event in svc.history(task_id)
        ]

    # -- projections ----------------------------------------------------------
    @app.get("/board")
    def board(svc: DispatchService = Depends(service), states: str = "") -> dict[str, Any]:
        wanted = {TaskState(state) for state in states.split(",") if state.strip()}
        cards = [
            _card_view(card)
            for card in svc.board()
            if not wanted or card.state in wanted
        ]
        return {"columns": [state.value for state in _COLUMN_ORDER], "cards": cards}

    @app.get("/events")
    def events(
        svc: DispatchService = Depends(service), since: datetime | None = None
    ) -> list[dict[str, Any]]:
        stream = (
            svc.events_since(since) if since else sorted(svc.repo.list_events(), key=lambda e: (e.at, e.event_id))
        )
        return [
            {
                "event_id": event.event_id,
                "entity": event.entity,
                "entity_id": event.entity_id,
                "type": event.type,
                "actor": event.actor,
                "at": event.at,
                "from_state": event.from_state,
                "to_state": event.to_state,
            }
            for event in stream
        ]

    @app.post("/sweeps/leases")
    def sweep_leases(
        svc: DispatchService = Depends(service), caller: Actor = Depends(actor)
    ) -> dict[str, Any]:
        expired = svc.expire_leases(at=datetime.now(tz=None).astimezone(), actor=caller)
        return {"expired": expired}

    @app.post("/sweeps/github")
    def sweep_github(
        svc: DispatchService = Depends(service), caller: Actor = Depends(actor)
    ) -> dict[str, Any]:
        """Placeholder: the GitHub projection adapter (SD-5) is registered separately."""
        return {"projected": [], "detail": "register a projection adapter via set_projection_adapter()"}

    @app.post("/constraints", status_code=201)
    def create_constraint(body: ConstraintIn, svc: DispatchService = Depends(service)) -> dict[str, str]:
        svc.record_constraint(
            body.scope, body.text, source=body.source, hindsight_id=body.hindsight_id
        )
        return {"scope": body.scope, "status": "recorded"}

    @app.get("/constraints")
    def list_constraints(svc: DispatchService = Depends(service), scope: str = "") -> list[dict[str, str]]:
        return [
            {"constraint_id": item.constraint_id, "scope": item.scope, "text": item.text}
            for item in svc.repo.list_constraints(scope=scope)
        ]

    return app


_COLUMN_ORDER: tuple[TaskState, ...] = (
    TaskState.BACKLOG,
    TaskState.READY,
    TaskState.IN_PROGRESS,
    TaskState.VERIFYING,
    TaskState.BLOCKED,
    TaskState.DONE,
)


def _card_view(card: BoardCard | Task) -> dict[str, Any]:
    """One card shape for both a stored task and a projected board card."""
    labels = tuple(card.labels)
    ac_markers = (
        card.ac_markers
        if isinstance(card, BoardCard)
        else tuple(marker for marker in card.derived_from if marker.startswith("ac:"))
    )
    return {
        "task_id": card.task_id,
        "story_id": card.story_id,
        "title": card.title,
        "state": card.state.value,
        "position": card.position,
        "assignee": getattr(card, "assignee", ""),
        "attempt": card.attempt,
        "max_retries": card.max_retries,
        "blocked_reason": card.blocked_reason,
        "labels": list(labels),
        "story_points": card.story_points,
        "github_issue_number": card.github_issue_number,
        "updated_at": card.updated_at,
        "ac_markers": list(ac_markers),
    }


def _event_id() -> str:
    from uuid import uuid4

    return f"evt-{uuid4().hex}"


app = create_app()


def main() -> None:  # pragma: no cover - console entry point
    import uvicorn

    uvicorn.run(
        "src.dispatch.api:app",
        host=os.environ.get("DISPATCH_HOST", DEFAULT_HOST),
        port=int(os.environ.get("DISPATCH_PORT", DEFAULT_PORT)),
        factory=False,
    )


if __name__ == "__main__":  # pragma: no cover
    main()