# 08 — Intent & Dispatch Plane (story-based software development pipeline)

> **Status: implemented 2026-11-29 (Phases A–D).** This document is the feature set for extending
> the pipeline from research-brief-shaped work to **story-based software development**, plus the
> **dispatch/assignment plane** that records which agent works on which task, in what state, with
> what outcome. Phases A–D (intent, recursive decomposition, dispatch plane, REST API, GitHub
> projection) are built and green; Phase E (MCP + skill) and Phase F (kanban UI) are the remaining
> work. **Agent roles, parallel dispatch and Projects v2 automation are deliberately deferred** —
> see §10 for the built-vs-deferred split of each. Every phase below has deterministic acceptance
> criteria in the style of `docs/06`.

---

## 1. Why this exists

`Phase 2` intake is a `ResearchBrief`: `methodology_steps`, `equations` with `citations`,
`dataset_schemas` with Pandera dtypes, and a hard `citations: min_length=1`. That is a
*literature-synthesis* contract. Non-technical ideation ("I want X via Y when Z") has no natural
home in it: there is no `intent`, `story`, `trigger` or `acceptance_criterion` concept anywhere in
`src/` or the design docs, and pushing a non-scientific request through the research node either
fails closed or pressures the model into inventing a citation (forbidden by `AGENTS.md` rule 5).

The pipeline's *downstream* half (decompose → spec + red gates → isolated sandbox dispatch →
bounded retry → PR → CI) is sound and is reused unchanged. What is missing is a **front door**
shaped like software development, and a **dispatch plane** that makes multi-agent work observable.

### Feature set

| ID | Feature | Outcome |
|---|---|---|
| **SD-1** | Structured intent (Epic → Story → AcceptanceCriterion), ECA-shaped | A non-technical description compiles into a validated, reviewable intent tree |
| **SD-2** | Recursive decomposition + task planning | Intent → atomic task DAG with disjoint file ownership, deterministic and fail-closed |
| **SD-3** | Unit tests from acceptance criteria | One red-phase unit test per AC, coverage enforced by data, not by convention |
| **SD-4** | Dispatch plane: agents, assignments, leases, runs, events | "Who is working on what, in what state, with what outcome" is queryable |
| **SD-5** | GitHub Projects v2 projection + future kanban UI | The board and a future kanban client are *projections* of the plane, not new sources of truth |

---

## 2. Architecture and the direction of truth

Two systems, one rule: **Postgres is authoritative for intent/plan/state; GitHub and the working
tree are projections.**

```
                    ┌──────────────────────── Postgres (single source of truth) ─────────────────────┐
non-technical ──▶ SD-1 intent ──▶ SD-2 decomposition ──▶ SD-4 dispatch plane ──▶ SD-5 projection
intent (ECA)         epic/story/AC    task DAG             agents/assignments      GitHub Projects v2
                     (deterministic)  (deterministic)      /runs/events            + future kanban UI
                                                        │
                                                        ▼
                                       Phase 3/4 (existing, unchanged): spec.md + red gates,
                                       rootless-Podman worktree, offline verify, bounded retry, PR
```

Rules that make this safe:

1. **Files are regenerable projections.** `workflow.yaml`, `specs/<task_id>/spec.md` and
   `gate_contract.json` are generated from the DB, idempotently — the same tree always produces
   byte-identical output. Git stays authoritative for **code** and the **immutable gate artifacts**
   (`tests/gates/**`, `specs/**` remain `:ro` and gate-amendment-reviewed).
2. **No silent writes into protected paths.** The service emits *proposed* gate content into
   `reports/proposed-gates/<task_id>/`. Materialising it into `tests/gates/` requires the
   gate-amendment procedure in `docs/04` (Rule 1 of `AGENTS.md` is unchanged).
3. **Humans write advisory fields only** (Priority, Story Points, notes) and may *request* a state
   change, never perform one. Machine state precedence: Postgres wins; the GitHub worker and the
   kanban UI are consumers.
4. **Agent identity is asserted, not verified** (no auth). Every mutation records `actor`,
   `session_id` and `host` in `events`, so "which agent did this" is answerable even though the
   claim is unauthenticated. Accepted risk, documented here deliberately.

---

## 3. SD-1 — Structured intent

An intent is an Epic containing Stories; a Story is an ECA statement with acceptance criteria —
the story-based Agile shape, but machine-validated so the decomposition can be deterministic.

```jsonc
// intent.json — what a non-technical person (or a drafting agent) writes
{
  "epic": {
    "title": "Two-player Pong replica that runs in a browser",
    "priority": "P2",
    "context": "Greenfield repo, node 20 + TypeScript",
    "non_goals": ["no AI opponent", "no online play", "no sound"]
  },
  "stories": [
    {
      "trigger": "when a player presses up/down",
      "action": "the paddle accelerates and is clamped to the court bounds",
      "outcome": "paddle never crosses the opposite half",
      "acceptance_criteria": [
        "paddle stays within [0, courtHeight - paddleHeight] for any key sequence",
        "acceleration is applied per tick, independent of frame rate"
      ],
      "story_points": 3
    }
  ]
}
```

Pydantic models: `Epic`, `Story` (`trigger`, `action`, `outcome`, `acceptance_criteria[]`,
`story_points`, `labels[]`), `AcceptanceCriterion` (`ordinal`, `text`). Validation is fail-closed:
a story with no ACs, a duplicate AC text, or a cyclic parent reference is rejected. **No LLM
synthesis happens in the pipeline** — an agent may *draft* the JSON conversationally, but the
compiled artifacts are produced by pure functions (this is what keeps rule 5 intact).

## 4. SD-2 — Recursive decomposition and task planning

`decompose_story()` splits a story into child tasks **recursively** until the atomicity predicate
holds. Deterministic: the same tree always yields the same task DAG (ids, edges, owned files), which
keeps artifact generation idempotent.

**Atomicity predicate — a node is a leaf only if all hold:**

| Check | Enforced by |
|---|---|
| owns ≥1 `target_files` entry, disjoint from siblings | `WorkflowDAG.validate_disjoint_ownership` (existing) |
| every AC is covered by exactly one child, or by its own unit test | fail-closed coverage check (`_validate_coverage` pattern, existing) |
| size ≤ threshold (one module / ≤ N story points) | explicit field, rejection otherwise |
| depth ≤ `MAX_DEPTH` (4) | explicit field |

Provenance rides in the existing `WorkflowTaskNode.derived_from` field as
`story[3]` / `ac:2` / `epic:<id>` markers, so traceability from a raw trigger sentence down to a
unit test is a query, not a document. Splitting rules (in order): one task per acceptance criterion
when the criteria are independent; otherwise split along the story's declared sub-steps; otherwise
reject as under-specified (fail closed) rather than guess.

## 5. SD-3 — Unit tests from acceptance criteria

One unit test per AC (`acceptance_criteria → unit_tests` mapping is data, checked by the coverage
view). Tests are authored **RED first** in the existing gate-authoring phase and pre-flighted with
`src/pipeline/preflight.py` (CORRECT_RED) — the discipline already exists, so SD-3 is a generator
plus a coverage guarantee, not a new philosophy. Stories additionally carry one integration-level
gate; tasks carry unit gates. Verification runs the task's own gate file (already implemented), so a
20-task tree stays verifiable while siblings are legitimately still RED.

## 6. SD-4 — Dispatch plane

### 6.1 State machine (kanban columns are states)

```
backlog ─plan─▶ ready ─claim─▶ claimed ─start─▶ in_progress ─verify─▶ verifying ─pass─▶ done
                   ▲                │                │                  │
                   │             lease expires     fail                fail
                   │                ▼                ▼                  ▼
                   └────────── abandoned        failed ◀────────────────┘
                                          │
                                     attempt < max_retries ──▶ ready (attempt+1)
                                     attempt ≥ max_retries ──▶ gate:needs-human (terminal-ish)

any state ──▶ blocked (reason required; unblocks to the prior state)
any state ──▶ wontfix | duplicate (terminal, hidden from the default board)
```

Every transition writes an `events` row: `(entity, entity_id, from, to, actor, reason, at)`.

### 6.2 Tables

```sql
epics(id, title, priority, context, non_goals[], state, github_issue_number)
stories(id, epic_id, parent_id, trigger, action, outcome, story_points, labels[],
        story_points, depth, state, github_issue_number)
acceptance_criteria(id, story_id, ordinal, text, covered_by_task_id, test_name)
tasks(id, story_id, external_id, target_files[], gate_files[], gates jsonb,
      derived_from[], story_points, position, state, attempt, max_retries,
      branch, labels[], blocked_reason, updated_at)
agents(id, display_name, role, capabilities jsonb, status, session_id, host, last_seen_at)
assignments(id, task_id, agent_id, role, claimed_at, lease_expires_at, heartbeat_at,
            released_at, outcome,
            -- one active assignment per task, enforced in the DB
            UNIQUE (task_id) WHERE released_at IS NULL)
runs(id, task_id, assignment_id, attempt_no, mode, verdict, junit_path,
     diagnosis jsonb, duration_ms, started_at, finished_at)
constraints(id, scope, text, source, hindsight_id)
events(id, entity, entity_id, type, payload jsonb, actor, session_id, host, at)
github_sync(entity_type, entity_id, gh_node_id, gh_number, field_hashes jsonb, synced_at)  -- idempotent projection
```

Invariants: **one active assignment per task** (partial unique index) and **lease + heartbeat**,
so a crashed agent can never strand a task — on expiry the assignment is released with
`outcome='lease_expired'` and the task returns to `ready`. Claims are atomic conditional updates
(`UPDATE tasks SET state='claimed' WHERE id=? AND state='ready'` + row-count check), which behaves
identically on SQLite and Postgres — no `SKIP LOCKED`, no dialect-specific SQL in shared code paths.

### 6.3 API (no auth — loopback only, published via Caddy `*.home.arpa` per the podman-proxy MCP server, sibling repo `../podman-proxy`)

| Endpoint | Purpose |
|---|---|
| `POST /agents/register`, `POST /agents/{id}/heartbeat` | presence + lease renewal |
| `GET /intent/epics`, `POST /intent/epics`, `GET /intent/epics/{id}` | intent CRUD + tree |
| `POST /intent/stories/{id}/decompose` | recursive split → tree + **coverage report** |
| `POST /intent/stories/{id}/plan` | materialise task DAG + rows, emit file projections |
| `GET /tasks/ready?role=` | claimable work, topological |
| `POST /tasks/{id}/claim` | atomic claim (`409` when already held) |
| `POST /tasks/{id}/transition` | `{to, reason}` — guarded state machine = the kanban drag-drop endpoint |
| `POST /tasks/{id}/runs` (start/finish) | attempt, verdict, diagnosis → `runs` |
| `GET /tasks/{id}/history`, `GET /events?since=` | card history + live feed for the future UI |
| `GET /board` | columns × cards projection (kanban client needs nothing else) |
| `POST /sync/github` | push the state projection to Projects v2 |

Kanban-readiness is designed in now so the later phase costs nothing: `position` per column makes
reordering a single-column update; `GET /events?since=` is the live feed (poll, SSE later); grouping
keys (`epic`, `story`, `assignee`, `labels`, `story_points`) make swimlanes a query parameter.
**The kanban web UI itself is a future phase and is not in v1.**

## 7. SD-5 — GitHub Projects v2 projection

**Verified 2026-11-29.** Postgres is authoritative; GitHub is a projection driven off `events`
through one idempotent adapter (`github_sync` dedupes by node id + content hash). The board used is
**project #3 *Agentic Workflow Tool*** (`users/wgayton/projects/3`).

| Plane entity | GitHub artifact | Timing |
|---|---|---|
| Epic | Issue, label `epic`, a project item | on create |
| Story | Issue, label `story`, parented to the epic issue | on create |
| Acceptance criteria | checkboxes in the story issue body | with the story |
| Task | **nothing until first `ready`**, then an Issue (`task`, `agent-task`) linked to its story issue | lazily, so issue count tracks *dispatchable* work |
| Assignment / run | comment on the task issue (`Attempt 1/3 — verify GREEN`) + labels | on verdict only, never on heartbeats |
| Done | issue closed, card → Done | on `done` |

### Fields — what actually exists

`gh api graphql ... fields` on project #3 **already contains** the four canonical fields (re-verified
2026-11-29 after an earlier audit wrongly reported them missing: that audit read a field list
truncated at 20, and the custom fields sort *after* the built-ins):

| Field | Type / options | Source of truth |
|---|---|---|
| `Status` | single-select: `Todo` / `In Progress` / `Done` | matches the state machine |
| `Pipeline Phase` | single-select: `Research & Plan`, `Spec & Gate Contract`, `Red-Phase Gate Authoring`, `Implementation`, `Verify`, `Infrastructure`, `Chore`, `Done` | `docs/06` canonical vocabulary |
| `Gate Status` | single-select: `Not Started`, `Phase Isolation`, `RED-Verified`, `GREEN`, `Needs-Human`, `N/A` | `docs/06` canonical vocabulary |
| `Retry Count` | number | `tasks.attempt` |
| `Worktree Branch` | text | `tasks.branch` |

`ensure_fields()` therefore treats those five as **pre-existing no-ops** and creates only the three
genuinely missing ones, idempotently: `Agent` (text), `Blocked reason` (text), `Story Points`
(number). Single-select values are set **by option name**, never by a hard-coded option id — ids are
per-field and opaque, names are the documented vocabulary.

### The `gh`-backed client

`src/dispatch/gh_client.py` implements `ProjectsClient` by shelling out to `gh api graphql`
(orchestration code is permitted `subprocess`; Rule 4 forbids it only in the target modules under
`src/models/`). `GH_TOKEN` comes from the environment, never the repo.

**Board hygiene applying the mapping (#43):** the two open board items — `#12` (epic) and `#43`
(credential-backed implement loop) — were reconciled to the documented vocabulary: `#43` was missing
`Retry Count` and `Worktree Branch`, and `#12`'s body still described work that has since merged.
Both now carry the full field set and an accurate remaining-work summary.

---


## 8. Implementation phases and acceptance criteria

Each phase is its own branch + PR; `tests/gates/**` and `specs/**` stay untouched throughout.

### Phase A — intent models + recursive decomposition (SD-1, SD-2)
- `src/intent/schemas.py`, `src/intent/decomposer.py` (+ `tests/intent/`).
- Determinism: decomposing the same tree twice yields identical ids/edges/owned files.
- Fail-closed: a story with an uncovered AC, a duplicate AC, or a depth overflow raises
  `DecompositionError` naming the story and the gap.
- Ownership: two tasks claiming one file are rejected by `validate_disjoint_ownership`.
- `ruff check src/ tests/ && mypy src/ && pytest tests/ -q` green (**CI-enforced**).

### Phase B — dispatch plane (SD-4)
- `src/dispatch/{state,models,repository,postgres,service}.py`, `src/dispatch/schema.sql`,
  `scripts/dispatch/migrate.py` (+ `tests/dispatch/`).
- Double claim: first `200`, second `409`; one active assignment per task in SQLite *and* Postgres.
- Lease expiry with an injected clock: after `lease_ms` the task returns to `ready`, one
  `lease_expired` event, assignment released.
- Illegal transitions rejected naming the attempted pair; `attempt+1` on retry;
  `gate:needs-human` only at `attempt ≥ max_retries`.
- CI-safety: the suite runs on SQLite only — no network, no Postgres, no wall-clock.

### Phase C — REST service + feasibility fixes (SD-4)
- `src/dispatch/api.py` (FastAPI), `pyproject` gains `fastapi`, `uvicorn`, `psycopg[binary]`
  (deps) and `httpx` (dev), `[tool.setuptools] packages` gains `src.intent`, `src.dispatch`.
- `TestClient` round-trip for every table row in §6.3; default bind `127.0.0.1`, host/port from env.
- Caddy route + `docs/INSTALL_GUIDE` runbook; no-auth risk stated in `AGENTS.md`.

### Phase D — GitHub projection (SD-5) — **DONE (completed 2026-11-29)**
- `src/dispatch/github_projects.py` behind a `@runtime_checkable` `ProjectsClient`; sync is resumable
  after a mid-sync crash.
- `src/dispatch/gh_client.py` is the real `gh api graphql` implementation: lazy task materialisation
  (no issue until first `ready`), field writes only when the state hash moves, the hash recorded at
  issue creation so the next pass does not re-write what it just set, and heartbeats never reach the
  API.
- `ensure_fields()` verifies the existing board first and creates only the three genuinely missing
  fields (`Agent`, `Blocked reason`, `Story Points`); branch protection, labels and field presence
  were run against the live board as the **[LAB]** acceptance step (see §7).

### Phase E — MCP + skill guidance (SD-1..SD-4)
- `mcp/intent/` MCP server (wrapping the REST API, global OpenCode MCP registration) plus
  `.opencode/skills/intent-decomposition/SKILL.md` SOP: story format, AC rules, atomicity predicate,
  unit-test-first, stop conditions, provenance format.

### Phase F — kanban web UI (future, unstarted)
- Pure client of `GET /board` + `POST /tasks/{id}/transition`; no schema changes.

### Remaining work to call the plane operational
`gh`-backed `ProjectsClient` — removed 2026-11-29 (`src/dispatch/gh_client.py`); the interface and
the fixture tests had already pinned its shape.

1. **Board mapping verified, not assumed.** An earlier audit reported the canonical board fields as
   missing because it read a field list truncated at 20; the custom fields sort *after* the built-ins
   and were present all along. §7 now records the verified field inventory and option vocabulary.
2. **Phase E** MCP + skill, and **Phase F** kanban UI.
3. **Wire the existing dispatcher** (`src/pipeline/worktree_dispatcher.py`) to claim/transition/
   record runs through this plane, so `execute_task_with_retry` is a client rather than the
   recording mechanism. This is the prerequisite for the deferred parallel dispatch (§10.2) and
   Projects v2 automation (§10.3); it is tracked there, not scheduled here.

---

## 9. Known limits (recorded so they are not rediscovered)

- **No auth** ⇒ the API must stay loopback/Caddy-only; an unauthenticated actor can claim work or
  write transitions. Identity is asserted via `DISPATCH_ACTOR`/`DISPATCH_SESSION`/`DISPATCH_HOST`
  and recorded on every event. Mitigated by the audit log, not prevented.
- **Projects v2 is GraphQL-only** and rate-limited; projection is event-driven, never per-heartbeat.
- **CI cannot exercise Postgres or GitHub** ⇒ repository protocol + SQLite, adapter + fixtures.
- **Generated gates never land in `tests/gates/**` automatically** — the gate-amendment path is
  mandatory (Rule 1).
- **Recursive depth and AC count are capped**; an under-specified story fails closed rather than
  producing a shallow guess.

---

## 10. Deferred to a later phase (recorded 2026-11-29, updated 2026-11-29)

The original goal — *orchestrate a team of coding agents for coding projects* — had three missing
capabilities. One (agent roles) is now implemented and recorded as §10.3; two remain **deliberately
deferred**, not forgotten. Each entry states what already exists so the next phase starts from the
truth rather than rediscovering it. None of this is started without an explicit decision; the
canonical backlog is `docs/06` Phase G (the remaining slices) plus this section.

### 10.1 Parallel dispatch

| State | Detail |
|---|---|
| Deferred | Concurrent execution of the ready set, explicit merge ordering, resumable run ledger |
| Already built | The dispatcher is **serial** but *topologically correct* (`get_ready_tasks` + chain), per-task verify selection, and the plane's claim/lease/heartbeat machinery (`src/dispatch/service.py`) is designed for concurrent claimants (atomic conditional claims, one active assignment per task) |
| Missing | No worker pool / scheduler; `src/pipeline/failure_diagnostician.execute_task_with_retry` is **not wired to the plane** ("Remaining work" item 3 below) — the plane does not yet learn about attempts or verdicts; no `reports/runs/<run_id>.json` ledger |
| Consequence today | Tasks run one at a time (including through the new role graph); a mid-DAG crash loses the in-memory `completed` set (worktrees survive, state does not) |
| Prerequisite | The plane wiring above, otherwise a concurrent dispatcher has nothing to schedule against |

### 10.2 GitHub Projects v2 automation

| State | Detail |
|---|---|
| Deferred | Concurrent execution of the ready set, explicit merge ordering, resumable run ledger |
| Already built | The dispatcher is **serial** but *topologically correct* (`get_ready_tasks` + chain), per-task verify selection, and the plane's claim/lease/heartbeat machinery (`src/dispatch/service.py`) is designed for concurrent claimants (atomic conditional claims, one active assignment per task) |
| Missing | No worker pool / scheduler; `src/pipeline/failure_diagnostician.execute_task_with_retry` is **not wired to the plane** ("Remaining work" item 3 below) — the plane does not yet learn about attempts or verdicts; no `reports/runs/<run_id>.json` ledger |
| Consequence today | Tasks run one at a time; a mid-DAG crash loses the in-memory `completed` set (worktrees survive, state does not) |
| Prerequisite | The plane wiring above, otherwise a concurrent dispatcher has nothing to schedule against |

### 10.2 GitHub Projects v2 automation

| State | Detail |
|---|---|
| Deferred | Automatic, event-driven invocation of the projection, and the escalation/duplicate-issue automation |
| Already built | The full projection exists and is tested: `src/dispatch/github_projects.py` (`GithubProjection.plan/apply`, content-hash idempotence, lazy task materialisation) and the real `gh`-backed client `src/dispatch/gh_client.py` (`ensure_fields`, option-name writes) — `docs/08` §7 / Phase D |
| Missing | **Nothing in `src/` invokes it**: `POST /sweeps/github` is a placeholder ("register a projection adapter via `set_projection_adapter()`") and `GithubProjection` is referenced only by tests. There is no worker, cron or event hook |
| Consequence today | The board projection is correct code that has to be triggered by hand (or from a test) |
| Smallest next step | Register a `GithubProjection` adapter on the sweep endpoint + run it off `events` (never per heartbeat), then add `gate:needs-human` label/field automation at `attempt ≥ max_retries` |

### 10.3 Implementer and reviewer agent roles — implemented 2026-11-29

| State | Detail |
|---|---|
| Deferred | The remaining roles (planner / spec-author / gate-author / diagnostician) as agent invocations; a role for each is data the catalog can already express |
| Already built | `src/pipeline/roles.py` — the role catalog (`implementer`, `reviewer`) as **data**: pipeline phase, sandbox mode, prompt template, handoff reads/writes, read-only flag. `src/pipeline/delegation.py` — the LangGraph graph that owns the policy: `prepare → implement → check_immutability → verify → review → diagnose → decide`, bounded retries, tamper detection, needs-human escalation |
| How the two are kept independent | The implementer runs under `PIPELINE_PHASE=IMPLEMENTATION` and is the only role that may write `src/**`. The reviewer is a **separate invocation** under `PIPELINE_PHASE=VERIFY` with the worktree mounted **read-only** (`review` mode in `scripts/sandbox/run_worktree_sandbox.sh`), and its verdict is a JSON object on stdout, parsed host-side by `parse_review_verdict` |
| Fail-closed | A green gate run is **not** success: the graph requires both green gates and an approving reviewer. Reviewer output that cannot be parsed, or an approval carrying blocker/major findings, is rejected at the schema level — there is no code path that returns an unverified approval |
| Handoff artifacts | `reports/handoffs/<task_id>/` (gitignored, regenerable) — **never** `specs/**`, which stays immutable under Rule 1; `assert_unprotected` enforces this on path segments |
| Recorded | Reviewer verdicts land in `runs.verdict` (the field already existed) and in the handoff artifact, so "who approved what, on which attempt" is answerable |
| Run it | `python -m src.pipeline.run_pipeline --query "..." --delegate-roles` (Phase 4 then delegates instead of running the serial prompt loop) |
| Tests | `tests/pipeline/test_roles.py` (19) + `tests/pipeline/test_delegation.py` (15) drive the real graph through a fake dispatcher: pass path, gate-failure retry, reviewer-rejection retry, budget exhaustion, tampering, vacuous pre-flight, unusable reviewer output. The `gate-guard` plugin now blocks *all* writes under `VERIFY`, and its 7 tests run in CI |

### 10.4 What this deferral does **not** touch

- **Executable research tolerances — implemented 2026-11-29.** A brief can now declare each
  tolerance in a typed vocabulary (`schemas.NumericalInvariant`: `approximates`,
  `conserves_total`, `conserves_row_totals`, `all_finite`, `all_non_negative`) and
  `gate_authoring` renders a real assertion per kind instead of a comment. Literal `args` only,
  fail-closed validation, and a declared invariant with no generated test is rejected as unmapped.
  `docs/06` Phase G5 carries the acceptance criteria; the honest limit is recorded there: when a
  brief declares only free text, the gate documents the tolerance and checks importability only.
- **The plane's core (Phases A–D) is complete and green**; deferring orchestration does not mean
  deferring the intent/decomposition/dispatch substrate those phases delivered.
- The plane's core (Phases A–D) is complete and green; deferring orchestration does not mean
  deferring the intent/decomposition/dispatch substrate those phases delivered.

## 11. References

- `docs/06_Project_Plan_and_Acceptance_Criteria.md` — Phase G (team orchestration) and the deterministic
  acceptance-criteria style used here.
- `docs/02_Schemas_and_Contracts_Spec.md` §4 — the existing deterministic decomposition rules this
  feature set extends.
- `docs/04_Deterministic_Gates_and_Test_Harness.md` — red-phase gate authoring and the amendment
  procedure.
- `AGENTS.md` §4 — the non-negotiable rules (immutability, red-before-green, deterministic
  verification, no fabrication, secrets) that apply unchanged.