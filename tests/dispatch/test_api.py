"""REST API contract tests (SQLite-backed, no network, no Postgres, no clock dependence beyond
the request itself)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from src.dispatch.api import create_app

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)


@pytest.fixture()
def client() -> TestClient:
    return TestClient(create_app())


def _agent(agent_id: str = "impl-1") -> dict[str, object]:
    return {"agent_id": agent_id, "display_name": f"Agent {agent_id}", "role": "implementer"}


def _task(task_id: str = "task-a") -> dict[str, object]:
    return {
        "task_id": task_id,
        "story_id": "story-1",
        "title": "AC-1: paddle stays in bounds",
        "target_files": [f"src/features/{task_id}.py"],
        "gate_files": [f"tests/gates/test_{task_id}.py"],
        "derived_from": ["epic:epic-pong", "story:story-1", "ac:1"],
        "story_points": 2,
    }


def _claim(client: TestClient, task_id: str = "task-a", agent_id: str = "impl-1") -> dict[str, object]:
    response = client.post(
        f"/tasks/{task_id}/claim", json={"agent_id": agent_id, "lease_ms": 600_000}
    )
    assert response.status_code == 201, response.text
    return response.json()  # type: ignore[no-any-return]


def _advance(client: TestClient, task_id: str, target: str, reason: str = "") -> dict[str, object]:
    response = client.post(
        f"/tasks/{task_id}/transition", json={"to": target, "reason": reason}
    )
    assert response.status_code == 200, response.text
    return response.json()  # type: ignore[no-any-return]


def test_health(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_plan_then_ready_lists_them_in_position_order(client: TestClient) -> None:
    client.post("/agents/register", json=_agent())
    response = client.post("/tasks/plan", json=[_task("task-b"), _task("task-a")])
    assert response.status_code == 200
    assert response.json()["planned"] == 2

    ready = client.get("/tasks/ready").json()
    assert [card["task_id"] for card in ready] == ["task-a", "task-b"]


def test_claim_is_exclusive_and_reports_conflict(client: TestClient) -> None:
    client.post("/agents/register", json=_agent("impl-1"))
    client.post("/agents/register", json=_agent("impl-2"))
    client.post("/tasks/plan", json=[_task()])

    claimed = _claim(client, agent_id="impl-1")
    assert claimed["agent_id"] == "impl-1"

    conflict = client.post("/tasks/task-a/claim", json={"agent_id": "impl-2"})
    assert conflict.status_code == 409


def test_full_lifecycle_through_the_api(client: TestClient) -> None:
    client.post("/agents/register", json=_agent())
    client.post("/tasks/plan", json=[_task()])
    _claim(client)
    _advance(client, "task-a", "in_progress")
    _advance(client, "task-a", "verifying")

    runs = client.post(
        "/tasks/task-a/runs",
        json={
            "mode": "verify",
            "verdict": "GREEN",
            "started_at": NOW.isoformat(),
            "finished_at": (NOW + timedelta(seconds=30)).isoformat(),
            "junit_path": "reports/task-a.xml",
        },
    )
    assert runs.status_code == 201
    body = runs.json()
    assert body["verdict"] == "GREEN"
    assert body["duration_ms"] == 30_000

    done = _advance(client, "task-a", "done")
    assert done["state"] == "done"
    assert done["attempt"] == 1

    history = client.get("/tasks/task-a/history").json()
    assert [event["type"] for event in history] == [
        "claimed",
        "transition",
        "transition",
        "run",
        "transition",
    ]


def test_illegal_transition_returns_409_naming_the_pair(client: TestClient) -> None:
    client.post("/tasks/plan", json=[_task()])
    response = client.post("/tasks/task-a/transition", json={"to": "done"})
    assert response.status_code == 409
    assert "ready -> done" in response.json()["detail"]


def test_blocked_without_a_reason_returns_422(client: TestClient) -> None:
    client.post("/tasks/plan", json=[_task()])
    response = client.post("/tasks/task-a/transition", json={"to": "blocked"})
    assert response.status_code == 422
    assert "requires a reason" in response.json()["detail"]


def test_heartbeat_on_unknown_agent_returns_404(client: TestClient) -> None:
    response = client.post("/agents/ghost/heartbeat")
    assert response.status_code == 404


def test_board_groups_by_state_with_column_order(client: TestClient) -> None:
    client.post("/agents/register", json=_agent())
    client.post("/tasks/plan", json=[_task("task-a"), _task("task-b")])
    board = client.get("/board").json()
    assert board["columns"] == ["backlog", "ready", "in_progress", "verifying", "blocked", "done"]
    ready_column = [card for card in board["cards"] if card["state"] == "ready"]
    assert {card["task_id"] for card in ready_column} == {"task-a", "task-b"}


def test_retry_reenters_ready_and_increments_the_attempt(client: TestClient) -> None:
    client.post("/agents/register", json=_agent())
    client.post("/tasks/plan", json=[_task()])
    claimed = _claim(client)
    _advance(client, "task-a", "in_progress")
    _advance(client, "task-a", "verifying")
    client.post(
        "/tasks/task-a/runs",
        json={
            "mode": "verify",
            "verdict": "RED",
            "started_at": NOW.isoformat(),
            "finished_at": (NOW + timedelta(seconds=5)).isoformat(),
            "diagnosis": {"classification": "MISSING_MODULE"},
        },
    )
    _advance(client, "task-a", "failed")
    retried = _advance(client, "task-a", "ready", reason="retry")
    assert retried["attempt"] == 2
    assert claimed["assignment_id"]


def test_constraints_round_trip(client: TestClient) -> None:
    client.post(
        "/constraints",
        json={"scope": "story-paddle-motion", "text": "no variable timestep", "source": "diagnostician"},
    )
    listed = client.get("/constraints").json()
    assert len(listed) == 1
    assert listed[0]["scope"] == "story-paddle-motion"
    scoped = client.get("/constraints?scope=story-ball-physics").json()
    assert scoped == []


def test_events_feed_is_append_only_and_filterable(client: TestClient) -> None:
    client.post("/agents/register", json=_agent())
    client.post("/tasks/plan", json=[_task()])
    _claim(client)
    events = client.get("/events").json()
    assert [event["type"] for event in events] == ["registered", "planned", "claimed"]
    for event in events:
        assert event["event_id"]