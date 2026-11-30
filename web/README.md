# Kanban UI

A board projection over the dispatch plane. **Postgres stays authoritative; this is a
client** (`docs/08` §2). It reads `GET /board`, writes through the guarded
`POST /tasks/{id}/transition`, and tracks other agents with `GET /events?since=`.

## UI model

Conventions are modelled on **MIT-licensed** kanban boards — Wekan/Trello: one column
per state, a card per task, cards dragged between columns. Planka has the nicest modern
React presentation but is AGPL-3.0, so its *code* is not copied; only the
interaction conventions are shared. Everything here is written for this repo.

## Run it

```bash
# the API it projects (loopback by design -- docs/08 §9)
python -m src.dispatch.api            # default 127.0.0.1:8787

# the board
export DISPATCH_API_URL=http://127.0.0.1:8787
bun run build:web                     # -> web/dist (index.html, main.js, main.css)
bun run serve:web                     # http://127.0.0.1:8788
```

## Test it

```bash
bun test web        # 36 gates: one per acceptance criterion, plus the build
npx tsc --noEmit -p tsconfig.json
```

Both run in CI (`Kanban UI gates` / `Kanban UI build` steps of `Gate Verification`).

## Layout

| Path | Role |
|---|---|
| `src/api.ts` | typed client: config resolution, `board`, `transition` (409 → `TransitionRejected`), `events`, `health` |
| `src/dragModel.ts` | optimistic move / confirm / rollback, pure and tested |
| `src/poller.ts` | event poller: resumes from the last seen id, never re-processes, keeps polling through failures, stops on close |
| `src/BoardView.tsx` | the pure view — every render criterion is a server-render gate |
| `src/Board.tsx` | container: loading, polling, optimistic moves |
| `src/App.tsx` | shell: injected base URL, health line, error state |
| `web/build.ts` | `bun run build:web` — bundle + `index.html`, no extra tooling |

## What it deliberately does not do

No new backend, no schema changes, no second source of truth, no auth (the API is
no-auth and loopback-only by design), no websocket, no board editing — columns come
from the task state machine, not from user-created lists.

## Task record

Built from the epic in `docs/kanban-intent.json` (6 stories → 7 tasks); the plans,
ownership and provenance live in `specs/task-epic-kanban-ui-*` and `workflow.yaml`.
The gates for each story are the bun tests in `web/test/`.