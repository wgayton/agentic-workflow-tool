# Task Specification: story-card-detail: The detail view shows the task description, its gate files and its derived_from provenance (`task-epic-kanban-ui-story-card-detail`)

- **Epic:** epic-kanban-ui — Kanban UI for the dispatch plane (a projection client, not a new source of truth)
- **Target module (exclusive ownership):** `src/features/epic-kanban-ui-story-card-detail.py`
- **Gate suite:** `tests/gates/test_task_epic_kanban_ui_story_card_detail.py`
- **Provenance:** `epic:epic-kanban-ui`, `story:story-card-detail`, `ac:1`, `ac:2`, `ac:3`, `ac:4`

## Non-goals (from the epic)
- no new backend, no schema changes, no second source of truth
- no authentication in the UI (the API is no-auth and loopback-only by design)
- no mobile-native app, no offline mode, no realtime websockets (poll GET /events?since=)
- no theming system, no i18n, no board editing (columns come from the task state machine)

## Objective
Story story-card-detail (decomposition depth 1)
Trigger: when a user opens a card
Action: the UI shows the task's detail: description, gates, provenance, labels and attempt history
Outcome: the card explains what the work is without leaving the board
Acceptance criterion AC-1: The detail view shows the task description, its gate files and its derived_from provenance
Acceptance criterion AC-2: The detail view shows attempt count and max retries, and marks a task that needs a human
Acceptance criterion AC-3: The detail view can be closed without changing the task's state
Acceptance criterion AC-4: The detail view is reachable by keyboard, not only by mouse click

## Story
- **When** when a user opens a card
- **Do** the UI shows the task's detail: description, gates, provenance, labels and attempt history
- **So that** the card explains what the work is without leaving the board

## Acceptance criteria
1. The detail view shows the task description, its gate files and its derived_from provenance
2. The detail view shows attempt count and max retries, and marks a task that needs a human
3. The detail view can be closed without changing the task's state
4. The detail view is reachable by keyboard, not only by mouse click

## Gate language

This epic is a **TypeScript** front end: the deterministic gates for this task are
bun tests under `web/test/` (the pipeline's gate authoring targets Python modules, so
non-Python epics keep the plan/ownership/provenance discipline and author gates in the
target language). Each acceptance criterion above maps to at least one test.

## Phase isolation rules

- Do **not** modify `tests/gates/**` or `specs/**`.
- No dependency outside those declared in `package.json`.
