-- Dispatch plane schema (PostgreSQL).
--
-- Single source of truth for intent/plan/state. GitHub Projects v2, the working-tree artifacts
-- (workflow.yaml, specs/, gate proposals) and any future kanban UI are *projections* of these
-- tables, never independent stores.
--
-- Two properties are load-bearing:
--   1. one active assignment per task  -- enforced by ux_assignments_active, so double-claiming
--      is impossible even if a race beats the application-level guard;
--   2. an append-only events table     -- the board and the GitHub projection are derived from it.
--
-- The same schema is created by scripts/dispatch/migrate.py; psycopg ($1) placeholders are used
-- because psycopg does not accept '?' parameters.

CREATE TABLE IF NOT EXISTS agents (
    agent_id          TEXT PRIMARY KEY,
    display_name      TEXT NOT NULL,
    role              TEXT NOT NULL,
    session_id        TEXT NOT NULL DEFAULT '',
    host              TEXT NOT NULL DEFAULT '',
    capabilities_json TEXT NOT NULL DEFAULT '[]',
    status            TEXT NOT NULL DEFAULT 'online',
    last_seen_at      TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS tasks (
    task_id              TEXT PRIMARY KEY,
    story_id             TEXT NOT NULL,
    external_id          TEXT NOT NULL DEFAULT '',
    title                TEXT NOT NULL,
    target_files_json    TEXT NOT NULL DEFAULT '[]',
    gate_files_json       TEXT NOT NULL DEFAULT '[]',
    gates_json           TEXT NOT NULL DEFAULT '[]',
    derived_from_json     TEXT NOT NULL DEFAULT '[]',
    story_points         INTEGER NOT NULL DEFAULT 0,
    position            DOUBLE PRECISION NOT NULL DEFAULT 0,
    state                TEXT NOT NULL DEFAULT 'backlog',
    attempt              INTEGER NOT NULL DEFAULT 0,
    max_retries          INTEGER NOT NULL DEFAULT 3,
    branch               TEXT NOT NULL DEFAULT '',
    labels_json          TEXT NOT NULL DEFAULT '[]',
    blocked_reason       TEXT NOT NULL DEFAULT '',
    github_issue_number  INTEGER,
    updated_at           TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS ix_tasks_state ON tasks(state, position);

CREATE TABLE IF NOT EXISTS assignments (
    assignment_id    TEXT PRIMARY KEY,
    task_id          TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    agent_id         TEXT NOT NULL REFERENCES agents(agent_id) ON DELETE CASCADE,
    role             TEXT NOT NULL,
    claimed_at       TIMESTAMPTZ NOT NULL,
    lease_expires_at  TIMESTAMPTZ NOT NULL,
    heartbeat_at     TIMESTAMPTZ,
    released_at      TIMESTAMPTZ,
    outcome          TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_assignments_active
    ON assignments(task_id) WHERE released_at IS NULL;
CREATE INDEX IF NOT EXISTS ix_assignments_agent
    ON assignments(agent_id) WHERE released_at IS NULL;

CREATE TABLE IF NOT EXISTS runs (
    run_id         TEXT PRIMARY KEY,
    task_id        TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    assignment_id  TEXT NOT NULL REFERENCES assignments(assignment_id) ON DELETE CASCADE,
    attempt_no     INTEGER NOT NULL,
    mode           TEXT NOT NULL,
    verdict        TEXT NOT NULL,
    started_at     TIMESTAMPTZ NOT NULL,
    finished_at    TIMESTAMPTZ,
    duration_ms    INTEGER,
    junit_path     TEXT NOT NULL DEFAULT '',
    diagnosis_json TEXT NOT NULL DEFAULT '',
    actor          TEXT NOT NULL DEFAULT '',
    session_id     TEXT NOT NULL DEFAULT '',
    host           TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_runs_task ON runs(task_id, started_at);

CREATE TABLE IF NOT EXISTS events (
    event_id    TEXT PRIMARY KEY,
    entity      TEXT NOT NULL,
    entity_id   TEXT NOT NULL,
    type        TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    actor       TEXT NOT NULL DEFAULT '',
    session_id  TEXT NOT NULL DEFAULT '',
    host        TEXT NOT NULL DEFAULT '',
    at          TIMESTAMPTZ NOT NULL,
    from_state  TEXT NOT NULL DEFAULT '',
    to_state    TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_events_entity ON events(entity, entity_id, at);
CREATE INDEX IF NOT EXISTS ix_events_stream ON events(at);

CREATE TABLE IF NOT EXISTS constraints (
    constraint_id TEXT PRIMARY KEY,
    scope         TEXT NOT NULL,
    text          TEXT NOT NULL,
    source        TEXT NOT NULL,
    hindsight_id  TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_constraints_scope ON constraints(scope);

CREATE TABLE IF NOT EXISTS github_sync (
    entity_type       TEXT NOT NULL,
    entity_id         TEXT NOT NULL,
    gh_node_id        TEXT NOT NULL DEFAULT '',
    gh_number         INTEGER,
    field_hashes_json TEXT NOT NULL DEFAULT '{}',
    synced_at         TIMESTAMPTZ,
    PRIMARY KEY (entity_type, entity_id)
);

-- Projection the future kanban client reads. Not a source of truth: drop it and rebuild it from
-- tasks + assignments at any time.
CREATE OR REPLACE VIEW v_board AS
SELECT t.task_id,
       t.story_id,
       t.title,
       t.state,
       t.position,
       COALESCE(a.agent_id, '')  AS assignee,
       COALESCE(a.role, '')     AS role,
       t.attempt,
       t.max_retries,
       t.blocked_reason,
       t.labels_json,
       t.story_points,
       t.github_issue_number,
       t.updated_at,
       t.derived_from_json
FROM tasks t
LEFT JOIN assignments a
       ON a.task_id = t.task_id AND a.released_at IS NULL
ORDER BY t.position, t.task_id;