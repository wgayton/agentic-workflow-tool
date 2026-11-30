# 03 — Agentic Task Prompts Catalog (GitHub-Integrated)

This catalog provides standardized, parameterized execution and runtime prompts for every stage of the GitHub-centric research and scientific coding pipeline.
## 1. Foundation & Environment Setup Prompts

### Prompt 1.1 — GitHub Repo & Branch Protection Setup

Initialize the repository structure for our scientific coding pipeline:
1. Create directories: src/, specs/, tests/gates/, docs/, .opencode/plugins/, and .github/workflows/.
2. Create .github/workflows/gate-verify.yml that runs on pull_request to main: install dependencies, run `ruff check src/ tests/`, `mypy src/`, and `pytest tests/gates/ --junitxml=gate-report.xml`.
3. Output the exact `gh api` commands needed to enable branch protection on `main` requiring the `gate-verify` status check to pass before merging.
### Prompt 1.2 — OpenCode Hindsight & Gate-Guard Hook Setup

Configure OpenCode in this repository for gated scientific development:
1. Register the Hindsight MCP server (`bank_id: "sci-pipeline"`) and GitHub MCP server in the global OpenCode config (`~/.config/opencode/opencode.json`, `mcp.servers`).
2. Create `.opencode/plugins/gate-guard.ts` hooking into `tool.execute.before`.
3. Inspect all file-write and shell-mutation tool calls: if the target path matches `tests/gates/**` and `process.env.PIPELINE_PHASE !== "GATE_AUTHORING"`, block the call and return an error stating that deterministic gate tests are read-only during implementation.
4. Verify TypeScript compilation and plugin registration.
## 2. Research & Gated Planning Prompts (LangGraph)

### Prompt 2.1 — Research Synthesis & Hindsight Retention Agent

You are the Scientific Research Agent. Given the research goal in `docs/objective.md` and GitHub Issue #{{parent_issue_id}}:
1. Search literature, documentation, and reference codebases for validated mathematical formulations, numerical stability criteria, and dataset schemas.
2. Store each verified formula, boundary condition, and library caveat in Hindsight (`retain`) tagged with `["research", "{{project_slug}}"]`.
3. Output `docs/research_brief.json` conforming strictly to the `ResearchBrief` Pydantic schema (no prose outside JSON).
### Prompt 2.2 — Gated DAG Planner & GitHub Issue Generator

You are the Orchestration Planner Agent. Read `docs/research_brief.json`:
1. Decompose the research brief into an acyclic task DAG in `workflow.yaml`. Every node must specify: `id`, `title`, `depends_on`, `spec_dir`, `gate_test_path`, `verify_cmd`, and `max_retries: 3`.
2. Validate `workflow.yaml` against the `WorkflowPlan` Pydantic schema and confirm zero circular dependencies.
3. For each validated node, use the GitHub MCP / `gh issue create` tool to open a child GitHub Issue linked to #{{parent_issue_id}}, labeled `phase:spec-pending`, and add it to the GitHub Project board.
## 3. Task Specification & Gate Authoring Prompts

### Prompt 3.1 — Task Spec & Gate Contract Author

You are the Scientific Specification Agent for task `{{task_id}}` (GitHub Issue #{{issue_number}}).
Read `docs/research_brief.json` and Hindsight memories for `{{task_id}}`.
1. Write `specs/{{task_id}}/spec.md` detailing exact mathematical equations, function signatures, input/output array or DataFrame shapes, dtypes, and edge cases.
2. Write `specs/{{task_id}}/gate_contract.json` specifying machine-readable pass/fail thresholds (e.g., `rtol`, `atol`, `max_rmse`, `invariant_checks`, `zero_nans: true`, `max_runtime_sec`).
3. Update GitHub Issue #{{issue_number}} with links to both files and swap label to `phase:gate-authoring`.
### Prompt 3.2 — Red-Phase Deterministic Gate Author

You are the Deterministic Gate Authoring Agent running with `PIPELINE_PHASE=GATE_AUTHORING`.
Read `specs/{{task_id}}/spec.md` and `specs/{{task_id}}/gate_contract.json`.
1. Author `tests/gates/test_{{task_id}}.py` using `pytest`, `numpy.testing.assert_allclose`, `pandera`, and `hypothesis`.
2. Map every threshold, shape rule, and physical/mathematical invariant in `gate_contract.json` to an explicit assertion.
3. Do NOT write implementation code in `src/`.
4. Run `pytest tests/gates/test_{{task_id}}.py`. Confirm the suite fails due to missing implementation (Red phase). If any test passes vacuously, tighten it until it fails meaningfully.
5. Commit `tests/gates/test_{{task_id}}.py` and label Issue #{{issue_number}} as `gate:red-verified`.
## 4. Task Dispatch, Implementation & Failure Diagnosis Prompts

### Prompt 4.1 — Scientific Implementation Agent (Worktree Execution)

You are the Scientific Coding Agent operating in an isolated Git worktree (`PIPELINE_PHASE=IMPLEMENTATION`) for Issue #{{issue_number}}.
1. Query Hindsight (`recall`) for formulas, schemas, and any `negative_constraint` entries for `{{task_id}}`.
2. Read `specs/{{task_id}}/spec.md` and `tests/gates/test_{{task_id}}.py` (read-only) to confirm exact interface and tolerance contracts.
3. Implement clean, type-annotated scientific code in `src/` satisfying all requirements.
4. Run `ruff check src/ && mypy src/ && pytest tests/gates/test_{{task_id}}.py` until exit code 0 is achieved.
5. Commit changes, open/update the Pull Request referencing `Closes #{{issue_number}}`, and retain performance metrics in Hindsight.
### Prompt 4.2 — Gate Failure Diagnostician (Retry Loop)

You are the Failure Diagnostician Agent. Gate execution failed for task `{{task_id}}` (Attempt {{attempt}} of {{max_retries}}).
Inspect the stderr and JUnit/pytest failure report:
1. Identify the exact violated tolerance, schema mismatch, or numerical instability (e.g., NaN divergence, shape error).
2. Store a concise `negative_constraint` entry in Hindsight tagged `["{{task_id}}", "failure-mode"]` so future turns avoid repeating the mistake.
3. Post a structured diagnostic summary comment on the active Pull Request and return a targeted corrective directive for the next implementation retry.
