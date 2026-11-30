# Task Specification: story-app-shell: A single command builds a browser bundle from the TypeScript sources using the repo's existing tooling (`task-epic-kanban-ui-story-app-shell`)

- **Epic:** epic-kanban-ui — Kanban UI for the dispatch plane (a projection client, not a new source of truth)
- **Target module (exclusive ownership):** `src/features/epic-kanban-ui-story-app-shell.py`
- **Gate suite:** `tests/gates/test_task_epic_kanban_ui_story_app_shell.py`
- **Provenance:** `epic:epic-kanban-ui`, `story:story-app-shell`, `ac:1`, `ac:2`, `ac:3`, `ac:4`

## Non-goals (from the epic)
- no new backend, no schema changes, no second source of truth
- no authentication in the UI (the API is no-auth and loopback-only by design)
- no mobile-native app, no offline mode, no realtime websockets (poll GET /events?since=)
- no theming system, no i18n, no board editing (columns come from the task state machine)

## Objective
Story story-app-shell (decomposition depth 1)
Trigger: when the app is served
Action: the shell hosts the board, the feed and the client, and is buildable with the repo's existing tooling
Outcome: one bundle, one static host, no new build system
Acceptance criterion AC-1: A single command builds a browser bundle from the TypeScript sources using the repo's existing tooling
Acceptance criterion AC-2: The bundle is servable as static files and reads its API base URL from an injected config
Acceptance criterion AC-3: The shell reports API health and surfaces a clear message when the API is unreachable
Acceptance criterion AC-4: The app has no dependency outside those declared in package.json

## Story
- **When** when the app is served
- **Do** the shell hosts the board, the feed and the client, and is buildable with the repo's existing tooling
- **So that** one bundle, one static host, no new build system

## Acceptance criteria
1. A single command builds a browser bundle from the TypeScript sources using the repo's existing tooling
2. The bundle is servable as static files and reads its API base URL from an injected config
3. The shell reports API health and surfaces a clear message when the API is unreachable
4. The app has no dependency outside those declared in package.json

## Gate language

This epic is a **TypeScript** front end: the deterministic gates for this task are
bun tests under `web/test/` (the pipeline's gate authoring targets Python modules, so
non-Python epics keep the plan/ownership/provenance discipline and author gates in the
target language). Each acceptance criterion above maps to at least one test.

## Phase isolation rules

- Do **not** modify `tests/gates/**` or `specs/**`.
- No dependency outside those declared in `package.json`.
