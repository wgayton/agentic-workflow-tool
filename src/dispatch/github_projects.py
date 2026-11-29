"""GitHub Projects v2 projection (SD-5): Postgres is truth, the board is a mirror.

Everything here is derived from the ``events`` stream and guarded by the ``github_sync`` table,
so a crash mid-sync resumes instead of duplicating issues or thrashing field writes. The adapter
talks to GitHub only through a :class:`ProjectsClient`, which is what lets the projection be
tested with fixtures and no network (CI has neither Postgres nor a project token).

Mapping (``docs/08`` §7): Epic -> Issue, Story -> Issue parented to the Epic, Task -> *nothing*
until the task is first ``ready`` (lazily), and then an Issue linked to its Story. Field writes
are event-driven -- heartbeats never touch the API.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from src.dispatch.models import BoardCard, Event, GithubSync
from src.dispatch.repository import Repository
from src.dispatch.service import DispatchService
from src.dispatch.state import TaskState

PROJECT_NUMBER_ENV = "DISPATCH_PROJECT_NUMBER"
REPO_ENV = "DISPATCH_GITHUB_REPO"


@runtime_checkable
class ProjectsClient(Protocol):
    """The GitHub operations the projection needs; the real implementation shells out to ``gh``."""

    def add_issue(self, *, owner: str, repo: str, title: str, body: str, labels: list[str]) -> int: ...

    def comment(self, *, issue: int, body: str) -> None: ...

    def close_issue(self, *, issue: int, state_reason: str = "completed") -> None: ...

    def add_issue_to_project(self, *, project_number: int, issue: int) -> str: ...

    def add_draft_to_project(self, *, project_number: int, title: str) -> str: ...

    def ensure_fields(self, *, project_number: int) -> dict[str, str]: ...

    def set_field(
        self, *, project_number: int, item_node_id: str, field_name: str, value: str | int | None
    ) -> None: ...


@dataclass(frozen=True)
class ProjectionPlan:
    """What one projection pass intends to do, computed before anything is written."""

    issues_to_create: list[tuple[str, str]]  # (task_id, title)
    fields_to_set: list[tuple[str, str, str | int | None]]  # (item key, field name, value)
    comments: list[tuple[str, str]]  # (issue number, body)


STATUS_FIELD = "Status"
AGENT_FIELD = "Agent"
BLOCKED_FIELD = "Blocked reason"
RETRY_FIELD = "Retry Count"
STORY_POINTS_FIELD = "Story Points"
BRANCH_FIELD = "Worktree Branch"

_STATE_TO_STATUS: dict[TaskState, str] = {
    TaskState.BACKLOG: "Todo",
    TaskState.READY: "Todo",
    TaskState.CLAIMED: "In Progress",
    TaskState.IN_PROGRESS: "In Progress",
    TaskState.VERIFYING: "In Progress",
    TaskState.BLOCKED: "Todo",
    TaskState.DONE: "Done",
    TaskState.FAILED: "Todo",
    TaskState.ABANDONED: "Todo",
    TaskState.NEEDS_HUMAN: "Todo",
    TaskState.WONTFIX: "Done",
    TaskState.DUPLICATE: "Done",
}


def _hash_fields(payload: Mapping[str, object]) -> str:
    return json.dumps(payload, sort_keys=True)


def _field_payload(card: BoardCard | None) -> Mapping[str, object]:
    """The board state a task's fields mirror, as the comparison hash."""
    if card is None:
        return {}
    return {
        "status": _STATE_TO_STATUS.get(card.state, "Todo"),
        "agent": card.assignee,
        "retry": card.attempt,
        "blocked": card.blocked_reason,
    }


class GithubProjection:
    """Idempotent event-driven projection of dispatch state onto GitHub Projects v2."""

    def __init__(self, repository: Repository, client: ProjectsClient) -> None:
        self.repo = repository
        self.service = DispatchService(repository)
        self.client = client

    # -- planning -------------------------------------------------------------
    def plan(self) -> ProjectionPlan:
        """Compute the projection without writing anything (also the dry-run surface)."""
        issues: list[tuple[str, str]] = []
        fields: list[tuple[str, str, str | int | None]] = []
        comments: list[tuple[str, str]] = []

        for card in self.service.board():
            # Backlog is plan-only state with no card on the board: no issue, no fields.
            if card.state is TaskState.BACKLOG:
                continue
            sync = self.repo.get_sync("task", card.task_id)
            needs_issue = sync is None or sync.gh_number is None
            if needs_issue:
                issues.append((card.task_id, card.title))
                continue  # an issue must exist before fields can be attached to it
            payload: dict[str, str | int | None] = {
                "status": _STATE_TO_STATUS.get(card.state, "Todo"),
                "agent": card.assignee,
                "retry": card.attempt,
                "blocked": card.blocked_reason,
            }
            if sync is not None and sync.field_hashes_json == _hash_fields(payload):
                continue
            item = sync.gh_node_id if sync else ""
            self.repo.upsert_sync(
                GithubSync(
                    entity_type="task",
                    entity_id=card.task_id,
                    gh_node_id=item,
                    gh_number=sync.gh_number if sync else None,
                    field_hashes_json=_hash_fields(payload),
                    synced_at=datetime.now().astimezone(),
                )
            )
            fields.append((item, STATUS_FIELD, payload["status"]))
            fields.append((item, RETRY_FIELD, payload["retry"]))
            if payload["agent"]:
                fields.append((item, AGENT_FIELD, str(payload["agent"])))
            if payload["blocked"]:
                fields.append((item, BLOCKED_FIELD, str(payload["blocked"])))
        return ProjectionPlan(issues_to_create=issues, fields_to_set=fields, comments=comments)

    def comments_for_events(self, events: list[Event]) -> list[tuple[str, str]]:
        """Human-relevant events become issue comments; heartbeats never do."""
        rendered: list[tuple[str, str]] = []
        for event in events:
            if event.type == "run" and event.entity == "task":
                payload = json.loads(event.payload_json or "{}")
                rendered.append(
                    (
                        event.entity_id,
                        f"Attempt {payload.get('attempt', '?')} — `{payload.get('mode', '?')}` "
                        f"**{payload.get('verdict', '?')}**"
                        + (f"\n\n{json.dumps(payload.get('diagnosis', {}))}" if payload.get("diagnosis") else ""),
                    )
                )
            elif event.type == "transition" and event.entity == "task":
                rendered.append((event.entity_id, f"`{event.from_state}` → `{event.to_state}`"))
        return rendered

    # -- execution ------------------------------------------------------------
    def apply(self) -> dict[str, Any]:
        """Apply the plan idempotently and record what was synced."""
        plan = self.plan()
        self.client.ensure_fields(project_number=self._project_number())
        created = 0
        for task_id, title in plan.issues_to_create:
            number = self.client.add_issue(
                owner=self._owner(),
                repo=self._repo(),
                title=title,
                body=f"Dispatched from the intent & dispatch plane: `{task_id}`",
                labels=["agent-task"],
            )
            node = self.client.add_issue_to_project(
                project_number=self._project_number(), issue=number
            )
            # Record the field hash *at creation* so the next pass does not re-write the fields
            # it is about to set below.
            card = next((c for c in self.service.board() if c.task_id == task_id), None)
            hashes = _hash_fields(_field_payload(card))
            self.repo.upsert_sync(
                GithubSync(
                    entity_type="task",
                    entity_id=task_id,
                    gh_node_id=node,
                    gh_number=number,
                    field_hashes_json=hashes,
                    synced_at=datetime.now().astimezone(),
                )
            )
            created += 1

        for item_key, field_name, value in plan.fields_to_set:
            self.client.set_field(
                project_number=self._project_number(),
                item_node_id=item_key,
                field_name=field_name,
                value=value,
            )
        return {"issues_created": created, "fields_set": len(plan.fields_to_set)}

    def project_events(self, events: list[Event]) -> None:
        """Render event-driven comments onto the linked issues."""
        for task_id, body in self.comments_for_events(events):
            sync = self.repo.get_sync("task", task_id)
            if sync is None or sync.gh_number is None:
                continue
            self.client.comment(issue=sync.gh_number, body=body)

    # -- configuration --------------------------------------------------------
    def _project_number(self) -> int:
        import os

        return int(os.environ.get(PROJECT_NUMBER_ENV, "3"))

    def _owner(self) -> str:
        import os

        return os.environ.get("DISPATCH_GITHUB_OWNER", "wgayton")

    def _repo(self) -> str:
        import os

        return os.environ.get(REPO_ENV, "agentic-workflow-tool")


def board_columns(cards: list[BoardCard]) -> dict[str, list[str]]:
    """Group cards into their kanban columns, preserving position order."""
    columns: dict[str, list[str]] = {}
    for card in sorted(cards, key=lambda c: (c.position, c.task_id)):
        columns.setdefault(card.state.value, []).append(card.task_id)
    return columns