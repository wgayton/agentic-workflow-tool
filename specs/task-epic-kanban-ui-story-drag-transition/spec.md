# Task Specification: story-drag-transition: A legal move updates the card's column immediately and is confirmed by the server response (`task-epic-kanban-ui-story-drag-transition`)

- **Epic:** epic-kanban-ui — Kanban UI for the dispatch plane (a projection client, not a new source of truth)
- **Target module (exclusive ownership):** `src/features/epic-kanban-ui-story-drag-transition.py`
- **Gate suite:** `tests/gates/test_task_epic_kanban_ui_story_drag_transition.py`
- **Provenance:** `epic:epic-kanban-ui`, `story:story-drag-transition`, `ac:1`, `ac:2`, `ac:3`, `ac:4`

## Non-goals (from the epic)
- no new backend, no schema changes, no second source of truth
- no authentication in the UI (the API is no-auth and loopback-only by design)
- no mobile-native app, no offline mode, no realtime websockets (poll GET /events?since=)
- no theming system, no i18n, no board editing (columns come from the task state machine)

## Objective
Story story-drag-transition (decomposition depth 1)
Trigger: when a user drags a card onto another column
Action: the UI applies the transition optimistically and reconciles with the server response
Outcome: legal moves settle and illegal moves explain themselves
Acceptance criterion AC-1: A legal move updates the card's column immediately and is confirmed by the server response
Acceptance criterion AC-2: A rejected move (409) restores the card to its original column and shows the server's reason
Acceptance criterion AC-3: A network failure restores the card and shows the failure reason
Acceptance criterion AC-4: Dragging within the same column is a no-op that makes no request

## Story
- **When** when a user drags a card onto another column
- **Do** the UI applies the transition optimistically and reconciles with the server response
- **So that** legal moves settle and illegal moves explain themselves

## Acceptance criteria
1. A legal move updates the card's column immediately and is confirmed by the server response
2. A rejected move (409) restores the card to its original column and shows the server's reason
3. A network failure restores the card and shows the failure reason
4. Dragging within the same column is a no-op that makes no request

## Gate language

This epic is a **TypeScript** front end: the deterministic gates for this task are
bun tests under `web/test/` (the pipeline's gate authoring targets Python modules, so
non-Python epics keep the plan/ownership/provenance discipline and author gates in the
target language). Each acceptance criterion above maps to at least one test.

## Phase isolation rules

- Do **not** modify `tests/gates/**` or `specs/**`.
- No dependency outside those declared in `package.json`.
