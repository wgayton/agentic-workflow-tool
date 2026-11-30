# Task Specification: story-api-client: Base URL comes from an injected config, never hard-coded, and a missing base URL fails at startup with a clear message (`task-epic-kanban-ui-story-api-client`)

- **Epic:** epic-kanban-ui — Kanban UI for the dispatch plane (a projection client, not a new source of truth)
- **Target module (exclusive ownership):** `src/features/epic-kanban-ui-story-api-client.py`
- **Gate suite:** `tests/gates/test_task_epic_kanban_ui_story_api_client.py`
- **Provenance:** `epic:epic-kanban-ui`, `story:story-api-client`, `ac:1`, `ac:2`, `ac:3`, `ac:4`

## Non-goals (from the epic)
- no new backend, no schema changes, no second source of truth
- no authentication in the UI (the API is no-auth and loopback-only by design)
- no mobile-native app, no offline mode, no realtime websockets (poll GET /events?since=)
- no theming system, no i18n, no board editing (columns come from the task state machine)

## Objective
Story story-api-client (decomposition depth 1)
Trigger: when the UI starts
Action: it loads the API base URL from the environment and exposes typed client methods for GET /board, POST /tasks/{id}/transition and GET /events
Outcome: every UI action goes through one client with one error convention
Acceptance criterion AC-1: Base URL comes from an injected config, never hard-coded, and a missing base URL fails at startup with a clear message
Acceptance criterion AC-2: board() returns columns keyed by task state in the documented state-machine order, each holding cards sorted by position
Acceptance criterion AC-3: transition(taskId, to, reason) sends {to, reason} and surfaces a 409 as a typed conflict error carrying the server reason
Acceptance criterion AC-4: events(since) returns the event list and the latest event id, so a poller can resume

## Story
- **When** when the UI starts
- **Do** it loads the API base URL from the environment and exposes typed client methods for GET /board, POST /tasks/{id}/transition and GET /events
- **So that** every UI action goes through one client with one error convention

## Acceptance criteria
1. Base URL comes from an injected config, never hard-coded, and a missing base URL fails at startup with a clear message
2. board() returns columns keyed by task state in the documented state-machine order, each holding cards sorted by position
3. transition(taskId, to, reason) sends {to, reason} and surfaces a 409 as a typed conflict error carrying the server reason
4. events(since) returns the event list and the latest event id, so a poller can resume

## Gate language

This epic is a **TypeScript** front end: the deterministic gates for this task are
bun tests under `web/test/` (the pipeline's gate authoring targets Python modules, so
non-Python epics keep the plan/ownership/provenance discipline and author gates in the
target language). Each acceptance criterion above maps to at least one test.

## Phase isolation rules

- Do **not** modify `tests/gates/**` or `specs/**`.
- No dependency outside those declared in `package.json`.
