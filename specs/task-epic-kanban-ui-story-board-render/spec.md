# Task Specification: story-board-render: Every state in the state machine gets a column, in order, even when it is empty (`task-epic-kanban-ui-story-board-render`)

- **Epic:** epic-kanban-ui — Kanban UI for the dispatch plane (a projection client, not a new source of truth)
- **Target module (exclusive ownership):** `src/features/epic-kanban-ui-story-board-render.py`
- **Gate suite:** `tests/gates/test_task_epic_kanban_ui_story_board_render.py`
- **Provenance:** `epic:epic-kanban-ui`, `story:story-board-render`, `ac:1`, `ac:2`, `ac:3`, `ac:4`

## Non-goals (from the epic)
- no new backend, no schema changes, no second source of truth
- no authentication in the UI (the API is no-auth and loopback-only by design)
- no mobile-native app, no offline mode, no realtime websockets (poll GET /events?since=)
- no theming system, no i18n, no board editing (columns come from the task state machine)

## Objective
Story story-board-render (decomposition depth 1)
Trigger: when the board loads
Action: the UI renders one column per task state with a card per task
Outcome: the board is readable at a glance and honest about failures
Acceptance criterion AC-1: Every state in the state machine gets a column, in order, even when it is empty
Acceptance criterion AC-2: Each card shows task id, title, story points, labels and the current assignee
Acceptance criterion AC-3: An unreachable API renders an explicit error state with the failure reason, never a blank board
Acceptance criterion AC-4: A board with no tasks renders an explicit empty state per column

## Story
- **When** when the board loads
- **Do** the UI renders one column per task state with a card per task
- **So that** the board is readable at a glance and honest about failures

## Acceptance criteria
1. Every state in the state machine gets a column, in order, even when it is empty
2. Each card shows task id, title, story points, labels and the current assignee
3. An unreachable API renders an explicit error state with the failure reason, never a blank board
4. A board with no tasks renders an explicit empty state per column

## Gate language

This epic is a **TypeScript** front end: the deterministic gates for this task are
bun tests under `web/test/` (the pipeline's gate authoring targets Python modules, so
non-Python epics keep the plan/ownership/provenance discipline and author gates in the
target language). Each acceptance criterion above maps to at least one test.

## Phase isolation rules

- Do **not** modify `tests/gates/**` or `specs/**`.
- No dependency outside those declared in `package.json`.
