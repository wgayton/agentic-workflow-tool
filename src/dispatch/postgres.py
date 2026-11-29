"""PostgreSQL-backed repository. Same protocol as
:class:`~src.dispatch.repository.SqliteRepository`, so the service and the API are backend-agnostic.

Only *storage* differs between backends: rows in, rows out, and dialect-neutral SQL (atomic
conditional ``UPDATE`` guarded by a row-count check). The one Postgres-specific construct -- the
partial unique index enforcing a single active assignment per task -- lives in the migration
script, not here, so CI can exercise the identical logic on SQLite.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row

from src.dispatch.models import (
    Agent,
    Assignment,
    BoardCard,
    Constraint,
    Event,
    GithubSync,
    Run,
    Task,
)
from src.dispatch.repository import Repository, _dt, _json_list
from src.dispatch.state import TaskState

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


class PostgresRepository(Repository):
    """Production storage: the single source of truth for intent, plan and run state."""

    def __init__(self, dsn: str, *, apply_schema: bool = False) -> None:
        self._conn = psycopg.connect(dsn, autocommit=True, row_factory=dict_row)
        if apply_schema:
            self._conn.execute(SCHEMA_PATH.read_text(encoding="utf-8"))

    def close(self) -> None:
        self._conn.close()

    # -- agents ---------------------------------------------------------------
    def upsert_agent(self, agent: Agent) -> None:
        self._conn.execute(
            "INSERT INTO agents (agent_id, display_name, role, session_id, host,"
            " capabilities_json, status, last_seen_at)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s,%s)"
            " ON CONFLICT (agent_id) DO UPDATE SET"
            " display_name = EXCLUDED.display_name, role = EXCLUDED.role,"
            " session_id = EXCLUDED.session_id, host = EXCLUDED.host,"
            " capabilities_json = EXCLUDED.capabilities_json, status = EXCLUDED.status,"
            " last_seen_at = EXCLUDED.last_seen_at",
            (
                agent.agent_id,
                agent.display_name,
                agent.role,
                agent.session_id,
                agent.host,
                json.dumps(list(agent.capabilities)),
                agent.status,
                agent.last_seen_at,
            ),
        )

    def _agent_from(self, row: dict[str, Any]) -> Agent:
        return Agent(
            agent_id=str(row["agent_id"]),
            display_name=str(row["display_name"]),
            role=str(row["role"]),
            session_id=str(row["session_id"] or ""),
            host=str(row["host"] or ""),
            capabilities=_json_list(row["capabilities_json"]),
            status=str(row["status"]),
            last_seen_at=_parse_ts(row["last_seen_at"]),
        )

    def get_agent(self, agent_id: str) -> Agent | None:
        row = self._conn.execute("SELECT * FROM agents WHERE agent_id = %s", (agent_id,)).fetchone()
        return self._agent_from(row) if row else None

    def list_agents(self) -> list[Agent]:
        rows = self._conn.execute("SELECT * FROM agents ORDER BY agent_id").fetchall()
        return [self._agent_from(row) for row in rows]

    # -- tasks ----------------------------------------------------------------
    def upsert_task(self, task: Task) -> None:
        self._conn.execute(
            "INSERT INTO tasks (task_id, story_id, external_id, title, target_files_json,"
            " gate_files_json, gates_json, derived_from_json, story_points, position, state,"
            " attempt, max_retries, branch, labels_json, blocked_reason, github_issue_number,"
            " updated_at)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"
            " ON CONFLICT (task_id) DO UPDATE SET"
            " story_id = EXCLUDED.story_id, external_id = EXCLUDED.external_id,"
            " title = EXCLUDED.title, target_files_json = EXCLUDED.target_files_json,"
            " gate_files_json = EXCLUDED.gate_files_json, gates_json = EXCLUDED.gates_json,"
            " derived_from_json = EXCLUDED.derived_from_json,"
            " story_points = EXCLUDED.story_points, position = EXCLUDED.position,"
            " state = EXCLUDED.state, attempt = EXCLUDED.attempt,"
            " max_retries = EXCLUDED.max_retries, branch = EXCLUDED.branch,"
            " labels_json = EXCLUDED.labels_json, blocked_reason = EXCLUDED.blocked_reason,"
            " github_issue_number = EXCLUDED.github_issue_number, updated_at = EXCLUDED.updated_at",
            (
                task.task_id,
                task.story_id,
                task.external_id,
                task.title,
                json.dumps(list(task.target_files)),
                json.dumps(list(task.gate_files)),
                task.gates_json,
                json.dumps(list(task.derived_from)),
                task.story_points,
                task.position,
                task.state.value,
                task.attempt,
                task.max_retries,
                task.branch,
                json.dumps(list(task.labels)),
                task.blocked_reason,
                task.github_issue_number,
                task.updated_at,
            ),
        )

    def _task_from(self, row: dict[str, Any]) -> Task:
        return Task(
            task_id=str(row["task_id"]),
            story_id=str(row["story_id"]),
            external_id=str(row["external_id"] or ""),
            title=str(row["title"]),
            target_files=_json_list(row["target_files_json"]),
            gate_files=_json_list(row["gate_files_json"]),
            gates_json=str(row["gates_json"]),
            derived_from=_json_list(row["derived_from_json"]),
            story_points=int(row["story_points"]),
            position=float(row["position"]),
            state=TaskState(str(row["state"])),
            attempt=int(row["attempt"]),
            max_retries=int(row["max_retries"]),
            branch=str(row["branch"] or ""),
            labels=_json_list(row["labels_json"]),
            blocked_reason=str(row["blocked_reason"] or ""),
            github_issue_number=_int_or_none(row["github_issue_number"]),
            updated_at=_parse_ts(row["updated_at"]),
        )

    def get_task(self, task_id: str) -> Task | None:
        row = self._conn.execute("SELECT * FROM tasks WHERE task_id = %s", (task_id,)).fetchone()
        return self._task_from(row) if row else None

    def list_tasks(self, *, states: Iterable[TaskState] | None = None) -> list[Task]:
        rows = self._conn.execute("SELECT * FROM tasks ORDER BY position, task_id").fetchall()
        tasks = [self._task_from(row) for row in rows]
        if states is None:
            return tasks
        wanted = {state.value for state in states}
        return [task for task in tasks if task.state.value in wanted]

    # -- claims ---------------------------------------------------------------
    def try_claim(self, task_id: str, assignment: Assignment) -> bool:
        cursor = self._conn.execute(
            "UPDATE tasks SET state = %s, updated_at = %s WHERE task_id = %s AND state = %s",
            (TaskState.CLAIMED.value, assignment.claimed_at, task_id, TaskState.READY.value),
        )
        if cursor.rowcount != 1:
            return False
        self.insert_assignment(assignment)
        return True

    def insert_assignment(self, assignment: Assignment) -> None:
        self._conn.execute(
            "INSERT INTO assignments (assignment_id, task_id, agent_id, role, claimed_at,"
            " lease_expires_at, heartbeat_at, released_at, outcome)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)"
            " ON CONFLICT (assignment_id) DO NOTHING",
            (
                assignment.assignment_id,
                assignment.task_id,
                assignment.agent_id,
                assignment.role,
                assignment.claimed_at,
                assignment.lease_expires_at,
                assignment.heartbeat_at,
                assignment.released_at,
                assignment.outcome,
            ),
        )

    def _assignment_from(self, row: dict[str, Any]) -> Assignment:
        return Assignment(
            assignment_id=str(row["assignment_id"]),
            task_id=str(row["task_id"]),
            agent_id=str(row["agent_id"]),
            role=str(row["role"]),
            claimed_at=_require_ts(row["claimed_at"]),
            lease_expires_at=_require_ts(row["lease_expires_at"]),
            heartbeat_at=_parse_ts(row["heartbeat_at"]),
            released_at=_parse_ts(row["released_at"]),
            outcome=str(row["outcome"] or ""),
        )

    def get_active_assignment(self, task_id: str) -> Assignment | None:
        row = self._conn.execute(
            "SELECT * FROM assignments WHERE task_id = %s AND released_at IS NULL"
            " ORDER BY claimed_at DESC LIMIT 1",
            (task_id,),
        ).fetchone()
        return self._assignment_from(row) if row else None

    def release_assignment(self, assignment_id: str, *, outcome: str, released_at: datetime) -> None:
        self._conn.execute(
            "UPDATE assignments SET released_at = %s, outcome = %s WHERE assignment_id = %s",
            (released_at, outcome, assignment_id),
        )

    def renew_lease(
        self, assignment_id: str, *, heartbeat_at: datetime, lease_expires_at: datetime
    ) -> None:
        self._conn.execute(
            "UPDATE assignments SET heartbeat_at = %s, lease_expires_at = %s"
            " WHERE assignment_id = %s AND released_at IS NULL",
            (heartbeat_at, lease_expires_at, assignment_id),
        )

    # -- runs ----------------------------------------------------------------
    def insert_run(self, run: Run) -> None:
        self._conn.execute(
            "INSERT INTO runs (run_id, task_id, assignment_id, attempt_no, mode, verdict,"
            " started_at, finished_at, duration_ms, junit_path, diagnosis_json, actor,"
            " session_id, host) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                run.run_id,
                run.task_id,
                run.assignment_id,
                run.attempt_no,
                run.mode,
                run.verdict,
                run.started_at,
                run.finished_at,
                run.duration_ms,
                run.junit_path,
                run.diagnosis_json,
                run.actor,
                run.session_id,
                run.host,
            ),
        )

    def list_runs(self, task_id: str) -> list[Run]:
        rows = self._conn.execute(
            "SELECT * FROM runs WHERE task_id = %s ORDER BY started_at", (task_id,)
        ).fetchall()
        return [
            Run(
                run_id=str(row["run_id"]),
                task_id=str(row["task_id"]),
                assignment_id=str(row["assignment_id"]),
                attempt_no=int(row["attempt_no"]),
                mode=str(row["mode"]),
                verdict=str(row["verdict"]),
                started_at=_require_ts(row["started_at"]),
                finished_at=_parse_ts(row["finished_at"]),
                duration_ms=_int_or_none(row["duration_ms"]),
                junit_path=str(row["junit_path"] or ""),
                diagnosis_json=str(row["diagnosis_json"] or ""),
                actor=str(row["actor"] or ""),
                session_id=str(row["session_id"] or ""),
                host=str(row["host"] or ""),
            )
            for row in rows
        ]

    # -- events --------------------------------------------------------------
    def insert_event(self, event: Event) -> None:
        self._conn.execute(
            "INSERT INTO events (event_id, entity, entity_id, type, payload_json, actor,"
            " session_id, host, at, from_state, to_state)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                event.event_id,
                event.entity,
                event.entity_id,
                event.type,
                event.payload_json,
                event.actor,
                event.session_id,
                event.host,
                event.at,
                event.from_state,
                event.to_state,
            ),
        )

    def list_events(
        self,
        *,
        entity: str = "",
        entity_id: str = "",
        since: datetime | None = None,
    ) -> list[Event]:
        clauses: list[str] = []
        params: list[object] = []
        if entity:
            clauses.append("entity = %s")
            params.append(entity)
        if entity_id:
            clauses.append("entity_id = %s")
            params.append(entity_id)
        if since is not None:
            clauses.append("at > %s")
            params.append(since)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._conn.execute(
            f"SELECT * FROM events{where} ORDER BY at", tuple(params)
        ).fetchall()
        return [
            Event(
                event_id=str(row["event_id"]),
                entity=str(row["entity"]),
                entity_id=str(row["entity_id"]),
                type=str(row["type"]),
                payload_json=str(row["payload_json"] or "{}"),
                actor=str(row["actor"] or ""),
                session_id=str(row["session_id"] or ""),
                host=str(row["host"] or ""),
                at=_require_ts(row["at"]),
                from_state=str(row["from_state"] or ""),
                to_state=str(row["to_state"] or ""),
            )
            for row in rows
        ]

    # -- constraints ---------------------------------------------------------
    def upsert_constraint(self, constraint: Constraint) -> None:
        self._conn.execute(
            "INSERT INTO constraints (constraint_id, scope, text, source, hindsight_id)"
            " VALUES (%s,%s,%s,%s,%s)"
            " ON CONFLICT (constraint_id) DO UPDATE SET scope = EXCLUDED.scope,"
            " text = EXCLUDED.text, source = EXCLUDED.source, hindsight_id = EXCLUDED.hindsight_id",
            (
                constraint.constraint_id,
                constraint.scope,
                constraint.text,
                constraint.source,
                constraint.hindsight_id,
            ),
        )

    def list_constraints(self, *, scope: str = "") -> list[Constraint]:
        if scope:
            rows = self._conn.execute(
                "SELECT * FROM constraints WHERE scope = %s ORDER BY constraint_id", (scope,)
            ).fetchall()
        else:
            rows = self._conn.execute("SELECT * FROM constraints ORDER BY constraint_id").fetchall()
        return [
            Constraint(
                constraint_id=str(row["constraint_id"]),
                scope=str(row["scope"]),
                text=str(row["text"]),
                source=str(row["source"]),
                hindsight_id=str(row["hindsight_id"] or ""),
            )
            for row in rows
        ]

    # -- github projection bookkeeping ---------------------------------------
    def get_sync(self, entity_type: str, entity_id: str) -> GithubSync | None:
        row = self._conn.execute(
            "SELECT * FROM github_sync WHERE entity_type = %s AND entity_id = %s",
            (entity_type, entity_id),
        ).fetchone()
        if not row:
            return None
        return GithubSync(
            entity_type=str(row["entity_type"]),
            entity_id=str(row["entity_id"]),
            gh_node_id=str(row["gh_node_id"] or ""),
            gh_number=_int_or_none(row["gh_number"]),
            field_hashes_json=str(row["field_hashes_json"] or "{}"),
            synced_at=_parse_ts(row["synced_at"]),
        )

    def upsert_sync(self, sync: GithubSync) -> None:
        self._conn.execute(
            "INSERT INTO github_sync (entity_type, entity_id, gh_node_id, gh_number,"
            " field_hashes_json, synced_at) VALUES (%s,%s,%s,%s,%s,%s)"
            " ON CONFLICT (entity_type, entity_id) DO UPDATE SET"
            " gh_node_id = EXCLUDED.gh_node_id, gh_number = EXCLUDED.gh_number,"
            " field_hashes_json = EXCLUDED.field_hashes_json, synced_at = EXCLUDED.synced_at",
            (
                sync.entity_type,
                sync.entity_id,
                sync.gh_node_id,
                sync.gh_number,
                sync.field_hashes_json,
                sync.synced_at,
            ),
        )

    # -- board ---------------------------------------------------------------
    def board_cards(self) -> list[BoardCard]:
        rows = self._conn.execute("SELECT * FROM v_board").fetchall()
        return [
            BoardCard(
                task_id=str(row["task_id"]),
                story_id=str(row["story_id"]),
                title=str(row["title"]),
                state=TaskState(str(row["state"])),
                position=float(row["position"]),
                assignee=str(row["assignee"] or ""),
                role=str(row["role"] or ""),
                attempt=int(row["attempt"]),
                max_retries=int(row["max_retries"]),
                blocked_reason=str(row["blocked_reason"] or ""),
                labels=_json_list(row["labels_json"] or "[]"),
                story_points=int(row["story_points"]),
                github_issue_number=_int_or_none(row["github_issue_number"]),
                updated_at=_parse_ts(row["updated_at"]),
                ac_markers=tuple(
                    marker
                    for marker in _json_list(row["derived_from_json"] or "[]")
                    if marker.startswith("ac:")
                ),
            )
            for row in rows
        ]


def _parse_ts(value: Any) -> datetime | None:
    """Read a timestamp back as aware UTC, regardless of the session timezone."""
    parsed: datetime | None
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = _dt(str(value))
        if parsed is None:
            return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _require_ts(value: Any) -> datetime:
    parsed = _parse_ts(value)
    if parsed is None:
        raise ValueError("expected a timestamp, got NULL")
    return parsed


def _int_or_none(value: Any) -> int | None:
    return None if value is None else int(value)


__all__ = ["SCHEMA_PATH", "PostgresRepository"]