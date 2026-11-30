# Task Specification: Integrate the epic-kanban-ui workflow (`task-epic-kanban-ui-integrate`)

- **Epic:** epic-kanban-ui — Kanban UI for the dispatch plane (a projection client, not a new source of truth)
- **Target module (exclusive ownership):** `src/features/epic-kanban-ui/integration.py`
- **Gate suite:** `tests/gates/test_task_epic_kanban_ui_integrate.py`
- **Provenance:** `epic:epic-kanban-ui`, `integration`

## Non-goals (from the epic)
- no new backend, no schema changes, no second source of truth
- no authentication in the UI (the API is no-auth and loopback-only by design)
- no mobile-native app, no offline mode, no realtime websockets (poll GET /events?since=)
- no theming system, no i18n, no board editing (columns come from the task state machine)

## Objective
Assemble the decomposed stories into a single runnable entry point over the upstream feature modules.

Upstream modules:
- task-epic-kanban-ui-story-api-client (src/features/epic-kanban-ui-story-api-client.py)
- task-epic-kanban-ui-story-board-render (src/features/epic-kanban-ui-story-board-render.py)
- task-epic-kanban-ui-story-drag-transition (src/features/epic-kanban-ui-story-drag-transition.py)
- task-epic-kanban-ui-story-card-detail (src/features/epic-kanban-ui-story-card-detail.py)
- task-epic-kanban-ui-story-live-feed (src/features/epic-kanban-ui-story-live-feed.py)
- task-epic-kanban-ui-story-app-shell (src/features/epic-kanban-ui-story-app-shell.py)

## Gate language

This epic is a **TypeScript** front end: the deterministic gates for this task are
bun tests under `web/test/` (the pipeline's gate authoring targets Python modules, so
non-Python epics keep the plan/ownership/provenance discipline and author gates in the
target language). Each acceptance criterion above maps to at least one test.

## Phase isolation rules

- Do **not** modify `tests/gates/**` or `specs/**`.
- No dependency outside those declared in `package.json`.
