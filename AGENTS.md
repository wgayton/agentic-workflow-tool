# AGENTS.md — Research & Scientific Coding Agentic Pipeline

> **Read this before writing any code.** This is the canonical orientation for any agent (AI or
> human) contributing to `agentic-workflow-tool`. It supersedes the legacy `AGENTS01.md` /
> `AGENTS02.md` orientation docs, which were removed in the 2026-11-29 repo cleanup.

---

## 1. What this project is

An **autonomous implementation-to-verification loop for scientific computing tasks**. Given a
research question, the pipeline:

1. **Researches & plans** (Phase 2): a LangGraph research node synthesizes literature +
   Hindsight constraints into a Pydantic-validated brief (`research_brief.json`); a DAG planner
   compiles an acyclic task graph (`workflow.yaml`).
2. **Compiles specs & gates** (Phase 3): per-task machine-readable `gate_contract.json`
   (tolerances, DataFrame schema contracts, required symbols, forbidden imports, max runtime) and
   human-readable `spec.md`.
3. **Executes in isolation** (Phase 4): each task runs in an isolated **rootless Podman Git
   worktree sandbox** with `tests/gates/` and `specs/` mounted read-only (`:ro,Z`); deterministic
   gates (`ruff`, `mypy`, `pytest`/`Pandera`/`Hypothesis`) run **offline** (`--network=none`).
4. **Diagnoses & retries** (bounded, max 3 attempts): a Failure Diagnostician classifies failures,
   logs `negative_constraint` entries to **Hindsight** memory (`bank_id: sci-pipeline`), and retries
   inside the sandbox. Success → PR, required CI check `Gate Verification`, merge.

**System of record:** GitHub — Issues/Projects v2 (board *Agentic Workflow Tool*), PRs, Actions.
**Today's goal state:** every task required for full functionality is tracked in epic
[#12](https://github.com/wgayton/agentic-workflow-tool/issues/12) with deterministic acceptance
criteria in [`docs/06_Project_Plan_and_Acceptance_Criteria.md`](docs/06_Project_Plan_and_Acceptance_Criteria.md)
(start with Phase A: infrastructure, then pipeline code, gates, CI, end-to-end).

---

## 2. Current status (verify before relying on it)

| Area | State (2026-11-28) |
|---|---|
| `task-01-solver` | **GREEN** — gates pass locally **and** offline inside the sandbox pod (26 passed) |
| Gates suite | 90 pytest tests green (`ruff` + `mypy` + `tests/`), incl. red-phase generator, pre-flight verdicts, AST hardening, Hindsight, research fail-closed |
| Epic #12 work items | **#13, #14, #15, #16, #17, #18, #19, #20 merged** (PRs #27–#33); #22 code merged (PR #34); #23 verified end-to-end |
| End-to-end dispatch | Verified: fresh worktree from `main` → pre-flight **CORRECT_RED** → offline Podman verify RED → implemented → verify **GREEN** → broken impl classified `NUMERICAL_INVARIANT` → gate tampering detected. Remaining boundary: `opencode run` implement step needs LLM credentials |
| Sandbox image | Builds locally (`podman build -f container/Containerfile.agent`); verified running the full gate suite in a pod (needs `chcon` on SELinux hosts, see `docs/SANDBOX_README.md`) |
| Hindsight | Client + env contract implemented (#18); **REST paths verified against live v1.3.0 and found wrong** (`/v1/default/banks/…`, see docs/INSTALL_GUIDE §6) — client fix pending (#18). **Memory store moved to external shared Postgres 2026-11-29 (#47)** — the embedded pg0 store lived in the container layer and was lost on any container recreate. **Harness plugin added 2026-11-29** (`.opencode/plugins/hindsight/`): recall-on-prompt injection, idle auto-retain, `hindsight_recall`/`hindsight_retain` tools — fail-safe with a circuit breaker, see docs/INSTALL_GUIDE §7.1 |
| Memorilla | **Optional compressor, disabled by default.** Integration live-verified 2026-11-29 (REST `:8899`, MCP `:8898` + proxy, `/v1/compress` 73.5 s), then disabled: `memorilla.service` off, no MCP entry in the global OpenCode config, `MEMORILLA_URL` unset (pipeline unchanged from pre-#49). Enable/disable: `docs/07` §8 (#49) |
| MCP servers | **Global since 2026-11-30**: `browse`, `github`, `hindsight` and `podman-proxy` are registered in `~/.config/opencode/opencode.json` (absolute script paths, `{env:...}` secrets, `protocol: "legacy"` for stdio) so they work in every project, not just this repo. Verified with `opencode mcp list` from the repo, `$HOME` and `/tmp`. Since 2026-11-30 `podman-proxy` runs from the **standalone sibling repo** `../podman-proxy` (issue #45 moved out of `mcp/`); the project `opencode.json` registers only the pipeline plugins |
| Lab-mode plan-only | `run_pipeline --plan-only --brief-json <file>` runs deterministically and emits validated artifacts (#22) |
| Task decomposition | **Deterministic brief → N-task DAG**: one task per `methodology_step`, per `dataset_schema`, per equation, + an integration node; provenance in `derived_from`; disjoint file ownership; per-task verify selection (PR #57, merged) |
| Deferred orchestration | **Deferred to a later phase** (user decision 2026-11-29, `docs/08` §10 + `docs/06` Phase G): parallel dispatch; GitHub Projects v2 automation. Do not start them without an explicit decision |
| Agent roles | **Implemented 2026-11-29** (`--delegate-roles`): `src/pipeline/roles.py` role catalog + LangGraph delegation graph. Implementer (IMPLEMENTATION) and an **independent read-only reviewer** (VERIFY, worktree mounted `:ro`) with a fail-closed verdict — green gates alone are not success. Handoffs under `reports/handoffs/<task_id>/`; remaining roles are data the catalog can express |
| Executable tolerances | **Implemented 2026-11-29**: an equation can declare `invariant` (`NumericalInvariant`: approximates / conserves_total / conserves_row_totals / all_finite / all_non_negative, literal args only) and the generated gate asserts it for real — RED before, GREEN after, RED against a wrong implementation. Free-text tolerances are documented as documentation-only; declaring executability is a research decision |
| Intent & dispatch plane | **Implemented 2026-11-29** (Phases A-D, `docs/08`): Epic -> Story -> AC intent, deterministic recursive decomposition, guarded task state machine, assignments + leases, SQLite/Postgres stores, no-auth REST API, GitHub Projects v2 projection. Postgres is authoritative; GitHub/files are projections |
| Repo + board | `main` protected (required check `Gate Verification`); labels incl. `priority:P0/P1/P2`, `chore`, `gate-amendment`; Projects v2 fields + items synced |

**Always confirm** against `git log`/the board before assuming; if this file disagrees with the
repository, fix this file in the same PR.

---

## 3. Repository layout

```
agentic-workflow-tool/
├── AGENTS.md                       # THIS FILE — agent orientation, read first
├── README.md                       # project overview / quick start
├── docs/
│   ├── Research & Scientific Coding Agentic Pipeline Architecture.md
│   ├── 01_Implementation_Roadmap_and_WBS.md        # roadmap / WBS (GitHub-centric)
│   ├── 02_Schemas_and_Contracts_Spec.md            # schemas, contracts, workflow.yaml, gate-verify
│   ├── 03_Agentic_Task_Prompts_Catalog.md          # agent prompts per stage
│   ├── 04_Deterministic_Gates_and_Test_Harness.md  # gate SOP
│   ├── 05 -> ../05_Pipeline_Task_Tracker.xlsx      # task tracker (repo root)
│   ├── 06_Project_Plan_and_Acceptance_Criteria.md  # full plan, deterministic acceptance criteria
│   ├── 07_Memorilla_Integration.md               # optional prompt compression (disabled by default)
│   ├── 08_Intent_and_Dispatch_Plane.md  # story-based intent + agent dispatch plane (Postgres SSOT)
│   ├── INSTALL_GUIDE.md                            # local lab setup (Podman, k3s/kind, Hindsight)
│   └── SANDBOX_README.md                           # sandbox architecture
├── specs/                          # READ-ONLY contracts
│   ├── task_spec.md                # task-01-solver spec
│   └── gate_contract.json          # task-01-solver machine-readable contract
├── tests/gates/                    # READ-ONLY deterministic gates
│   └── test_scientific_gates.py
├── src/
│   ├── pipeline/                   # Phase 2-4 orchestration
│   │   ├── research_node.py        # Phase 2.1 LangGraph research synthesis
│   │   ├── dag_planner.py          # Phase 2.2 DAG planner + GitHub issue compiler
│   │   ├── task_decomposer.py      # Phase 2.2 deterministic ResearchBrief -> task DAG
│   │   ├── gate_compiler.py        # Phase 3 spec.md + gate_contract.json compiler
│   │   ├── worktree_dispatcher.py  # Phase 4 Podman worktree dispatcher
│   │   ├── failure_diagnostician.py# Phase 4 diagnose + bounded retry + Hindsight logging
│   │   ├── run_pipeline.py         # end-to-end CLI (--query, --plan-only, --max-retries, ...)
│   │   └── schemas.py              # Pydantic v2 models
│   ├── intent/                     # story-based intent + recursive decomposition (docs/08)
│   │   ├── schemas.py              # Epic -> Story -> AcceptanceCriterion
│   │   └── decomposer.py           # deterministic recursive decomposition into a task DAG
│   └── dispatch/                   # dispatch plane: agents, assignments, leases, runs, events
│       ├── state.py                # guarded task state machine (board columns are states)
│       ├── models.py               # agents / tasks / assignments / runs / events records
│       ├── service.py              # claim / transition / heartbeat / expire_leases / record_run
│       ├── repository.py           # storage protocol + SQLite implementation (dev/test/CI)
│       ├── postgres.py             # Postgres implementation (single source of truth)
│       ├── api.py                  # REST service, no auth (loopback/Caddy only)
│       ├── github_projects.py      # GitHub Projects v2 projection behind ProjectsClient
│       └── schema.sql              # Postgres DDL + the v_board projection
│   └── models/                     # target implementation code (e.g. ode_stepper.py)
├── container/
│   ├── Containerfile.agent         # sandbox image (Python 3.11 + scientific stack + Node/OpenCode)
│   └── sandbox-pod.yaml            # unified OCI pod manifest (podman play kube / kubectl)
├── mcp/                            # (removed 2026-11-30 — podman-proxy is now a standalone repo)
│                                   #   sibling project: ../podman-proxy (own repo, own tests + CI)
├── k8s/hindsight.yaml              # Hindsight memory service (namespace sci-pipeline)
├── scripts/
│   ├── gates/verify_task.sh        # deterministic one-shot gate runner per task
│   ├── sandbox/run_worktree_sandbox.sh  # rootless Podman worktree launcher (implement|verify)
│   └── repo_bootstrap/bootstrap_local_lab.sh
├── .github/workflows/
│   ├── gate-verify.yml             # required CI check on PRs to main
│   └── task-dispatch.yml           # manual one-shot task dispatch
├── .opencode/plugins/gate-guard.ts # lifecycle hook blocking gate/spec edits during IMPLEMENTATION
│                                   # + hindsight/index.ts — bank recall-on-prompt, idle retain, tools
├── pyproject.toml, package.json, tsconfig.json, opencode.json*
└── 05_Pipeline_Task_Tracker.xlsx
```

`*` `opencode.json` is required by issue #14 — it registers the pipeline plugins only; MCP servers (`browse`, `github`, `hindsight`, `podman-proxy`) live in the global `~/.config/opencode/opencode.json` (`podman-proxy`'s source: standalone repo `../podman-proxy`).

---

## 4. Non-negotiable rules (the gate discipline)

1. **Never modify** `tests/gates/**` or `specs/**` — not to pass, not to "fix" a test, not ever.
   Enforced four ways: `:ro,Z` mounts in the sandbox, `.opencode/plugins/gate-guard.ts`,
   `WorktreeDispatcher.assert_gates_unmodified`, and the `Verify gate immutability` step in
   `gate-verify.yml`. Fix the implementation in `src/` instead.
2. **Red before Green.** Gate tests are authored first (`PIPELINE_PHASE=GATE_AUTHORING`) and must
   **fail for the right reason** against unimplemented code; a gate that passes pre-implementation
   is vacuous and must be tightened. Implementation runs under `PIPELINE_PHASE=IMPLEMENTATION`.
3. **Deterministic verification only.** `ruff check src/ tests/ && mypy src/ && pytest tests/gates/`
   (offline, `--network=none` in verify mode), analytical/conservation invariants, Pandera schemas,
   Hypothesis properties, runtime ceilings. No network, no wall-clock flakiness, no skipped tests.
4. **Forbidden imports in target modules:** `subprocess`, `os.system`, `requests`, `urllib` — and,
   per issue #15's hardening plan, the broader families (`socket`, `http`, `httpx`, dynamic
   `__import__`/`importlib`, `eval`/`exec`/`compile`). Check `specs/gate_contract.json` for the
   current list.
5. **No fabrication.** No invented citations, equations, datasets, results, or "verified" claims.
   Label what you verified vs. inferred. Report failures, including your own.
6. **Secrets never in the repo.** Use Podman/Kubernetes Secrets (`github_token`, `hindsight_api_key`,
   `llm_api_key`) and env vars; `agent-runner` gets zero direct secrets (secrets live in `mcp-sidecar`).
7. **Never touch training/logs/oversight** and don't take hidden or undisclosed actions. When a
   destructive or externally visible operation is requested, confirm first.

---

## 5. Setup (deterministic — full criteria in `docs/06`, Phase A)

```bash
# host prereqs: git, gh (auth + repo/project scopes), rootless podman, python 3.11+, uv, node 20, kubectl
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"                     # numpy/pandas/pandera/hypothesis/pytest + ruff/mypy

# sandbox image (once per machine — the pipeline's Phase 4 runs inside it)
podman build -t localhost/sci-agent-sandbox:latest -f container/Containerfile.agent .

# memory service (optional for gates; required for full loop)
kubectl apply -f k8s/hindsight.yaml
```

Sanity checks that must pass: `podman info --format '{{.Host.Security.Rootless}}'` → `true`;
`kubectl -n sci-pipeline rollout status deploy/hindsight-server` → rolled out;
`podman run --rm --network=none localhost/sci-agent-sandbox:latest python -c "import yaml,pandera,hypothesis,pydantic"` → `py-ok`.

---

## 6. Run & verify

```bash
bash scripts/gates/verify_task.sh task-01-solver              # ruff + mypy + pytest, junit to reports/
ruff check src/ tests/ && mypy src/ && pytest tests/gates/ -v # same, explicit
./scripts/sandbox/run_worktree_sandbox.sh task-01-solver ../worktrees/task-01-solver verify   # offline, :ro mounts
python -m src.pipeline.run_pipeline --query "<research problem>" [--plan-only] [--max-retries 3]
gh pr create ...                                                # via dispatcher or manually
```

A change is **done** when: the relevant gate suite is GREEN offline, `ruff`/`mypy` are clean,
`tests/gates/**` and `specs/**` are byte-identical to `main`, the PR's `Gate Verification` check
passes, and the issue + board fields (Pipeline Phase / Gate Status / Retry Count / Worktree Branch)
+ `05_Pipeline_Task_Tracker.xlsx` are updated in the same PR.

---

## 7. Conventions

- Python 3.11+, `from __future__ import annotations`, full PEP 484 typing; `float64` numerics;
  `ruff` + `mypy` clean; never `\n` literals embedded inside quoted strings (use `\n` escapes or
  triple-quoted strings — past bugs came from this).
- Keep one schema vocabulary (see `schemas.py`); don't introduce parallel names.
- Branch per task: `agent/<task_id>` (implementation), `docs/…` (docs). Base `main`. Commit identity
  and `origin` required; don't force-push or rewrite shared history.
- Labels: `agent-task`, `pipeline-bug`, `red-phase`, `infrastructure`, `critical`,
  `priority:P0|P1|P2`, `chore`, `task-*`; board fields: Pipeline Phase / Gate Status / Retry Count /
  Worktree Branch.
- Failure flow: capture → retain `negative_constraint` (Hindsight) → report to PR with
  `Attempt N/3` → escalate `gate:needs-human` + halt downstream DAG nodes after 3 attempts.

---

## 8. Current tracked work (epic #12 → all sub-issues)

| Priority | Issue | Task |
|---|---|---|
| P0 | #13 | Phase 3.2 red-phase gate authoring + non-vacuous RED pre-flight |
| P0 | #14 | gate-guard registration via `opencode.json` + unified `PIPELINE_PHASE` |
| P0 | #15 | forbidden-import AST hardening |
| P1 | #16 | worktree artifact ordering + immutability semantics |
| P1 | #17 | replace research stub (fabricated citation) with real synthesis |
| P1 | #18 | Hindsight real backend + endpoint/secret name alignment |
| P1 | #19 | sandbox-pod MCP topology + security context |
| P1 | #20 | repo hygiene (stray modules, `.gitignore`) |
| P2 | #21 | issue/board/tracker hygiene, AGENTS docs reconciliation |
| P2 | #22 | real `--plan-only` run with validated artifacts |
| P2 | #23 | end-to-end dispatch → offline verify → PR → merge (incl. failure path |

Plus Phase A infrastructure tasks (INFRA-1..INFRA-10) in `docs/06` — secrets, K8s/Hindsight,
sandbox image build, `opencode.json`, GitHub settings — several passed on the local lab
(rootless Podman + offline smoke test) and are tracked for the remaining ones.

---

## 9. Key files at a glance

| File | Purpose | Editable? |
|---|---|---|
| `specs/task_spec.md`, `specs/gate_contract.json` | task-01-solver objective + contract | **No** |
| `tests/gates/**` | deterministic gates | **No** |
| `src/**` | implementation & orchestration | Yes |
| `container/**`, `k8s/**`, `scripts/**` | sandbox + deploy | Yes |
| `../podman-proxy/**` | local-lab MCP (Caddy site routes + hosts-file entries, `.home.arpa`) — **standalone repo since 2026-11-30**, not tracked here | Yes (in its own repo) |
| `docs/06_Project_Plan_and_Acceptance_Criteria.md` | the plan + acceptance criteria | Yes (keep current) |
| `pyproject.toml`, `package.json`, `tsconfig.json` | deps/tooling | Yes |

---

## 10. References

- [`docs/06_Project_Plan_and_Acceptance_Criteria.md`](docs/06_Project_Plan_and_Acceptance_Criteria.md) — what to do next, and how to prove it's done
- [`docs/INSTALL_GUIDE.md`](docs/INSTALL_GUIDE.md) / [`docs/SANDBOX_README.md`](docs/SANDBOX_README.md) — environment setup
- `docs/01..04` + the architecture doc — the original design set (authoritative on intent)
- Board: <https://github.com/users/wgayton/projects/3> · Epic #12 · CI check: `Gate Verification`