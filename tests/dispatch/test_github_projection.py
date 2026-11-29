"""Projection tests: fixture client, no network, no Postgres, no GitHub credentials."""

from __future__ import annotations

from datetime import UTC, datetime

from src.dispatch.github_projects import GithubProjection, ProjectsClient, board_columns
from src.dispatch.models import Agent, Task
from src.dispatch.repository import SqliteRepository
from src.dispatch.service import Actor, DispatchService
from src.dispatch.state import TaskState

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)


class FakeProjectsClient:
    """Records calls instead of making them."""

    def __init__(self) -> None:
        self.issues: list[dict[str, object]] = []
        self.comments: list[dict[str, object]] = []
        self.fields: list[dict[str, object]] = []
        self.ensure_calls = 0
        self.next_issue = 100

    def add_issue(self, *, owner: str, repo: str, title: str, body: str, labels: list[str]) -> int:
        self.issues.append({"owner": owner, "repo": repo, "title": title, "labels": labels})
        self.next_issue += 1
        return self.next_issue

    def comment(self, *, issue: int, body: str) -> None:
        self.comments.append({"issue": issue, "body": body})

    def close_issue(self, *, issue: int, state_reason: str = "completed") -> None:
        self.issues.append({"issue": issue, "closed": state_reason})

    def add_issue_to_project(self, *, project_number: int, issue: int) -> str:
        return f"PVTI_{issue}"

    def add_draft_to_project(self, *, project_number: int, title: str) -> str:
        return f"PVTD_{len(self.issues)}"

    def ensure_fields(self, *, project_number: int) -> dict[str, str]:
        self.ensure_calls += 1
        return {"Status": "PVTF_status"}

    def set_field(
        self, *, project_number: int, item_node_id: str, field_name: str, value: str | int | None
    ) -> None:
        self.fields.append({"item": item_node_id, "field": field_name, "value": value})


def _task(task_id: str = "task-a") -> Task:
    return Task(
        task_id=task_id,
        story_id="story-1",
        external_id="",
        title="AC-1: paddle stays in bounds",
        target_files=("src/features/task-a.py",),
        gate_files=("tests/gates/test_task_a.py",),
        gates_json="[]",
        derived_from=("epic:epic-pong", "story:story-1", "ac:1"),
        story_points=2,
        position=1.0,
        state=TaskState.READY,
    )


def _setup() -> tuple[GithubProjection, FakeProjectsClient, DispatchService]:
    repo = SqliteRepository()
    service = DispatchService(repo)
    client = FakeProjectsClient()
    return GithubProjection(repo, client), client, service


def test_backlog_tasks_get_no_issue() -> None:
    projection, client, service = _setup()
    backlog = Task(
        task_id="task-a",
        story_id="story-1",
        external_id="",
        title=_task().title,
        target_files=_task().target_files,
        gate_files=_task().gate_files,
        gates_json="[]",
        derived_from=_task().derived_from,
        story_points=2,
        position=1.0,
        state=TaskState.BACKLOG,
    )
    service.repo.upsert_task(backlog)
    plan = projection.plan()
    assert plan.issues_to_create == []
    assert plan.fields_to_set == []
    projection.apply()
    assert client.issues == []


def test_ready_task_materialises_an_issue_lazily() -> None:
    projection, client, service = _setup()
    service.repo.upsert_task(_task())
    plan = projection.plan()
    assert [task_id for task_id, _ in plan.issues_to_create] == ["task-a"]

    projection.apply()
    assert len(client.issues) == 1
    assert client.issues[0]["labels"] == ["agent-task"]
    assert client.ensure_calls == 1

    # Second pass must not create a duplicate issue (resumable, idempotent).
    projection.apply()
    assert len(client.issues) == 1
    assert projection.plan().issues_to_create == []


def test_field_changes_are_projected_only_when_the_hash_moves() -> None:
    projection, client, service = _setup()
    service.repo.upsert_task(_task())
    projection.apply()
    baseline = len(client.fields)

    # Same state again -> no new field writes.
    projection.apply()
    assert len(client.fields) == baseline

    # A state change moves the hash -> fields are written again.
    moved = Task(
        task_id=_task().task_id,
        story_id="story-1",
        external_id="",
        title=_task().title,
        target_files=_task().target_files,
        gate_files=_task().gate_files,
        gates_json="[]",
        derived_from=_task().derived_from,
        story_points=2,
        position=1.0,
        state=TaskState.IN_PROGRESS,
    )
    service.repo.upsert_task(moved)
    projection.apply()
    assert len(client.fields) > baseline
    written = {field["field"] for field in client.fields}
    assert "Status" in written
    assert "Retry Count" in written


def test_events_render_comments_and_heartbeats_do_not() -> None:
    projection, _client, service = _setup()
    service.plan_tasks([_task()])
    service.register_agent(
        Agent(agent_id="impl-1", display_name="Impl", role="implementer"), at=NOW, actor=Actor("impl-1")
    )
    assignment = service.claim(
        "task-a", agent=Agent(agent_id="impl-1", display_name="Impl", role="implementer"),
        at=NOW, actor=Actor("impl-1"),
    )
    service.transition("task-a", TaskState.IN_PROGRESS, at=NOW, actor=Actor("impl-1"))
    service.transition("task-a", TaskState.VERIFYING, at=NOW, actor=Actor("impl-1"))
    service.record_run(
        "task-a",
        assignment_id=assignment.assignment_id,
        mode="verify",
        verdict="RED",
        started_at=NOW,
        finished_at=NOW,
        actor=Actor("impl-1"),
        diagnosis={"classification": "MISSING_MODULE"},
    )

    events = service.history("task-a")
    rendered = projection.comments_for_events(events)
    assert any("Attempt 1" in body and "RED" in body for _, body in rendered)
    assert all("heartbeat" not in body.lower() for _, body in rendered)


def test_board_columns_group_and_preserve_order() -> None:
    _projection, _client, service = _setup()
    service.plan_tasks([_task("task-a")])
    earlier = Task(
        task_id="task-b",
        story_id="story-1",
        external_id="",
        title=_task().title,
        target_files=("src/features/task-b.py",),
        gate_files=("tests/gates/test_task_b.py",),
        gates_json="[]",
        derived_from=("epic:epic-pong", "story:story-1", "ac:1"),
        story_points=2,
        position=0.5,
        state=TaskState.READY,
    )
    service.repo.upsert_task(earlier)
    grouped = board_columns(service.board())
    assert grouped["ready"] == ["task-b", "task-a"]


def test_projection_client_is_protocol_shaped() -> None:
    # The fixture must satisfy the documented seam, so the adapter can be swapped for `gh`.
    assert isinstance(FakeProjectsClient(), ProjectsClient)
    projection, _client, _service = _setup()
    assert isinstance(projection.client, FakeProjectsClient)