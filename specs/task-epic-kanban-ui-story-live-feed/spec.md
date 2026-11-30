# Task Specification: story-live-feed: The poller resumes from the last seen event id and never re-processes an event (`task-epic-kanban-ui-story-live-feed`)

- **Epic:** epic-kanban-ui — Kanban UI for the dispatch plane (a projection client, not a new source of truth)
- **Target module (exclusive ownership):** `src/features/epic-kanban-ui-story-live-feed.py`
- **Gate suite:** `tests/gates/test_task_epic_kanban_ui_story_live_feed.py`
- **Provenance:** `epic:epic-kanban-ui`, `story:story-live-feed`, `ac:1`, `ac:2`, `ac:3`, `ac:4`

## Non-goals (from the epic)
- no new backend, no schema changes, no second source of truth
- no authentication in the UI (the API is no-auth and loopback-only by design)
- no mobile-native app, no offline mode, no realtime websockets (poll GET /events?since=)
- no theming system, no i18n, no board editing (columns come from the task state machine)

## Objective
Story story-live-feed (decomposition depth 1)
Trigger: when the board is open
Action: the UI polls GET /events?since=<last seen> on an interval and refreshes the board
Outcome: the board tracks other agents' progress without a websocket
Acceptance criterion AC-1: The poller resumes from the last seen event id and never re-processes an event
Acceptance criterion AC-2: A poll that returns new events refreshes the board exactly once
Acceptance criterion AC-3: A failing poll does not break the board and is reported in the feed
Acceptance criterion AC-4: Polling stops when the board is closed

## Story
- **When** when the board is open
- **Do** the UI polls GET /events?since=<last seen> on an interval and refreshes the board
- **So that** the board tracks other agents' progress without a websocket

## Acceptance criteria
1. The poller resumes from the last seen event id and never re-processes an event
2. A poll that returns new events refreshes the board exactly once
3. A failing poll does not break the board and is reported in the feed
4. Polling stops when the board is closed

## Gate language

This epic is a **TypeScript** front end: the deterministic gates for this task are
bun tests under `web/test/` (the pipeline's gate authoring targets Python modules, so
non-Python epics keep the plan/ownership/provenance discipline and author gates in the
target language). Each acceptance criterion above maps to at least one test.

## Phase isolation rules

- Do **not** modify `tests/gates/**` or `specs/**`.
- No dependency outside those declared in `package.json`.
