# 06 — Project Plan & Deterministic Acceptance Criteria

**Research & Scientific Coding Agentic Pipeline** — every task required for the project to become
fully functional, in dependency order, starting with **infrastructure installation, configuration
and testing**.

> **How to read this plan.** Every task has an ID, dependencies, and *acceptance criteria* that are
> **deterministic**: a command (or exact script) plus the exact pass/fail condition. Run from repo
> root unless noted. `>=N` means "at least". Anything marked **[LAB]** must be confirmed on the local
> lab machine (Hindsight/MCP/OpenCode behavior not verifiable from CI alone). Nothing is "done"
> until its acceptance criteria are run and recorded (issue comment or tracker).
>
> **Canonical vocabulary** (keep in sync with the Projects v2 fields):
> *Pipeline Phase:* `Research & Plan → Spec & Gate Contract → Red-Phase Gate Authoring →
> Implementation → Verify`. *Gate Status:* `Not Started → RED-Verified → GREEN` (or `Needs-Human`,
> `Phase Isolation`, `N/A`).

---

## Phase A — Infrastructure: installation, configuration, testing

### A1. Host prerequisites — *INFRA-1*
Install/verify core tooling. (Reference: `docs/INSTALL_GUIDE.md` Step 1–2.)

**Acceptance criteria**
- `git --version` → exit 0; `gh --version` → exit 0.
- `gh auth status` → shows account `wgayton` (active) and token scopes including `repo` **and** `project`.
- `podman version` → client+server both **≥ 6.0**.
- `podman info --format '{{.Host.Security.Rootless}}'` → `true`.
- `python3 --version` → `3.11+`; `uv --version` → exit 0.
- `node --version` → `v20.x`; `npm --version` → exit 0.
- `kubectl version --client` → exit 0; cluster reachable: `kubectl get nodes` → **1 Ready node**.
- `gh auth setup-git` configured (`git config --global credential.https://github.com.helper` contains `gh`).
**Depends on:** nothing.

### A2. Rootless Podman identity and sockets — *INFRA-2*
**Acceptance criteria**
- `grep "^${USER}:" /etc/subuid /etc/subgid` → at least one range each.
- `test -S "$(podman info --format '{{.Store.ConfigRoot}}' >/dev/null; echo "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/podman/podman.sock")"` → true (socket present).
- `DOCKER_HOST=unix://${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/podman/podman.sock podman info --format '{{.Host.Security.Rootless}}'` → `true`.
- Offline smoke test: `podman run --rm --network=none docker.io/library/alpine:latest echo ok` → stdout `ok`, exit 0.
- `podman play kube --help` → exit 0 (K8s pod manifest parity path).
**Depends on:** INFRA-1.

### A3. Secrets — one canonical set, provisioned, never in the repo — *INFRA-3*
**Canonical names (this plan)**: Podman secrets `github_token`, `hindsight_api_key`, `llm_api_key`;
K8s secret `sci-pipeline-secrets` in namespace `sci-pipeline` with keys `HINDSIGHT_API_KEY`,
`GITHUB_TOKEN`, `LLM_API_KEY`.
**Acceptance criteria**
- `podman secret inspect github_token`, `podman secret inspect hindsight_api_key`,
  `podman secret inspect llm_api_key` → each exit 0.
- `kubectl -n sci-pipeline get secret sci-pipeline-secrets -o json | jq -r '.data | keys[]'` →
  **exactly** `GITHUB_TOKEN`, `HINDSIGHT_API_KEY`, `LLM_API_KEY` (order-insensitive).
- Repo scan (must be empty): `git grep -nE 'ghp_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9]{20,}|(api[_-]?key|token|password)\s*[:=]\s*["'\''][A-Za-z0-9_\-]{16,}'` → no matches.
- `k8s/hindsight.yaml`, `container/sandbox-pod.yaml`, `docs/INSTALL_GUIDE.md` all reference the
  canonical key names above (documentation vs. manifests agreement):
  `git grep -n 'hindsight-api-key\|HINDSIGHT_API_KEY\|hindsight_api_key' -- k8s container docs | grep -v docs/INSTALL_GUIDE.md` → only `HINDSIGHT_API_KEY`-style canonical keys.
**Depends on:** INFRA-1.
**Fixes:** drift found in #18.

### A4. Local Kubernetes + Hindsight memory service — *INFRA-4*
**Acceptance criteria**
- `kubectl apply -f k8s/hindsight.yaml` → exit 0.
- `kubectl -n sci-pipeline rollout status deploy/hindsight-server --timeout=180s` → `successfully rolled out`.
- `kubectl -n sci-pipeline get svc hindsight-service -o jsonpath='{.spec.ports[0].port}'` → `8888`.
- `kubectl -n sci-pipeline exec deploy/hindsight-server -- sh -c 'command -v curl >/dev/null && curl -fsS -o /dev/null -w "%{http_code}" http://127.0.0.1:8888/ || echo NO_CURL'` → HTTP status **< 500** (record the exact code) **[LAB]** — endpoint path per Hindsight docs.
- `kubectl -n sci-pipeline get pods -l app=hindsight-server -o jsonpath='{.items[0].status.phase}'` → `Running`.
- `kubectl -n sci-pipeline exec deploy/hindsight-server -- sh -c 'pgrep -af "pg0.*postgres" || echo none'` → `none` **[LAB]** — the memory DB is the external `hindsight-postgres` service, not the embedded pg0 store in the container layer (issue #47).
**Depends on:** INFRA-3.
**Fixes:** endpoint/naming drift found in #18; persistence moved to external Postgres in #47.

### A4b. Memorilla compression service + MCP — *MEM-1* (issue #49)

**Acceptance criteria**
- `ruff check src/ tests/ && mypy src/ && pytest tests/ -q` → clean, all green (**CI-enforced**).
- `pytest tests/pipeline/test_memorilla.py -q` → client payload/guard/fail-closed coverage, research-graph selection only when `MEMORILLA_URL` is set, no credentials in payloads.
- `git grep -n MEMORILLA_ -- src docs container` → one canonical env contract documented in `docs/07` and INSTALL_GUIDE §12.
- `podman build -t localhost/memorilla-service:latest -f container/Containerfile.memorilla .` → exit 0; `python -c "import memorilla, memorilla.llm, memorilla.memory"` inside the image works without vLLM.
- **[LAB]** running service: `curl -s http://127.0.0.1:8899/health` → `status` present; `POST http://127.0.0.1:8898/mcp` `initialize` → `serverInfo.name == "memorilla"` and `tools/list` → `memorilla_compress/answer/health`.
- **[LAB]** one `POST /v1/compress` over a small collection → a `MemoryCompression`-shaped answer, or an explicit error (never an empty/fabricated digest); record latency on #49.
**Depends on:** INFRA-4 (Podman lab), MEM-0 (docs/07).

### A4b. Memorilla compression service + MCP — *MEM-1* (issue #49)

**Acceptance criteria**
- `ruff check src/ tests/ && mypy src/ && pytest tests/ -q` → clean, all green (**CI-enforced**).
- `pytest tests/pipeline/test_memorilla.py -q` → client payload/guard/fail-closed coverage, research-graph selection only when `MEMORILLA_URL` is set, no credentials in payloads.
- `git grep -n MEMORILLA_ -- src docs container` → one canonical env contract documented in `docs/07` and INSTALL_GUIDE §12.
- `podman build -t localhost/memorilla-service:latest -f container/Containerfile.memorilla .` → exit 0; `python -c "import memorilla, memorilla.llm, memorilla.memory"` inside the image works without vLLM.
- **[LAB]** running service: `curl -s http://127.0.0.1:8899/health` → `status` present; `POST http://127.0.0.1:8898/mcp` `initialize` → `serverInfo.name == "memorilla"` and `tools/list` → `memorilla_compress/answer/health`.
- **[LAB]** one `POST /v1/compress` over a small collection → a `MemoryCompression`-shaped answer, or an explicit error (never an empty/fabricated digest); record latency on #49.
**Depends on:** INFRA-4 (Podman lab), MEM-0 (docs/07).

### A5. Build the sandbox image — *INFRA-5*
**Acceptance criteria**
- `podman build -t localhost/sci-agent-sandbox:latest -f container/Containerfile.agent .` → exit 0.
- `podman image exists localhost/sci-agent-sandbox:latest` → exit 0.
- Contents check (single command):
  `podman run --rm --network=none localhost/sci-agent-sandbox:latest sh -c 'python -c "import numpy,pandas,pandera,hypothesis,pydantic,yaml; print(\"py-ok\")" && which ruff mypy pytest && node --version && opencode --version'` → contains `py-ok`, three paths, `v20.x`, and an OpenCode version string.
- `podman inspect localhost/sci-agent-sandbox:latest --format '{{.Config.User}}'` → **non-empty** (non-root) — *required for INFRA-13/K8s `runAsNonRoot`; if empty, fix `Containerfile.agent` first (part of #19).*
- Image size recorded (optional telemetry): `podman image inspect ... --format '{{.Size}}'`.
**Depends on:** INFRA-2, INFRA-3.
**Blocks:** A7, A8, D-phase and E-phase tasks.

### A6. OpenCode + gate-guard plugin registration — *INFRA-6*
**Acceptance criteria**
- `opencode.json` exists at repo root and contains `plugin: ["./.opencode/plugins/gate-guard.ts"]`
  (verify with `python -c "import json;print(json.load(open('opencode.json'))['plugin'])"`).
- `test -d node_modules/@opencode-ai/plugin` after `npm ci` (or `npm install`) → true.
- `npx tsc --noEmit -p tsconfig.json` → exit 0.
- `git ls-files --error-unmatch opencode.json package.json tsconfig.json` → all exit 0 (committed).
**Depends on:** INFRA-1.
**Related:** #14 (phase vocabulary), #20 (hygiene).

### A7. Sandbox launcher wiring (worktree → Podman) — *INFRA-7*
**Acceptance criteria**
- `bash -n scripts/sandbox/run_worktree_sandbox.sh` → exit 0; `test -x scripts/sandbox/run_worktree_sandbox.sh` → true.
- Usage guard: `bash scripts/sandbox/run_worktree_sandbox.sh` → exit **2**, stderr contains `Usage:`.
- `python -c "import tomllib,pathlib; ..."`—n/a. Instead: default path in code matches the script on disk:
  `python - <<'PY'`-style check via grep: `git grep -n 'run_worktree_sandbox.sh' -- src | grep -v 'scripts/sandbox/run_worktree_sandbox.sh'` → **no matches** (all references point at the real path).
- Dry-run mount syntax (no container started):
  `bash -c 'set -n' scripts/sandbox/run_worktree_sandbox.sh` (parse-only) → exit 0.
**Depends on:** INFRA-5, INFRA-6.

### A8. MCP servers (Hindsight + GitHub) — *INFRA-8* **[LAB]**
**Acceptance criteria**
- The **global** MCP config declares both servers (hindsight, github) with env-var secrets (no inline secrets) — promoted to global on 2026-11-30 so every project shares them:
  `python -c "import json;c=json.load(open('$HOME/.config/opencode/opencode.json'))['mcp']['servers'];assert {'hindsight','github'}<=set(c)"` → exit 0.
- The project `opencode.json` declares **no** MCP servers (plugins only):
  `python -c "import json;c=json.load(open('opencode.json'));assert 'mcp' not in c"` → exit 0.
- Live reachability **[LAB]**: OpenCode lists both MCP tools for a fresh session
  (e.g., `opencode run --print-logs ...` / MCP health check per OpenCode docs; record exact command + output).
- Hindsight memory round-trip **[LAB]**: recall for `bank_id=sci-pipeline` returns HTTP 200 and a
  JSON body (see B7 for the code-level version).
**Depends on:** INFRA-4, INFRA-6.

### A9. GitHub repository configuration — *INFRA-9*
**Acceptance criteria**
- Branch protection: `gh api repos/wgayton/agentic-workflow-tool/branches/main/protection --jq '.required_status_checks.contexts'` → `["Gate Verification"]`; `--jq '.required_status_checks.strict'` → `true`.
- Labels present: `gh label list --repo wgayton/agentic-workflow-tool --json name --jq '.[].name'` contains
  `agent-task`, `pipeline-bug`, `red-phase`, `infrastructure`, `critical`, `priority:P0`, `priority:P1`, `priority:P2`, `chore`.
- Projects v2 board `Agentic Workflow Tool` has fields: `gh api graphql ... fields` contains
  `Pipeline Phase`, `Gate Status`, `Retry Count`, `Worktree Branch`, `Status`.
- Every open issue is a board item: count of open issues == count of board items with content:
  `gh issue list --repo ... --state open --json number --jq length` == items with non-null content on the board.
**Depends on:** nothing (already partially done — re-verify after any change).

### A10. Fresh clone + reproducibility — *INFRA-10*
**Acceptance criteria**
- `git clone https://github.com/wgayton/agentic-workflow-tool.git /tmp/fresh && cd /tmp/fresh`
- `ruff check src/ tests/` → exit 0; `mypy src/` → exit 0; `pytest tests/gates/ -q` → exit 0 (GREEN).
- `python -m src.pipeline.run_pipeline --help` → exit 0 (CLI imports clean).
- No stale artifacts in the clone: `git status --porcelain` → empty.
**Depends on:** INFRA-5, INFRA-9.

---

## Phase B — Pipeline code completion

### B1. Red-phase gate authoring + non-vacuous pre-flight RED — *CODE-1* (issue #13)
**Acceptance criteria**
- `compile_task_artifacts` writes `tests/gates/test_<task_id>.py` (not only `specs/<task_id>/…`):
  after `python -m src.pipeline.run_pipeline --plan-only --query "smoke"`, for every task node
  `test -f "tests/gates/test_${task_id//-/_}.py"` → true.
- Every contract entry maps to an assertion (unit test over generated file):
  `pytest tests/pipeline/test_gate_authoring.py` → exit 0, covering: each `numerical_tolerances`
  key appears in the generated test, each `dataframe_contracts` column is validated, `required_symbols`
  and `forbidden_imports` are asserted, `max_runtime_seconds` is enforced.
- Non-vacuity pre-flight: `pytest tests/pipeline/test_preflight_red.py` → exit 0 and it asserts
  that `WorktreeDispatcher.verify_red_phase` **rejects** RED-by-accident: exit code 5 (no tests
  collected), exit code 127 (script missing), and ruff/mypy-only failures must raise
  `RedPhaseViolation` (not "RED OK").
- Correct-RED accepted: against an unimplemented target, pre-flight passes only when the failing
  assertion names the missing module/symbol (test asserts on the captured reason string).
- `PIPELINE_PHASE=GATE_AUTHORING` wiring: dispatcher/`scripts/sandbox/run_worktree_sandbox.sh`
  export the phase; test asserts phase name reaches the plugin layer.
**Depends on:** INFRA-5, INFRA-7. **Blocks:** C-phase, E2E-1, E2E-2.

### B2. gate-guard registration + phase vocabulary — *CODE-2* (issue #14)
**Acceptance criteria**
- `opencode.json` registers the plugin (A6 checks) and phase constants are a single set:
  `git grep -nE '"?(GATE_AUTHORING|IMPLEMENTATION|VERIFY|gate_authoring|implement|verify)"?' -- src .opencode scripts/.github` →
  all occurrences belong to the documented mapping table in `AGENTS.md`/docs (no stray `Phase` values).
- Unit tests (`tests/pipeline/test_gate_guard.py`, using the plugin compiled by `tsc` via `node`):
  - write to `tests/gates/x.py` in `IMPLEMENTATION` → rejected, message contains the path and phase;
  - write to `src/x.py` in `GATE_AUTHORING` → rejected;
  - write to `src/x.py` in `IMPLEMENTATION` → allowed;
  - mutating bash (`sed -i 's/a/b/' tests/gates/x.py`) in `IMPLEMENTATION` → rejected.
- Each test above runs via an explicit `node dist/...` or documented harness command that exits 0/1 accordingly.
**Depends on:** INFRA-6. **Blocks:** E2E-2.

### B3. Forbidden-import AST hardening — *CODE-3* (issue #15)
**Acceptance criteria**
- `pytest tests/gates/test_scientific_gates.py tests/pipeline/test_forbidden_imports.py` → exit 0,
  where the new parametrized test asserts **each** of these is *rejected*:
  `import subprocess` · `import os` + `os.system(...)` · `from os import system` · `import urllib.request` ·
  `import urllib.parse` · `from urllib import request` · `import socket` · `import http.client` ·
  `import httpx` · `import requests` · `__import__("subprocess")` · `importlib.import_module("socket")` ·
  `eval("...")` · `exec("...")` · `compile("...", "<s>", "exec")` · `os.popen` · `os.execv`.
- And a compliant module (numpy/pandas/typing/math only) still passes.
- `specs/gate_contract.json` `forbidden_imports` updated to module families, shared by pipeline + test
  (`python -c "import json;print(json.load(open('specs/gate_contract.json'))['forbidden_imports'])"` →
  contains `subprocess`, `urllib`, `socket`, `http`, `requests`, `httpx`, `os`, `importlib`, `__import__`).
**Depends on:** CODE-1 (gate authoring emits these tests). **Blocks:** E2E-1, E2E-2.

### B4. Worktree artifact ordering + immutability semantics — *CODE-4* (issue #16)
**Acceptance criteria**
- Ordering unit/integration test: generate artifacts in repo worktree, then `prepare_worktree`, then
  assert contract/spec/gate-test exist **inside** the new worktree (`tests/pipeline/test_dispatch_order.py` → exit 0).
- Immutability equivalence: same input tree yields identical change-set from
  `assert_gates_unmodified` and CI's `git diff --name-only main...HEAD -- tests/gates specs`
  (unit test compares both sets, including untracked-new-file case) → exit 0.
- Preconditions guarded: `prepare_worktree` fails fast (non-zero, clear error) when
  `git user.email` unset or `origin` missing; test asserts error type/message.
- `git worktree add` path is the only worktree creation path (`git grep -n 'worktree add' -- src` → single source).
**Depends on:** CODE-1. **Blocks:** E2E-1, E2E-2.

### B5. Real research synthesis + Hindsight recall/retain — *CODE-5* (issue #17)
**Acceptance criteria**
- `src/pipeline/research_node.py` contains **no** hard-coded citation (`git grep -n 'arxiv:2401.00001' -- src` → empty).
- Unit tests: valid brief (citations resolvable) validates; brief with unknown `citation_id` fails
  (`pytest tests/pipeline/test_research_node.py` → exit 0).
- Integration **[LAB]**: `run_research_synthesis(query=..., output_path=...)` calls the real
  research path (LLM/Open Deep Research) and every equation's `citation_id` exists in `citations`;
  output `research_brief.json` validates against `schemas.ResearchBrief` (`exit 0`).
- Negative-control test: fabricated/synthetic source injected into the brief → validation error
  (fail-closed), not silent success.
**Depends on:** B6 (Hindsight backend for recall/retain). **Blocks:** E2E-1.

### B6. Hindsight as the real memory backend — *CODE-6* (issue #18)
**Acceptance criteria**
- `record_negative_constraint` posts to Hindsight (or a documented queue) with retry+error propagation;
  unit test with a mocked HTTP server (`pytest tests/pipeline/test_hindsight_client.py` → exit 0),
  asserting 2xx recorded and 5xx raises/queues (no silent loss).
- Round-trip **[LAB]**: record a `negative_constraint` for `task-01-solver`, restart the relay/service,
  recall it via `recall(...)` → the entry is returned; JSONL fallback only used on backend failure.
- Endpoint/secret names uniform across `k8s/hindsight.yaml`, `container/sandbox-pod.yaml`,
  `docs/INSTALL_GUIDE.md`, code defaults (A3/A4 checks re-run → still pass).
- Artifact path is not protected: `git grep -n 'hindsight_negative_constraints' -- src` → path under `reports/` only.
**Depends on:** INFRA-4, INFRA-8. **Blocks:** CODE-5, E2E-1, E2E-2.

### B7. sandbox-pod MCP topology + security context — *CODE-7* (issue #19)
**Acceptance criteria**
- `container/sandbox-pod.yaml`: either a real MCP server command in `mcp-sidecar`, or the ports/proxy
  config removed — grep check: `grep -c 'sleep infinity' container/sandbox-pod.yaml` → `0`.
- No unresolved proxy: every `HTTP_PROXY`/`HTTPS_PROXY` value has a matching listener/egress
  definition in the same manifest (review + `kubectl apply --dry-run=server -f container/sandbox-pod.yaml` → exit 0).
- `podman play kube container/sandbox-pod.yaml` → pod starts, `kubectl get pod sci-agent-sandbox -o jsonpath='{.status.phase}'` → `Running` **[LAB]**.
- Non-root: image `Config.User` non-empty (A5) and pod `runAsNonRoot` consistent →
  `kubectl apply --dry-run=server` → exit 0 (no admission rejection).
- Secret leakage check: agent-runner container has **no** `valueFrom.secretKeyRef` env
  (`python -c` parse of the YAML → `[]` for `agent-runner` secretKeyRefs).
**Depends on:** INFRA-5, INFRA-4. **Blocks:** E2E-2 (pod path).

### B8. Repo hygiene — *CODE-8* (issue #20)
**Acceptance criteria**
- `git ls-files src/pipeline | grep -E '\.docx$|\.md$'` → empty (both stray files gone).
- `git ls-files | grep -c 'failure_diagnostician.py$'` → `1`.
- `.gitignore` covers `reports/`, `__pycache__/`, `worktrees/`, `.venv/`:
  `mkdir -p reports/__scratch__ && touch reports/x reports/__pycache__/x && git status --porcelain | grep -E 'reports/|__pycache__'` → empty.
**Depends on:** nothing. **Blocks:** D-phase (clean CI diffs).

---

## Phase C — Gates & contracts (red-phase authoring of every task)

### C1. `task-01-solver` gate suite (current task) — *GATE-1*
**Acceptance criteria**
- `ruff check src/ tests/ && mypy src/` → exit 0.
- `pytest tests/gates/test_scientific_gates.py -v` → exit 0; junit: `pytest ... --junitxml=reports/task-01-solver.xml` → file exists, `tests=4 failures=0`.
- Contract conformance replay: every field of `specs/gate_contract.json` (`INV-001` rtol/atol, dtypes,
  `forbid_nan/inf`, `max_runtime_seconds`) individually enforced by the suite (asserted in B3's coverage test).
- Determinism: run twice → identical results.
**Depends on:** INFRA-10. (Status: GREEN on main at planning time — re-verify after each merge.)

### C2. `task-data-schema` red-phase gates — *GATE-2* (issue #2)
**Acceptance criteria**
- `specs/task-data-schema/spec.md` + `gate_contract.json` exist and validate against `gate_compiler` output.
- `tests/gates/test_task_data_schema.py` exists; `pytest tests/gates/test_task_data_schema.py` exits **1**
  with output naming the missing implementation (correct RED); empty-dir/5 or missing-file/127 rejected by CODE-1's pre-flight.
- Implementation lands in `src/` → same command exits 0 (GREEN); junit `failures=0`.
**Depends on:** CODE-1, CODE-3. **Blocks:** E2E-1.

### C3. `task-core-solver` red-phase gates — *GATE-3* (issue #3)
Same acceptance criteria pattern as C2 for `task-core-solver` / `tests/gates/test_task_core_solver.py`.
**Depends on:** CODE-1, CODE-3, C2 (DAG dependency in `workflow.yaml`).

---

## Phase D — Verification & CI

### D1. Local gate runner — *CI-1*
**Acceptance criteria**
- `bash -n scripts/gates/verify_task.sh` → exit 0; `test -x` → true.
- `scripts/gates/verify_task.sh task-01-solver` → exit 0; `reports/task-01-solver.xml` written with `failures=0`.
- Negative control: with a deliberately broken `src/models/ode_stepper.py` (in a scratch copy),
  `scripts/gates/verify_task.sh task-01-solver` → exit non-zero with the violated assertion named.
**Depends on:** GATE-1, INFRA-7.

### D2. GitHub Actions `gate-verify.yml` — *CI-2*
**Acceptance criteria**
- Open a PR from `test/ci-negative` that changes only `src/models/ode_stepper.py` to break INV-001 →
  workflow `Gate Verification` runs (green tick or red x recorded), and on failure the job is red and
  the "Verify gate immutability" step passes (only `src/` changed).
- PR touching `tests/gates/` → `Gate Verification` fails at the immutability step with the protected paths named.
- PR fixing the break → `Gate Verification` green, and merge is permitted by branch protection
  (`gh api .../branches/main/protection` unchanged, `contexts == ["Gate Verification"]`).
**Depends on:** GATE-1, INFRA-9, CODE-8.

### D3. One-shot dispatch workflow — *CI-3*
**Acceptance criteria**
- `gh workflow run task-dispatch.yml -f task_id=task-01-solver` → run completes; failing task →
  linked Issue updated with the failure comment (assert comment text + attempt counter); passing task →
  comment reports GREEN.
**Depends on:** D1, B6, CI-2.

---

## Phase E — End-to-end

### E1. Plan-only pipeline run — *E2E-1* (issue #22)
**Acceptance criteria**
- `python -m src.pipeline.run_pipeline --plan-only --query "…"` → exit 0.
- Artifacts validate: `research_brief.json` (`schemas.ResearchBrief`), `workflow.yaml`
  (`WorkflowDAG`, acyclic), per-task `specs/<task_id>/{spec.md,gate_contract.json}` + `tests/gates/test_<task_id>.py`
  (validation script asserts all parse + cross-reference: contract `test_file` points at the generated file).
- Offline: run with `HTTPS_PROXY=http://127.0.0.1:1` (or network namespace) → still succeeds
  (no network dependencies in plan-only path).
**Depends on:** CODE-1, CODE-5, CODE-6.

### E2. Full dispatch loop with failure/retry — *E2E-2* (issue #23)
**Acceptance criteria**
- `python -m src.pipeline.run_pipeline --query "…" --max-retries 3` (or per-task dispatch) →
  RED pre-flight passes for the right reason; implementation agent runs in the Podman worktree
  (`PIPELINE_PHASE=IMPLEMENTATION`); verification runs `--network=none`; gates GREEN.
- Gate immutability: `assert_gates_unmodified` + CI immutability check both pass on the PR.
- Failure path: inject one broken attempt → `FailureDiagnosis` category correct, `negative_constraint`
  recorded in Hindsight (B6 round-trip), PR comment with `Attempt 1/3`; second attempt passes;
  exhausting 3 attempts applies `gate:needs-human` and halts downstream DAG nodes (unit test + one live run).
- PR opened (`gh pr create`), `Gate Verification` green, merged into `main`; worktree preserved path recorded.
**Depends on:** E1, B2, B3, B4, B6, B7, CI-1..CI-3.

---

## Phase F — Operational completion

### F1. Tracker + docs sync — *DOC-1* (issue #21)
**Acceptance criteria**
- `05_Pipeline_Task_Tracker.xlsx` reflects real status (Task 1.1 infra done; task-01-solver GREEN) —
  verified by reading the sheet programmatically (`gate Status` columns updated, Summary COUNTIF matches).
- Legacy agent docs (`AGENTS01.md`/`AGENTS02.md`) deleted 2026-11-29 in the repo cleanup;
  `AGENTS.md` is the single source of truth, cross-linked; `docs/06` (this file) linked from
  `README.md` and `docs/`.
- `docs/INSTALL_GUIDE.md` updated with the exact INFRA-1..INFRA-10 commands and observed outputs.
- All open board items reflect reality (Pipeline Phase / Gate Status match issue state).

### F2. Repeatable onboarding proof — *DOC-2*
**Acceptance criteria**
- From a clean machine, following `docs/INSTALL_GUIDE.md` only, a new agent completes INFRA-1..INFRA-10
  and E1 without verbal help **[LAB]** (peer-verified; record date + machine).
- `docs/06` is updated with any deviation discovered during that run.

---

## Phase G — Team orchestration & project management

The pipeline verifies scientific code deterministically; what is still missing to orchestrate a
*team* of coding agents across a multi-task project is: real task decomposition (G1, implemented),
role-specialised agents (G2), concurrent dispatch with a merge order and a resumable run ledger
(G3), idempotent GitHub/Projects v2 management with human escalation (G4), and executable research
tolerances in generated gates (G5).

### G1. Research brief → N-task decomposition

**Acceptance criteria**

- Task count matches the brief: for the two-step `queue-brief-001` brief (one dataset schema, two
  methodology steps) the DAG has **4** tasks (data + 2 steps + integrate):
  `python -m src.pipeline.run_pipeline --query "x" --plan-only --brief-json <brief>` then
  `python -c "import yaml;d=yaml.safe_load(open('workflow.yaml'));print(len(d['tasks']))"` → `4`.
- No research output dropped — every `methodology_step[i]`, `equations[].symbol` and
  `dataset_schemas[].dataset_name` appears in some task's `derived_from`:
  `pytest tests/pipeline/test_task_decomposer.py -q` → exit 0 (`test_every_methodology_step_becomes_a_task`,
  `test_every_equation_is_claimed_by_a_task`, `test_every_dataset_schema_becomes_a_task`).
- Deterministic: decomposing the same brief twice yields an identical DAG
  (`test_decomposition_is_deterministic`).
- Disjoint ownership, enforced by schema: two tasks claiming one file are rejected
  (`test_ownership_is_disjoint_and_enforced`).
- Contracts scoped to owned research output: a task's `gate_contract.json` carries only the
  equations it implements and the datasets it consumes; hand-authored nodes inherit the full brief
  (`test_decomposed_contracts_are_scoped_to_owned_research_output`,
  `test_hand_authored_tasks_inherit_the_full_brief_contract`).
- Generated gates are RED **for the right reason** before implementation (missing module, not an
  empty contract): `test_decomposed_gate_suite_is_correctly_red_before_implementation` and
  `test_generated_gate_for_a_task_without_equations_is_not_self_defeating`.
- Per-task verification: verify mode runs the dispatched task's own gate file, never the whole
  `tests/gates/` directory (sibling tasks are legitimately still RED):
  `pytest tests/pipeline/test_sandbox_verify_target.py -q` → exit 0.
- Whole-repo gate: `ruff check src/ tests/ && mypy src/ && pytest tests/ -q` → clean, all green
  (**CI-enforced**).

### G2–G5. Remaining orchestration slices

**Deferred to a later phase (2026-11-29) — do not start without a decision to do so:** parallel
dispatch and the automation half of GitHub Projects v2 sync. Implementer/reviewer agent roles were
implemented the same day (see G2 below); see `docs/08` §10 for the built-vs-deferred split of each.

#### G2. Implementer and reviewer agent roles — implemented 2026-11-29

**Acceptance criteria**

- Roles are data, not prose: `src/pipeline/roles.py` declares exactly the roles the graph invokes
  (`implementer`, `reviewer`), each with a pipeline phase, sandbox mode, prompt template, handoff
  reads/writes and a read-only flag. `pytest tests/pipeline/test_roles.py -q` → exit 0.
- Role prompts reference only known placeholders; an unknown placeholder fails closed at
  catalog-validation time (`test_unknown_placeholder_is_rejected`).
- **Reviewer independence is enforced, not requested:** the reviewer runs as a separate invocation
  under `PIPELINE_PHASE=VERIFY` with the worktree mounted read-only
  (`tests/pipeline/test_sandbox_verify_target.py::test_review_mode_mounts_the_workspace_read_only_and_has_no_network`),
  and the `gate-guard` plugin rejects *every* write during `VERIFY`
  (`bun test tests/plugins` → 7 pass, run in CI).
- **Fail closed:** a green gate run without an approving reviewer is not a pass, and reviewer output
  that is not a valid verdict becomes `request_changes` with a blocker finding
  (`test_unusable_reviewer_output_fails_closed`, `test_parse_review_verdict_fails_closed_on_garbage`,
  `test_delegation_never_reports_a_pass_without_a_review`).
- Both failure sources share one retry budget: gate failures and reviewer rejections each consume an
  attempt, `gate:needs-human` at exhaustion
  (`test_gate_failure_exhausting_the_budget_needs_human`,
  `test_reviewer_rejection_exhausting_the_budget_needs_human`).
- Gate tampering ends the task immediately with no retry
  (`test_gate_tampering_ends_the_task_without_retrying`).
- Handoff artifacts live under `reports/handoffs/<task_id>/`; writing one into `specs/**` or
  `tests/**` is rejected, including via absolute paths (`test_handoffs_never_land_in_protected_paths`).
- The policy is a typed state machine, tested end to end with a fake dispatcher and no Podman/LLM:
  `pytest tests/pipeline/test_delegation.py -q` → exit 0.
- CLI: `python -m src.pipeline.run_pipeline --help` lists `--delegate-roles`.

#### G3–G5. Remaining slices

| Slice | What it delivers | Gap it closes | Status |
|---|---|---|---|
| Parallel dispatch | Concurrent execution of the ready set, explicit merge ordering, persistent run ledger (`reports/runs/<run_id>.json`) with resume | serial execution; no run state | **Deferred** |
| GitHub Projects v2 automation | Automated (event-driven) board projection, label/field state machine, automatic `gate:needs-human` escalation after N attempts | manual board sync; duplicate issues on re-run | **Partly superseded by `docs/08` Phase D** — the projection adapter, `gh`-backed client and field management exist and are tested, but nothing invokes them at runtime (`POST /sweeps/github` is a placeholder). The **wiring/automation** is **Deferred**; the duplicate-issue and escalation halves remain open. |
| Executable research tolerances | Generated gates assert the tolerances from `numerical_tolerances` as real assertions | generated gates were structural only | **Implemented 2026-11-29** — see G5 |

#### G5. Executable research tolerances — implemented 2026-11-29

A tolerance used to reach the generated gate as a *comment* (`assert hasattr(module, "__doc__")`),
so nothing checked the physics. `schemas.NumericalInvariant` now lets an equation declare its
tolerance in a small typed vocabulary, and `gate_authoring` renders a real assertion for each kind:
`approximates` (result ≈ expected within `rtol`/`atol`), `conserves_total` (`sum(result) ==
sum(args[0])`), `conserves_row_totals` (every returned row has the same total), `all_finite`,
`all_non_negative`. Each declares an `entry_point` symbol and literal `args` — arguments are JSON
literals only, never code.

**Acceptance criteria**

- Every kind generates a compiling `test_invariant_<SYMBOL>_<kind>` in the gate module:
  `test_generated_module_is_valid_python_for_every_kind`.
- The generated suite is **RED for the right reason** before implementation (`Red-phase gate failure`),
  **GREEN** against a correct implementation, and **RED again** against a wrong one — so it is neither
  vacuous nor self-defeating: `test_generated_suite_is_red_before_implementation`,
  `test_generated_suite_is_green_with_a_correct_implementation`,
  `test_generated_suite_is_red_against_a_wrong_implementation`,
  `test_approximates_passes_with_the_expected_value`.
- A declared invariant with no generated test is rejected as unmapped:
  `test_verify_mapping_flags_a_missing_invariant_test`.
- The invariant survives the whole trip brief → `gate_contract.json` → generated gate:
  `test_contract_and_gate_carry_the_invariant_end_to_end`, and the research prompt now teaches the
  vocabulary (`research_node._LLM_SYSTEM_PROMPT`).
- A free-text tolerance (no declared invariant) still renders the importability check and is marked
  as documentation-only in the generated file: `test_free_text_tolerance_documents_but_does_not_assert`.
- Generated gates stay ruff-clean, because they land in `tests/`:
  `test_repo_generated_gates_stay_ruff_clean` (this caught the generator emitting `getattr` with a
  constant).
- `pytest tests/pipeline/test_executable_invariants.py -q` → 14 pass; whole suite
  `ruff check src/ tests/ && mypy src/ && pytest tests/ -q` green (**CI-enforced**).

**Known limit.** The generator cannot invent a check for a tolerance nobody expressed in the typed
vocabulary: when a brief declares only free text, the gate documents it and checks importability only.
Declaring executability is a research/spec decision, exactly like symbol names.

## Dependency graph (summary)

```
INFRA-1 ─┬─ INFRA-2 ── INFRA-5 ── INFRA-7 ── CODE-1 ─┬─ GATE-2 ── GATE-3 ─┐
          │                 │                        │                     │
          │                 └─ INFRA-8 ── CODE-6 ────┼─ CODE-5 ── E2E-1 ────┼─ E2E-2
          │                                          │                     │
          └─ INFRA-3 ── INFRA-4 ── CODE-7 ───────────┘                     │
                                                                          │
INFRA-9, INFRA-10 ── GATE-1 ── CI-1 ── CI-2 ── CI-3 ───────────────────────┘
INFRA-6 ── CODE-2 ────────────────────────────────────────────────────────┘
CODE-3 (gate test generator) ── GATE-2/GATE-3 ── E2E-1/E2E-2
CODE-8 ── CI-2 ; DOC-1/DOC-2 last
```

## Tracking

Every task above maps to the GitHub epic **#12** and its sub-issues (#13–#23) plus the tracked
infrastructure items; when a task's acceptance criteria pass, update the issue, the board
(Gate Status, Retry Count, Worktree Branch), and `05_Pipeline_Task_Tracker.xlsx` in the same PR.