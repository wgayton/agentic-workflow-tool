"""The storage protocol, plus a SQLite implementation used for development, tests and CI.

Why two backends exist: the service logic must be testable **offline and without Postgres**
(house rule: deterministic, no network, no wall-clock flakiness), while production stores the
same rows in Postgres. Both implementations expose the identical protocol below and share one
constraint: SQL is kept dialect-neutral -- claims are atomic conditional ``UPDATE``s guarded by a
row-count check rather than ``SELECT ... FOR UPDATE SKIP LOCKED``, so behaviour is identical on
either engine. The partial unique index ("one active assignment per task") is the only
Postgres-specific construct and lives in the migration script, never in shared code.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol, runtime_checkable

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
from src.dispatch.state import TaskState

SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
    agent_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    role TEXT NOT NULL,
    session_id TEXT NOT NULL DEFAULT '',
    host TEXT NOT NULL DEFAULT '',
    capabilities_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'online',
    last_seen_at TEXT
);
CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY,
    story_id TEXT NOT NULL,
    external_id TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    target_files_json TEXT NOT NULL DEFAULT '[]',
    gate_files_json TEXT NOT NULL DEFAULT '[]',
    gates_json TEXT NOT NULL DEFAULT '[]',
    derived_from_json TEXT NOT NULL DEFAULT '[]',
    story_points INTEGER NOT NULL DEFAULT 0,
    position REAL NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'backlog',
    attempt INTEGER NOT NULL DEFAULT 0,
    max_retries INTEGER NOT NULL DEFAULT 3,
    branch TEXT NOT NULL DEFAULT '',
    labels_json TEXT NOT NULL DEFAULT '[]',
    blocked_reason TEXT NOT NULL DEFAULT '',
    github_issue_number INTEGER,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS assignments (
    assignment_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    role TEXT NOT NULL,
    claimed_at TEXT NOT NULL,
    lease_expires_at TEXT NOT NULL,
    heartbeat_at TEXT,
    released_at TEXT,
    outcome TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_assignments_active
    ON assignments(task_id) WHERE released_at IS NULL;
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    assignment_id TEXT NOT NULL,
    attempt_no INTEGER NOT NULL,
    mode TEXT NOT NULL,
    verdict TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    duration_ms INTEGER,
    junit_path TEXT NOT NULL DEFAULT '',
    diagnosis_json TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    host TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY,
    entity TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    type TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    actor TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    host TEXT NOT NULL DEFAULT '',
    at TEXT NOT NULL,
    from_state TEXT NOT NULL DEFAULT '',
    to_state TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_events_entity ON events(entity, entity_id, at);
CREATE TABLE IF NOT EXISTS constraints (
    constraint_id TEXT PRIMARY KEY,
    scope TEXT NOT NULL,
    text TEXT NOT NULL,
    source TEXT NOT NULL,
    hindsight_id TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS github_sync (
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    gh_node_id TEXT NOT NULL DEFAULT '',
    gh_number INTEGER,
    field_hashes_json TEXT NOT NULL DEFAULT '{}',
    synced_at TEXT,
    PRIMARY KEY (entity_type, entity_id)
);
"""


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _iso(value: datetime | None) -> str | None:
    """Normalise a timestamp to UTC before storing.

    The events stream is ordered by this string, and ISO-8601 offsets ("+00:00" vs "-06:00")
    do not sort chronologically as text. Naive values are documented as UTC already; aware
    values are converted. This is the storage boundary, so both backends agree.
    """
    if value is None:
        return None
    if value.tzinfo is None:
        return value.isoformat()
    return value.astimezone(UTC).isoformat()


def _json_list(value: str) -> tuple[str, ...]:
    return tuple(json.loads(value))


@runtime_checkable
class Repository(Protocol):
    """Everything the dispatch service needs from storage."""

    def close(self) -> None: ...

    def upsert_agent(self, agent: Agent) -> None: ...

    def get_agent(self, agent_id: str) -> Agent | None: ...

    def list_agents(self) -> list[Agent]: ...

    def upsert_task(self, task: Task) -> None: ...

    def get_task(self, task_id: str) -> Task | None: ...

    def list_tasks(self, *, states: Iterable[TaskState] | None = None) -> list[Task]: ...

    def try_claim(self, task_id: str, assignment: Assignment) -> bool:
        """Atomically move ``ready -> claimed`` and insert the assignment.

        Returns ``False`` when another agent holds the task or it is not claimable. The
        row-count guard is what makes double-claiming impossible without DB-specific locking.
        """

    def insert_assignment(self, assignment: Assignment) -> None: ...

    def get_active_assignment(self, task_id: str) -> Assignment | None: ...

    def release_assignment(self, assignment_id: str, *, outcome: str, released_at: datetime) -> None: ...

    def renew_lease(self, assignment_id: str, *, heartbeat_at: datetime, lease_expires_at: datetime) -> None: ...

    def insert_run(self, run: Run) -> None: ...

    def list_runs(self, task_id: str) -> list[Run]: ...

    def insert_event(self, event: Event) -> None: ...

    def list_events(self, *, entity: str = "", entity_id: str = "", since: datetime | None = None) -> list[Event]: ...

    def upsert_constraint(self, constraint: Constraint) -> None: ...

    def list_constraints(self, *, scope: str = "") -> list[Constraint]: ...

    def get_sync(self, entity_type: str, entity_id: str) -> GithubSync | None: ...

    def upsert_sync(self, sync: GithubSync) -> None: ...

    def board_cards(self) -> list[BoardCard]: ...


class SqliteRepository(Repository):
    """SQLite-backed repository: the default for development, tests and CI."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        self._path = str(path)
        if self._path != ":memory:":
            parent = Path(self._path).parent
            if str(parent) not in ("", "."):
                parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    # -- agents ---------------------------------------------------------------
    def upsert_agent(self, agent: Agent) -> None:
        self._conn.execute(
            "INSERT INTO agents (agent_id, display_name, role, session_id, host,"
            " capabilities_json, status, last_seen_at) VALUES (?,?,?,?,?,?,?,?)"
            " ON CONFLICT(agent_id) DO UPDATE SET display_name=excluded.display_name,"
            " role=excluded.role, session_id=excluded.session_id, host=excluded.host,"
            " capabilities_json=excluded.capabilities_json, status=excluded.status,"
            " last_seen_at=excluded.last_seen_at",
            (
                agent.agent_id,
                agent.display_name,
                agent.role,
                agent.session_id,
                agent.host,
                json.dumps(list(agent.capabilities)),
                agent.status,
                _iso(agent.last_seen_at),
            ),
        )
        self._conn.commit()

    def _agent_from(self, row: sqlite3.Row) -> Agent:
        return Agent(
            agent_id=row["agent_id"],
            display_name=row["display_name"],
            role=row["role"],
            session_id=row["session_id"],
            host=row["host"],
            capabilities=_json_list(row["capabilities_json"]),
            status=row["status"],
            last_seen_at=_dt(row["last_seen_at"]),
        )

    def get_agent(self, agent_id: str) -> Agent | None:
        row = self._conn.execute("SELECT * FROM agents WHERE agent_id = ?", (agent_id,)).fetchone()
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
            " updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(task_id) DO UPDATE SET story_id=excluded.story_id,"
            " external_id=excluded.external_id, title=excluded.title,"
            " target_files_json=excluded.target_files_json,"
            " gate_files_json=excluded.gate_files_json, gates_json=excluded.gates_json,"
            " derived_from_json=excluded.derived_from_json,"
            " story_points=excluded.story_points, position=excluded.position,"
            " state=excluded.state, attempt=excluded.attempt,"
            " max_retries=excluded.max_retries, branch=excluded.branch,"
            " labels_json=excluded.labels_json, blocked_reason=excluded.blocked_reason,"
            " github_issue_number=excluded.github_issue_number, updated_at=excluded.updated_at",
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
                _iso(task.updated_at),
            ),
        )
        self._conn.commit()

    def _task_from(self, row: sqlite3.Row) -> Task:
        return Task(
            task_id=row["task_id"],
            story_id=row["story_id"],
            external_id=row["external_id"],
            title=row["title"],
            target_files=_json_list(row["target_files_json"]),
            gate_files=_json_list(row["gate_files_json"]),
            gates_json=row["gates_json"],
            derived_from=_json_list(row["derived_from_json"]),
            story_points=row["story_points"],
            position=row["position"],
            state=TaskState(row["state"]),
            attempt=row["attempt"],
            max_retries=row["max_retries"],
            branch=row["branch"],
            labels=_json_list(row["labels_json"]),
            blocked_reason=row["blocked_reason"],
            github_issue_number=row["github_issue_number"],
            updated_at=_dt(row["updated_at"]),
        )

    def get_task(self, task_id: str) -> Task | None:
        row = self._conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        return self._task_from(row) if row else None

    def list_tasks(self, *, states: Iterable[TaskState] | None = None) -> list[Task]:
        rows = self._conn.execute("SELECT * FROM tasks ORDER BY position, task_id").fetchall()
        tasks = [self._task_from(row) for row in rows]
        if states is None:
            return tasks
        wanted = set(states)
        return [task for task in tasks if task.state in wanted]

    # -- claims ---------------------------------------------------------------
    def try_claim(self, task_id: str, assignment: Assignment) -> bool:
        cursor = self._conn.execute(
            "UPDATE tasks SET state = ?, updated_at = ? WHERE task_id = ? AND state = ?",
            (TaskState.CLAIMED.value, _iso(assignment.claimed_at), task_id, TaskState.READY.value),
        )
        if cursor.rowcount != 1:
            self._conn.rollback()
            return False
        self.insert_assignment(assignment)
        return True

    def insert_assignment(self, assignment: Assignment) -> None:
        self._conn.execute(
            "INSERT INTO assignments (assignment_id, task_id, agent_id, role, claimed_at,"
            " lease_expires_at, heartbeat_at, released_at, outcome)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (
                assignment.assignment_id,
                assignment.task_id,
                assignment.agent_id,
                assignment.role,
                _iso(assignment.claimed_at),
                _iso(assignment.lease_expires_at),
                _iso(assignment.heartbeat_at),
                _iso(assignment.released_at),
                assignment.outcome,
            ),
        )
        self._conn.commit()

    def _assignment_from(self, row: sqlite3.Row) -> Assignment:
        return Assignment(
            assignment_id=row["assignment_id"],
            task_id=row["task_id"],
            agent_id=row["agent_id"],
            role=row["role"],
            claimed_at=datetime.fromisoformat(row["claimed_at"]),
            lease_expires_at=datetime.fromisoformat(row["lease_expires_at"]),
            heartbeat_at=_dt(row["heartbeat_at"]),
            released_at=_dt(row["released_at"]),
            outcome=row["outcome"],
        )

    def get_active_assignment(self, task_id: str) -> Assignment | None:
        row = self._conn.execute(
            "SELECT * FROM assignments WHERE task_id = ? AND released_at IS NULL"
            " ORDER BY claimed_at DESC LIMIT 1",
            (task_id,),
        ).fetchone()
        return self._assignment_from(row) if row else None

    def release_assignment(self, assignment_id: str, *, outcome: str, released_at: datetime) -> None:
        self._conn.execute(
            "UPDATE assignments SET released_at = ?, outcome = ? WHERE assignment_id = ?",
            (_iso(released_at), outcome, assignment_id),
        )
        self._conn.commit()

    def renew_lease(
        self, assignment_id: str, *, heartbeat_at: datetime, lease_expires_at: datetime
    ) -> None:
        self._conn.execute(
            "UPDATE assignments SET heartbeat_at = ?, lease_expires_at = ?"
            " WHERE assignment_id = ? AND released_at IS NULL",
            (_iso(heartbeat_at), _iso(lease_expires_at), assignment_id),
        )
        self._conn.commit()

    # -- runs ----------------------------------------------------------------
    def insert_run(self, run: Run) -> None:
        self._conn.execute(
            "INSERT INTO runs (run_id, task_id, assignment_id, attempt_no, mode, verdict,"
            " started_at, finished_at, duration_ms, junit_path, diagnosis_json, actor,"
            " session_id, host) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                run.run_id,
                run.task_id,
                run.assignment_id,
                run.attempt_no,
                run.mode,
                run.verdict,
                _iso(run.started_at),
                _iso(run.finished_at),
                run.duration_ms,
                run.junit_path,
                run.diagnosis_json,
                run.actor,
                run.session_id,
                run.host,
            ),
        )
        self._conn.commit()

    def list_runs(self, task_id: str) -> list[Run]:
        rows = self._conn.execute(
            "SELECT * FROM runs WHERE task_id = ? ORDER BY started_at", (task_id,)
        ).fetchall()
        return [
            Run(
                run_id=row["run_id"],
                task_id=row["task_id"],
                assignment_id=row["assignment_id"],
                attempt_no=row["attempt_no"],
                mode=row["mode"],
                verdict=row["verdict"],
                started_at=datetime.fromisoformat(row["started_at"]),
                finished_at=_dt(row["finished_at"]),
                duration_ms=row["duration_ms"],
                junit_path=row["junit_path"],
                diagnosis_json=row["diagnosis_json"],
                actor=row["actor"],
                session_id=row["session_id"],
                host=row["host"],
            )
            for row in rows
        ]

    # -- events --------------------------------------------------------------
    def insert_event(self, event: Event) -> None:
        self._conn.execute(
            "INSERT INTO events (event_id, entity, entity_id, type, payload_json, actor,"
            " session_id, host, at, from_state, to_state) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                event.event_id,
                event.entity,
                event.entity_id,
                event.type,
                event.payload_json,
                event.actor,
                event.session_id,
                event.host,
                _iso(event.at),
                event.from_state,
                event.to_state,
            ),
        )
        self._conn.commit()

    def list_events(
        self,
        *,
        entity: str = "",
        entity_id: str = "",
        since: datetime | None = None,
    ) -> list[Event]:
        clauses: list[str] = []
        params: list[str] = []
        if entity:
            clauses.append("entity = ?")
            params.append(entity)
        if entity_id:
            clauses.append("entity_id = ?")
            params.append(entity_id)
        if since is not None:
            clauses.append("at > ?")
            params.append(since.isoformat())
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._conn.execute(f"SELECT * FROM events{where} ORDER BY at", params).fetchall()
        return [
            Event(
                event_id=row["event_id"],
                entity=row["entity"],
                entity_id=row["entity_id"],
                type=row["type"],
                payload_json=row["payload_json"],
                actor=row["actor"],
                session_id=row["session_id"],
                host=row["host"],
                at=datetime.fromisoformat(row["at"]),
                from_state=row["from_state"],
                to_state=row["to_state"],
            )
            for row in rows
        ]

    # -- constraints ---------------------------------------------------------
    def upsert_constraint(self, constraint: Constraint) -> None:
        self._conn.execute(
            "INSERT INTO constraints (constraint_id, scope, text, source, hindsight_id)"
            " VALUES (?,?,?,?,?) ON CONFLICT(constraint_id) DO UPDATE SET scope=excluded.scope,"
            " text=excluded.text, source=excluded.source, hindsight_id=excluded.hindsight_id",
            (
                constraint.constraint_id,
                constraint.scope,
                constraint.text,
                constraint.source,
                constraint.hindsight_id,
            ),
        )
        self._conn.commit()

    def list_constraints(self, *, scope: str = "") -> list[Constraint]:
        if scope:
            rows = self._conn.execute(
                "SELECT * FROM constraints WHERE scope = ? ORDER BY constraint_id", (scope,)
            ).fetchall()
        else:
            rows = self._conn.execute("SELECT * FROM constraints ORDER BY constraint_id").fetchall()
        return [
            Constraint(
                constraint_id=row["constraint_id"],
                scope=row["scope"],
                text=row["text"],
                source=row["source"],
                hindsight_id=row["hindsight_id"],
            )
            for row in rows
        ]

    # -- github projection bookkeeping ---------------------------------------
    def get_sync(self, entity_type: str, entity_id: str) -> GithubSync | None:
        row = self._conn.execute(
            "SELECT * FROM github_sync WHERE entity_type = ? AND entity_id = ?",
            (entity_type, entity_id),
        ).fetchone()
        if not row:
            return None
        return GithubSync(
            entity_type=row["entity_type"],
            entity_id=row["entity_id"],
            gh_node_id=row["gh_node_id"],
            gh_number=row["gh_number"],
            field_hashes_json=row["field_hashes_json"],
            synced_at=_dt(row["synced_at"]),
        )

    def upsert_sync(self, sync: GithubSync) -> None:
        self._conn.execute(
            "INSERT INTO github_sync (entity_type, entity_id, gh_node_id, gh_number,"
            " field_hashes_json, synced_at) VALUES (?,?,?,?,?,?)"
            " ON CONFLICT(entity_type, entity_id) DO UPDATE SET gh_node_id=excluded.gh_node_id,"
            " gh_number=excluded.gh_number, field_hashes_json=excluded.field_hashes_json,"
            " synced_at=excluded.synced_at",
            (
                sync.entity_type,
                sync.entity_id,
                sync.gh_node_id,
                sync.gh_number,
                sync.field_hashes_json,
                _iso(sync.synced_at),
            ),
        )
        self._conn.commit()

    # -- board ---------------------------------------------------------------
    def board_cards(self) -> list[BoardCard]:
        rows = self._conn.execute(
            "SELECT t.*, (SELECT a.agent_id FROM assignments a"
            "   WHERE a.task_id = t.task_id AND a.released_at IS NULL) AS assignee,"
            " (SELECT a.role FROM assignments a"
            "   WHERE a.task_id = t.task_id AND a.released_at IS NULL) AS role"
            " FROM tasks t ORDER BY t.position, t.task_id"
        ).fetchall()
        return [
            BoardCard(
                task_id=row["task_id"],
                story_id=row["story_id"],
                title=row["title"],
                state=TaskState(row["state"]),
                position=row["position"],
                assignee=row["assignee"] or "",
                role=row["role"] or "",
                attempt=row["attempt"],
                max_retries=row["max_retries"],
                blocked_reason=row["blocked_reason"],
                labels=_json_list(row["labels_json"]),
                story_points=row["story_points"],
                github_issue_number=row["github_issue_number"],
                updated_at=_dt(row["updated_at"]),
                ac_markers=tuple(m for m in _json_list(row["derived_from_json"]) if m.startswith("ac:")),
            )
            for row in rows
        ]


def lease_until(now: datetime, lease_ms: int) -> datetime:
    """Shared lease arithmetic so service and tests agree on time."""
    return now + timedelta(milliseconds=lease_ms)