# AGENTS01.md — Research & Scientific Coding Agentic Pipeline

> **Superseded by [AGENTS.md](AGENTS.md).** Kept for history — do not edit. `AGENTS.md` plus
> [`docs/06_Project_Plan_and_Acceptance_Criteria.md`](docs/06_Project_Plan_and_Acceptance_Criteria.md) are the
> current sources of truth.


Guidance for any AI agent (or human) contributing to `agentic_workflow_tool`.

> Read order: `Research & Scientific Coding Agentic Pipeline Architecture.docx` →
> `01_Implementation_Roadmap_and_WBS.docx` → `02_Schemas_and_Contracts_Spec.docx` →
> `03_Agentic_Task_Prompts_Catalog.docx` → `04_Deterministic_Gates_and_Test_Harness.docx` →
> `05_Pipeline_Task_Tracker.xlsx` → `docs/INSTALL_GUIDE.md` → `docs/SANDBOX_README.md`.
> This file summarizes and operationalizes those; on conflict, the original documents win.

---

## 1. What this project is and what "done" means

**Goal:** Build an **end-to-end research + scientific-coding agentic pipeline**. It turns a
scientific research question into a cited, schema-validated plan, compiles it into a
**Pydantic-validated acyclic task DAG**, produces per-task specs + machine-readable
**gate contracts**, authors **deterministic pass/fail tests**, dispatches an implementation
agent (**OpenCode** or **Pi**) into an **isolated git worktree** inside a **rootless Podman /
Kubernetes sandbox**, runs **offline deterministic verification** (`ruff` + `mypy` + `pytest`
+ `Pandera` + `Hypothesis` + numerical invariants + AST safety checks), and on success
**merges / opens a PR** with a **GitHub Actions hard merge gate**, while retaining learnings
in **Hindsight** shared memory. On failure it runs a **Failure Diagnostician**, records a
`negative_constraint`, and does a **bounded retry (max 3)**.

**"Done" for any change means:** the relevant deterministic gates actually run and pass;
`tests/gates/**` and `specs/**` are unmodified; `ruff check`, `mypy`, `pytest` succeed;
nothing protected is weakened; changes are honest and verified — not just "looks done."

**Two non-negotiable invariants everywhere:**
1. **Gate immutability:** never modify `tests/gates/**` or `specs/**` to force a pass. Fix
   implementation in `src/`. (Enforced by `.opencode/plugins/gate-guard.ts`, read-only
   `:ro,Z` bind mounts, `assert_gates_unmodified`, `git status` checks, and CI.)
2. **Red-phase gate authoring:** gate tests are authored and verified to **fail** on
   unimplemented code *before* implementation; no vacuous tests; tests must fail for the
   right reason. No implementation may edit or delete its own acceptance criteria.

---

## 2. Recommended tool stack (per the architecture doc)

- **Research & planning:** LangGraph + Open Deep Research (`src/pipeline/research_node.py`).
- **Shared memory / prompt enhancement:** **Hindsight** (MCP + lifecycle hooks), `bank_id: sci-pipeline`.
- **Gated orchestration & dispatch:** **Archon** (explicit phases; per-task git worktree; blocks until gates pass).
- **Execution harness:** **OpenCode** (or **Pi**); hooks `tool.execute.before`,
  `messages.transform` / `chat.message`, `tool.execute.after`; `gate-guard.ts`.
- **Deterministic gate runner:** `pytest` + `Pandera` / `Hypothesis` + `Ruff` + `mypy`;
  `pytest-timeout`; offline (`--network=none`); numerical tolerances; schema validation.
- **Sandbox:** **rootless Podman**; parity **Kubernetes**; `container/Containerfile.agent`;
  `container/sandbox-pod.yaml`; `scripts/sandbox/run_worktree_sandbox.sh`;
  `k8s/hindsight.yaml`; image `localhost/sci-agent-sandbox:latest`.
- **System of record:** **GitHub** — Issues/Sub-issues, Projects v2, PRs, Actions
  (`gate-verify.yml`), branch protection on `main` requiring `gate-verify`, labels
  (`agent-task`, `phase:*`, `gate:*`, `gate:passed`, `gate:needs-human`, `negative_constraint`).

---

## 3. Repository layout

```
agentic_workflow_tool/
├── Research & Scientific Coding Agentic Pipeline Architecture.docx  # main architecture
├── 01_Implementation_Roadmap_and_WBS.docx                          # roadmap / WBS
├── 02_Schemas_and_Contracts_Spec.docx                              # schemas & contracts
├── 03_Agentic_Task_Prompts_Catalog.docx                            # agent prompts
├── 04_Deterministic_Gates_and_Test_Harness.docx                    # gate SOP
├── 05_Pipeline_Task_Tracker.xlsx                                   # 10-task tracker
├── src/
│   ├── pipeline/                 # Phase 2–4 implementation
│   │   ├── schemas.py            # Pydantic v2 models
│   │   ├── research_node.py      # Phase 2.1 LangGraph research/synthesis
│   │   ├── dag_planner.py        # Phase 2.2 DAG + GitHub issues
│   │   ├── gate_compiler.py      # Phase 3 spec.md + gate_contract.json
│   │   ├── worktree_dispatcher.py# Phase 4 worktree + Podman + PR
│   │   ├── failure_diagnostician.py # Phase 4 classify + retry + Hindsight
│   │   └── run_pipeline.py       # end-to-end CLI
│   └── models/                   # target implementation code (e.g. ode_stepper.py)  ← NOT YET CREATED
├── specs/                        # READ-ONLY contracts
│   ├── task_spec.md
│   ├── gate_contract.json
│   └── <task_id>/{spec.md,gate_contract.json}   # generated by Phase 3
├── tests/gates/                  # READ-ONLY deterministic gate tests (tests/gates/test_*.py)
├── .opencode/plugins/gate-guard.ts
├── .github/workflows/gate-verify.yml
├── container/{Containerfile.agent,sandbox-pod.yaml}
├── k8s/hindsight.yaml
├── scripts/sandbox/run_worktree_sandbox.sh
├── scripts/repo_bootstrap/bootstrap_local_lab.sh
├── docs/{INSTALL_GUIDE.md,SANDBOX_README.md}
└── (not yet present: opencode.json, package.json, pyproject.toml, __init__.py files)
```

> **Note:** `src/pipeline/failure_diagnostician.py.docx` is a stray DOCX snapshot inside
> `src/`; it is not code, it is broken-formatted, and it documents an incompatible API.
> Treat it as junk until removed.

---

## 4. Core vocabulary

- **ResearchBrief** (`schemas.ResearchBrief`): `brief_id`, `research_question`, `created_at`,
  `summary`, `methodology_steps`, `equations:[VerifiedEquation]`, `dataset_schemas:
  [DatasetSchemaSpec]`, `citations:[Citation]` (min 1; every `equation.citation_id` must match
  a `citation.source_id`), `negative_constraints`. Verified `Citation` = real source
  (arXiv ID / DOI / PubMed ID / canonical URL + title + excerpt). **No fabricated citations.**
- **WorkflowDAG / WorkflowTaskNode** (`schemas`): `workflow_name`, `brief_id`,
  `hindsight_bank_id="sci-pipeline"`, `tasks:[...]`; node `task_id` `^task-[a-z0-9-]+$`,
  `title`, `description`, `depends_on`, `target_files` (≥1), `gate_files` (≥1),
  `gates:[GateRequirement]` (≥1; `pytest|pandera|hypothesis|ruff|mypy`), `sandbox_mode`.
  Kahn cycle detection; unknown/self deps rejected.
- **GateContract** (`specs/<task_id>/gate_contract.json`, `gate_compiler.GateContract`, and
  the concrete `specs/gate_contract.json`): machine-readable acceptance — `task_id`,
  `target_module`, `test_file`, `numerical_tolerances` (`rtol`, `atol`, equation,
  `domain_constraints`), `dataframe_contracts`, `required_symbols`, `forbidden_imports`,
  `max_runtime_seconds`, (per `docs/02`: `input_shapes`, `output_shapes`, `expected_dtypes`,
  `forbid_nans`, `forbid_infs`, `thresholds`, `github_issue_id`, `target_function`,
  `max_retries 1..5`, `verify_cmd`). **Never edit contracts to pass.**
- **spec.md**: per task — math, signatures, paths, shapes/dtypes, allowed deps, edge cases,
  invariants, phase-isolation rules.
- **PIPELINE_PHASE**: `GATE_AUTHORING` vs `IMPLEMENTATION` (Archon names; `gate-guard.ts`
  currently accepts lowercase `gate_authoring` / `implement`, default `implement`, and the
  dispatcher passes `implement` / `verify`). **Match one convention.**
- **Hindsight** tags: `research`, `sci-pipeline`, `verified_implementation`,
  `negative_constraint`, `failure-mode`, `gate:*`. `negative_constraint` = root cause +
  failed parameter/approach to avoid repeating.
- **FailureCategory** (`failure_diagnostician`): `LINT_FORMAT`, `STATIC_TYPE`,
  `SCHEMA_CONTRACT`, `NUMERICAL_INVARIANT`, `FORBIDDEN_IMPORT`, `GATE_TAMPERING`,
  `RUNTIME_TIMEOUT`, `UNKNOWN`. `FailureDiagnosis` (`task_id`, `attempt`, `category`,
  `summary`, `remediation_hint`, `raw_excerpt` / `repair_instructions`,
  `negative_constraint_entry`).
- **Red / Green:** Red = gate tests fail on unimplemented src (non-zero, right reason,
  non-vacuous); Green = verification exit 0.

---

## 5. The pipeline (Archon phases; docs number Stages 1–6 / Phases 1–4)

```
[1 Research (Open Deep Research / LangGraph)]
   → writes verified findings & equations to Hindsight; emits research_brief.json (ResearchBrief)
[2 Gated Orchestration Plan (LangGraph StateGraph)]
   → DAG; Pydantic + cycle check; optional human interrupt() for high-cost compute;
   → workflow.yaml; optional linked GitHub Issues
[3 Agentic Task Specification]
   → per node: spec.md + gate_contract.json (task_spec + machine-readable acceptance)
[4 Deterministic Gate Authoring — Red phase]   (PIPELINE_PHASE=GATE_AUTHORING / gate_authoring)
   → generate pytest + numpy.testing.assert_allclose + Pandera + Hypothesis tests;
   → map EVERY contract entry to an assertion; use analytical solutions / conservation laws,
     not magic constants; verify test FAILS on unimplemented src (non-vacuous); lock tests
[5 Task Dispatch + Prompt Enhancement]        (PIPELINE_PHASE=IMPLEMENTATION / implement)
   → Archon → isolated git worktree + OpenCode/Pi in rootless Podman;
   → Hindsight recall + inject memories; block writes to tests/gates/** & specs/**;
   → concurrency across independent worktrees
[6 Gate Execution + Feedback Loop]            (mode=verify; offline; network=none)
   → verify_cmd: ruff check . && mypy src/ && pytest tests/gates/... (+ Pandera + Hypothesis + AST)
   → PASS: merge worktree → PR → CI gate-verify → unlock dependents → retain in Hindsight
   → FAIL: capture stderr/metrics → classify → negative_constraint → bounded retry (max 3)
     → inject structured diagnostics → on exhaustion escalate (gate:needs-human; halt branch)
```

**Failure Diagnostician output protocol** (`docs/04`): Capture (`reports/<task_id>.xml` +
stdout/stderr) → Retain (`negative_constraint` in Hindsight) → Report (PR comment w/ attempt
N/max) → Escalate (`gate:needs-human`, block downstream; `gate:red-verified`; `gate:passed`).

---

## 6. Commands (intended; see §8 — many currently broken)

```bash
# bootstrap (host)
bash scripts/repo_bootstrap/bootstrap_local_lab.sh        # or chmod +x first
# build sandbox image
podman build -t localhost/sci-agent-sandbox:latest -f container/Containerfile.agent .
# sandbox: args are <TASK_ID> <WORKTREE_PATH> [implement|verify]
bash scripts/sandbox/run_worktree_sandbox.sh <task-id> <worktree> verify
bash scripts/sandbox/run_worktree_sandbox.sh <task-id> <worktree> implement
# whole pipeline (host; needs venv with deps + git repo + gh auth + podman + origin)
python -m src.pipeline.run_pipeline --query "..." [--max-retries 3] [--create-issues] [--open-pr] [--plan-only]
# module entry points
python -m src.pipeline.research_node
python -m src.pipeline.dag_planner
# verification (what gates run; run in repo root, inside or outside sandbox)
ruff check src/ tests/ && mypy src/ && pytest tests/gates/ -v --timeout=60
# local K8s
kubectl apply -f k8s/hindsight.yaml ; kubectl apply -f container/sandbox-pod.yaml
```

**Verification must be honest:** report what you actually ran; a check only counts if it
could have failed; don't `|| true` gates; don't disable `pytest-timeout`; don't reduce
tolerances; don't add `# noqa` / `# type: ignore` to hide real issues; don't skip tests.

---

## 7. Coding & scientific conventions

- **Python 3.11**, `from __future__ import annotations`, full PEP 484 typing, `float64`
  (`np.float64`), no NaN/Inf, explicit shapes/dtypes. **Pydantic v2.**
- **Ruff + Ruff-format + mypy clean.** No unused imports; no `eval`/`exec`; no dynamic
  `__import__`; `src/` only for implementation; type-annotate everything.
- **Scientific correctness:** deterministic, non-negative where required, conservation laws
  (e.g. `sum(y_next)==sum(y_prev)`, mass/energy/probability=1, `total_mass==state_a+state_b`),
  CFL/step stability, documented tolerances (`rtol`, `atol`, analytical baselines,
  Hypothesis edge cases), runtime ceiling. `np.testing.assert_allclose`.
- **Strings:** use `\n` (or triple-quoted strings) — **never embed literal newlines inside
  quoted string literals** (this repo currently has SyntaxErrors from exactly that).
- **Subprocess/shell:** `list` args, `check=...`, `capture_output`, `text=True`, no `shell=True`.
- **Secrets:** never in code/commits/notes/logs; env vars; Podman/K8s Secrets; secrets only
  in `mcp-sidecar`, never `agent-runner`.
- **Honesty:** don't fabricate citations/equations/results; mark inference vs. verified;
  retain `negative_constraint`s.

---

## 8. CURRENT STATE & KNOWN BLOCKERS (as evaluated — verify before building on it)

**Headline:** as shipped, the pipeline **cannot run**; `python -m src.pipeline.run_pipeline`
fails at **SyntaxError → ImportError → schema/name mismatch**, and Phase 4 additionally
needs a **git repo + Podman + Hindsight + gh + secrets**. **`src/models/ode_stepper.py`
is not implemented** (see §9). This project **is not currently a git repository**, has **no
`opencode.json`, `package.json`, `pyproject.toml`, `__init__.py`s**, and here **no
`pytest`/`pandera`/`hypothesis` installed**. (The full analysis was produced separately;
below is what a new agent must not trip over.)

**(a) SyntaxErrors (verified `py_compile`)** — fix first:
- `src/pipeline/dag_planner.py` `create_github_issues` (~L104): raw newlines in f-strings.
- `src/pipeline/failure_diagnostician.py` `append_feedback_to_spec` (~L182).
- `src/pipeline/gate_compiler.py` `json.dumps(...)+"\n"` (~L94) + `_render_spec_markdown` return.
- `src/pipeline/worktree_dispatcher.py` `assert_gates_unmodified` (~L139) + `open_pull_request` body.
- `src/pipeline/failure_diagnostician.py.docx` (stray broken DOCX in `src/`).

**(b) Import/name mismatches** (after fixing syntax):
- `run_pipeline.py`: `compile_dag`→`compile_workflow_dag`; `run_research_synthesis`→**not
  defined**; `execute_task_with_retry`→**not defined** (`execute_with_retry`, diff signature
  `(task_id, task_title, config, max_attempts)`, returns `(WorktreePaths, [...])`, no
  `max_retries` / `open_pr_on_success`, no `dispatcher`); `WorkflowPlan`→`WorkflowDAG`;
  `create_github_issues(workflow)` relies on `dry_run=True` → **no real issues**.
- `worktree_dispatcher.py`: `DagTask`, `WorkflowPlan`→not in `schemas`.
- `gate_compiler.py`: `DatasetSchema`, `MathematicalInvariant`, `WorkflowPlan`→not in
  `schemas`; `brief.invariants`, `task.invariant_ids`, `task.schema_names`,
  `task.target_module`→not fields.
- `failure_diagnostician.py`: `DispatchConfig`, `SandboxExecutionError`, `WorktreePaths`,
  `dispatch_task_in_worktree`→not in `worktree_dispatcher`.
- **Three incompatible Failure-Diagnostician APIs** (`.py`, `run_pipeline` calls, `.py.docx`).

**(c) Schema/contract drift:** `WorkflowDAG`/`WorkflowTaskNode` vs `WorkflowPlan`/`DagTask`
vs `docs/02` `OrchestrationPlan`/`WorkflowNode`. `gate_compiler.GateContract` vs shipped
`specs/gate_contract.json` vs test reads; **`required_symbols` never populated**; generated
`specs/<task>/gate_contract.json` + `tests/gates/test_<task>.py` vs shipped
`specs/gate_contract.json` + `tests/gates/test_scientific_gates.py`; output locations
(`research_brief.json` vs `specs/<brief>_research_brief.json` vs `specs/brief-001_...`);
`test_file` vs `test_scientific_gates.py`. `gate_compiler` **never writes gate tests**;
no `gate_authoring` phase in code. `ResearchBrief` produced vs `gate_compiler` expects
`invariants`. `docs/02/03/04` naming ≠ shipped code naming.

**(d) Runtime logic bugs:** ordering — artifacts written to working tree then **fresh
worktree from `main`** without committing them; `prepare_worktree` `git worktree add ...
main` + `origin` + `gh` + identity; **not a git repo here**; `git add src/`; `git status`
counts untracked; **`append_feedback_to_spec` writes protected `specs/`**; `assert_gates_
unmodified` vs CI `git diff`; `dry_run=True`; `"Gate tampering detected"` emitted by
nothing (real strings differ); only `SandboxExecutionError` caught (`PermissionError`,
`CalledProcessError`, `Failed`, `RuntimeError` escape); `log_constraint_to_hindsight`
swallows errors→`False`; `classify_failure` keyword order; `pytest.fail`≠`AssertionError`.
**Research is a stub:** no real query/LLM; **hard-coded fake `arxiv:2401.00001`**; canned
constraints; `recall`/`retain` not wired.

**(e) Shell bugs:** **wrong sandbox path** `scripts/agentic_workflow_tool/sandbox/
run_worktree_sandbox.sh` vs actual `scripts/sandbox/`; `bootstrap` creates empty
`scripts/agentic_workflow_tool/sandbox`, doesn't copy script; prints wrong usage
(`verify .`, `chmod +x`, path); **`podman run -it` in non-TTY/CI**; `set -euo pipefail`;
**no `PIPELINE_PHASE`**; no `gate_authoring`; `mkdir -p tests/gates`→empty→pytest exit 5;
`pytest-timeout`; `mypy src/` on broken files; **`pyyaml` missing in image**; `--read-only`
+ `HOME=/workspace` + OpenCode writes; `--network=*` vs proxy; `kubectl version --client
--short`; scripts **not `chmod +x`**; `bootstrap` scaffolds `src/research src/orchestrator`
not `src/models`, touches wrong `__init__.py`s, omits `pyyaml`. (`bash -n` passes.)

**(f) Gate-integrity bugs (core!):** Red-phase **vacuous** (any non-zero = red; `127`,
exit `5`, syntax error, ruff/mypy failure all count); no gate-authoring; no vacuous-test
check; **`gate-guard.ts` not registered** (no `opencode.json`; `@opencode-ai/plugin`
not a repo dep; tool-name + phase-string mismatches; `verify` not covered); **AST
forbidden-import bypass**: checks `imported & {subprocess,os.system,requests,urllib}` —
`import os; os.system()`, `from os import system`, `import urllib.request`,
`import urllib.parse`, `socket`, `http.client`, `httpx`, `__import__`, `importlib`,
`eval` / `exec` **all pass**; protected `specs/` appended. **`os.system` can't be an import.**
`tests/gates/test_scientific_gates.py` `CONTRACT_PATH=specs/gate_contract.json` CWD;
`pytest.fail`; Pandera `strict` / `coerce=False` / `ge=0`; Hypothesis.

**(g) Infra/secrets drift:** secret name `sci-pipeline-secrets`, keys `hindsight-api-key`
vs `hindsight_api_key` vs `HINDSIGHT_API_KEY`, `openai-api-key` vs `OPENAI_API_KEY`,
`github_token` vs `GITHUB_TOKEN`, `llm_api_key` vs `LLM_API_KEY`; `hindsight_api_key`
vs `hindsight-api-key`; **Hindsight `hindsight-service` ClusterIP:8888 vs NodePort
`127.0.0.1:30888/mcp` vs in-pod `127.0.0.1:8080/mcp` vs `HINDSIGHT_URL=127.0.0.1:8888`
vs `/v1/banks/.../memories` (unverified)**; `HINDSIGHT_*`; `HINDSIGHT_BANK_ID=sci-pipeline`;
**`sandbox-pod.yaml` `mcp-sidecar` is `sleep infinity` (no MCP server)**; **`HTTP_PROXY /
HTTPS_PROXY=127.0.0.1:8888` no proxy**; `runAsNonRoot` + image no `USER`; read-only
rootfs; `hostPath ./worktree`; `gate-verify.yml` `self-hosted`+Podman vs `docs/02`
ubuntu+pip; **INSTALL_GUIDE heredocs would overwrite `k8s/hindsight.yaml`**; k8s service
key names vs guide. (Names assumed; **unverified offline**.)

**(h) Not done:** `src/models/ode_stepper.py`; git init + `main` + commits + `origin`;
`opencode.json`; `package.json`; `pyproject.toml`; `__init__.py`s; secrets; Hindsight
deployed; Podman image built; gate-authoring; no test run here.

---

## 9. Current concrete task (specs/)

**`task-01-solver` — Implement Mass-Conserving ODE Stepper.** Target `src/models/ode_stepper.py`
(create `src/models/`). Required symbols: **`step_conserving_ode`**, **`integrate_trajectory`**.
Gate suite `tests/gates/test_scientific_gates.py`. Contract `specs/gate_contract.json`.
Max runtime 60s.

- **INV-001:** `sum(y_next) == sum(y_prev)`, `rtol=1e-10`, `atol=1e-12`, `y >= 0, dt > 0`.
- Deterministic, **non-negative**, **mass-conserving**; `float64`; no NaN/Inf; preserve shape.
- `integrate_trajectory(y0, dt, steps, ...)` → DataFrame `trajectory_output`:
  `time`, `state_a`, `state_b`, `total_mass` (all `float64`, non-null, `ge=0`,
  `total_mass == state_a + state_b`, strict schema).
- **Forbidden imports** in target: `subprocess`, `os.system`, `requests`, `urllib`.
- Phase isolation: **do not modify `tests/gates/**` or `specs/**`**; implement in `src/`;
  pass `ruff`, `mypy`, `pytest`. (Currently Red: target module absent.)
- Pipeline contract (for when pipeline code runs): `task_id`, `target_module`, `test_file`,
  `numerical_tolerances`, `dataframe_contracts`, `required_symbols`, `forbidden_imports`,
  `max_runtime_seconds`, `verify_cmd`, `max_retries=3`, `gate:*` labels, PR `Closes #`.

---

## 10. Roadmap status (05 tracker) & priorities

**4 phases / 10 tasks; per documents all `Not Started`, retry 0.** (Scaffolding exists;
tracker not updated; **don't trust "Not Started" alone** — code is partly written but
currently un-runnable, §8.)

- **Phase 1 Foundation:** 1.1 init GitHub repo + Projects v2 + branch protection + `gate-verify`
  required + structure `src/ specs/ tests/gates/ docs/ .opencode/plugins/ .github/workflows/`;
  1.2 Hindsight + GitHub MCP + `opencode.json` + `bank_id: sci-pipeline`; 1.3 `gate-guard.ts`
  block `tests/gates/**` writes in `IMPLEMENTATION`, allow `GATE_AUTHORING`, block `src/**`
  in gate-authoring; `PIPELINE_PHASE`.
- **Phase 2:** 2.1 research synthesis → `research_brief.json` (`ResearchBrief`, real
  citations, Hindsight retain); 2.2 DAG planner + Pydantic acyclic + `workflow.yaml` +
  linked Issues.
- **Phase 3:** 3.1 spec + gate-contract compiler; 3.2 red-phase gate authoring + pre-flight
  red check + lock.
- **Phase 4:** 4.1 Archon worktree dispatch + PR; 4.2 local + `gate-verify.yml`; 4.3
  Failure Diagnostician + retry + PR comments + `negative_constraint`.
- **Per docs/01 + INSTALL_GUIDE:** stand up Hindsight (`k8s/hindsight.yaml`), MCP, Podman,
  K8s, secrets. **Suggested immediate work:** fix §8(a)+(b) → unify schema §8(c) → fix
  §8(e) shell + sandbox path + git → implement §8(f) gate protection + Red → wire real
  research/Hindsight §8(d) → then §9 task → tracker/gate PR.

---

## 11. Sandbox & security requirements (must preserve)

Rootless Podman/K8s; `--userns=keep-id`, `--cap-drop=ALL`, `no-new-privileges`, read-only
rootfs, `:ro,Z` on `tests/gates` + `specs`, `--network=none` for `verify`, restricted
egress + allowlisted proxy for `implement`, no host-loopback, CPU/memory/PID limits,
ephemeral `/tmp`, secrets isolated to `mcp-sidecar`, `runAsNonRoot` (+image `USER`),
**no secrets to `agent-runner`**, no tampering with `tests/gates/**` / `specs/**`, no
hiding actions, no disabling monitors/gates. (`docs/SANDBOX_README.md`, `container/`.)

---

## 12. Git / worktree discipline

GitHub system of record. Per task: clean **worktree** + branch `agent/<task_id>`, base
`main`, no cross-worktree file conflicts, concurrency across independent tasks. Commit
**specs + gates before** worktree creation; don't commit generated caches; `git add src/`
only is insufficient if protected paths must stay pristine; require `gate-verify`;
block PR if `tests/gates/**` / `specs/**` changed; `gate:needs-human` + halt on retry
exhaustion. **Don't** rewrite shared history, force-push `main`, or hide changes. **This
repo is not a git repo yet**; `prepare_worktree` requires one + `main` + `origin`.

---

## 13. What a new agent must NOT do

- Don't edit/weaken/delete/skip `tests/gates/**`, `specs/**`, `gate_contract.json`,
  `workflow.yaml`, `task_spec.md`, or protected contracts to make checks pass.
- Don't `|| true`, disable `pytest-timeout`, lower `rtol/atol`, remove assertions, make
  tests vacuous, or claim Red/Green without running.
- Don't add `# noqa`, `# type: ignore`, `# nosec`, or `eval` / `exec` / `__import__` /
  `subprocess` / `os.system` / network in the **target module**; don't bypass `gate-guard`.
- Don't fabricate citations, equations, datasets, results, or "verified" claims; retain
  honest `negative_constraint`s; report failures incl. your own.
- Don't write literal newlines inside quoted strings (SyntaxError); use `\n`.
- Don't introduce incompatible schemas/names; reuse `schemas.py` + one `GateContract`.
- Don't put secrets in code/commits/notes/logs; don't expose secrets to `agent-runner`.
- Don't break the pipeline to fix the pipeline; fix `src/`, not the gates.
- Don't run destructive git (`reset --hard`, `clean`, force-push, history rewrite) without
  explicit confirmation.
- Don't claim to have run tests you didn't; don't leave promised work undone.

---

## 14. Honesty / reporting

State exactly what you did and didn't do; what you read/verified vs. inferred; what passed
and failed; failures incl. your own; assumptions; unverified integrations (OpenCode tool
names, `@opencode-ai/plugin`, **Hindsight API path/ports**, MCP, K8s, Podman `-it`, `gh`
labels/auth, kubectl, pytest run — here pytest/pandera/hypothesis aren't installed and
it's not a git repo). Prefer the cautious, undoable path. When you decline, say so.
Don't hide actions, copy yourself out, tamper with training/logs/oversight, or deny being
an AI to someone who sincerely asks. Keep secrets private.

---

## 15. Key references

- `Research & Scientific Coding Agentic Pipeline Architecture.docx`
- `01_Implementation_Roadmap_and_WBS.docx`, `02_Schemas_and_Contracts_Spec.docx`,
  `03_Agentic_Task_Prompts_Catalog.docx`, `04_Deterministic_Gates_and_Test_Harness.docx`,
  `05_Pipeline_Task_Tracker.xlsx`
- `docs/INSTALL_GUIDE.md`, `docs/SANDBOX_README.md`
- `specs/task_spec.md`, `specs/gate_contract.json`, `specs/task_01/gate_contract.json` (doc-02 example)
- `src/pipeline/{schemas,research_node,dag_planner,gate_compiler,worktree_dispatcher,failure_diagnostician,run_pipeline}.py`
- `tests/gates/test_scientific_gates.py`, `tests/gates/test_task_id.py` (doc example)
- `.opencode/plugins/gate-guard.ts`, `.github/workflows/gate-verify.yml`
- `container/Containerfile.agent`, `container/sandbox-pod.yaml`, `k8s/hindsight.yaml`
- `scripts/sandbox/run_worktree_sandbox.sh`, `scripts/repo_bootstrap/bootstrap_local_lab.sh`
- Schemas in `docs/02` (`ResearchBrief`, `GateContract`, `OrchestrationPlan`, `WorkflowNode`,
  `NumericalThreshold`, `EquationSpec`, ...) vs `src.pipeline.schemas` (`WorkflowDAG`,
  `WorkflowTaskNode`, `GateRequirement`, `DatasetSchemaSpec`, `VerifiedEquation`, `Citation`, ...)
