"""Dispatch-plane records: what is stored, independent of the storage backend.

These are plain frozen dataclasses rather than Pydantic models on purpose: they are the
*storage* vocabulary (rows), while the API vocabulary lives in :mod:`src.dispatch.api`. The
repository protocol in :mod:`src.dispatch.repository` is expressed in these types so SQLite
(dev/test) and Postgres (production) can share every code path.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from src.dispatch.state import TaskState


@dataclass(frozen=True)
class Agent:
    """A registered agent. Identity is *asserted*, not verified (the API carries no auth)."""

    agent_id: str
    display_name: str
    role: str
    session_id: str = ""
    host: str = ""
    capabilities: tuple[str, ...] = ()
    status: str = "online"
    last_seen_at: datetime | None = None


@dataclass(frozen=True)
class Task:
    """One dispatchable unit of work projected from a ``WorkflowTaskNode``."""

    task_id: str
    story_id: str
    external_id: str
    title: str
    target_files: tuple[str, ...]
    gate_files: tuple[str, ...]
    gates_json: str
    derived_from: tuple[str, ...]
    story_points: int
    position: float
    state: TaskState
    attempt: int = 0
    max_retries: int = 3
    branch: str = ""
    labels: tuple[str, ...] = ()
    blocked_reason: str = ""
    github_issue_number: int | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True)
class Assignment:
    """Who holds a task right now, and for how long."""

    assignment_id: str
    task_id: str
    agent_id: str
    role: str
    claimed_at: datetime
    lease_expires_at: datetime
    heartbeat_at: datetime | None = None
    released_at: datetime | None = None
    outcome: str = ""


@dataclass(frozen=True)
class Run:
    """One verify/implement attempt against a task."""

    run_id: str
    task_id: str
    assignment_id: str
    attempt_no: int
    mode: str
    verdict: str
    started_at: datetime
    finished_at: datetime | None = None
    duration_ms: int | None = None
    junit_path: str = ""
    diagnosis_json: str = ""
    actor: str = ""
    session_id: str = ""
    host: str = ""


@dataclass(frozen=True)
class Event:
    """An append-only audit record. The board and the GitHub projection are derived from these."""

    event_id: str
    entity: str
    entity_id: str
    type: str
    payload_json: str
    actor: str
    session_id: str
    host: str
    at: datetime
    from_state: str = ""
    to_state: str = ""


@dataclass(frozen=True)
class Constraint:
    """A negative constraint: something that was tried and failed, to be respected later."""

    constraint_id: str
    scope: str
    text: str
    source: str
    hindsight_id: str = ""


@dataclass(frozen=True)
class GithubSync:
    """Projection bookkeeping so a crashed sync resumes instead of duplicating work."""

    entity_type: str
    entity_id: str
    gh_node_id: str = ""
    gh_number: int | None = None
    field_hashes_json: str = "{}"
    synced_at: datetime | None = None


@dataclass(frozen=True)
class BoardCard:
    """A card as the (future) kanban UI consumes it -- a projection, never a source of truth."""

    task_id: str
    story_id: str
    title: str
    state: TaskState
    position: float
    assignee: str = ""
    role: str = ""
    attempt: int = 0
    max_retries: int = 3
    blocked_reason: str = ""
    labels: tuple[str, ...] = ()
    story_points: int = 0
    github_issue_number: int | None = None
    updated_at: datetime | None = None
    ac_markers: tuple[str, ...] = field(default_factory=tuple)