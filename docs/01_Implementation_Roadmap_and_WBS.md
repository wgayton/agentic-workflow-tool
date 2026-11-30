# 01 — Implementation Roadmap & Work Breakdown Structure (GitHub-Centric)

This roadmap defines the step-by-step execution plan for building the research and scientific coding agentic pipeline using **GitHub (Issues, Projects v2, Pull Requests, and Actions)** as the system of record alongside **LangGraph**, **Hindsight**, **Archon**, and **OpenCode**.
## GitHub-Native Project Management Architecture


| Pipeline Function | GitHub Primitive | Agent Integration Mechanism |
| --- | --- | --- |
| Epics & Task Backlog | GitHub Issues & Sub-Issues | LangGraph planner creates parent research Issues and child task Issues via GitHub MCP / gh CLI. |
| Kanban & State Tracking | GitHub Projects (v2) | Custom fields (Pipeline Phase, Gate Status, Retry Count, Worktree Branch) updated automatically on phase transitions. |
| Specs & Research Briefs | Repo Files (docs/, specs/) | Version-controlled alongside code so every Archon worktree inherits exact commit-locked specs. |
| Hard Merge Enforcement | Pull Requests & GitHub Actions | Branch protection blocks PR merge unless gate-verify.yml (pytest, Pandera, Ruff, mypy) passes. |

## Phase 1: Foundation — GitHub, Hindsight & OpenCode Hooks

☐ **Task 1.1 — Initialize GitHub Repository & Project Board:** Create repo structure (src/, specs/, tests/gates/, docs/, .github/workflows/), configure branch protection on main, and set up GitHub Projects v2 with custom status fields.
☐ **Task 1.2 — Deploy Hindsight Memory & GitHub MCP:** Stand up Hindsight server with project bank (bank_id: sci-pipeline) and configure both Hindsight MCP and GitHub MCP in the global OpenCode config (`~/.config/opencode/opencode.json`).
☐ **Task 1.3 — Build OpenCode Gate-Guard Lifecycle Plugin:** Implement .opencode/plugins/gate-guard.ts hooking into tool.execute.before to block writes to tests/gates/** when PIPELINE_PHASE=IMPLEMENTATION.
## Phase 2: Research & Gated Orchestration Planner (LangGraph)

☐ **Task 2.1 — Build Research Synthesis Node:** Wrap Open Deep Research in LangGraph to emit docs/research_brief.json and retain verified equations and constraints in Hindsight.
☐ **Task 2.2 — Build DAG Planner & GitHub Issue Sync:** Convert research_brief.json into Archon workflow.yaml, validate acyclic dependencies with Pydantic, and auto-create linked GitHub Issues via gh CLI / MCP.
## Phase 3: Task Specification & Red-Phase Gate Authoring

☐ **Task 3.1 — Implement Spec & Gate Contract Compiler:** Generate specs/<task_id>/spec.md and gate_contract.json defining numerical tolerances, DataFrame schemas, and runtime ceilings.
☐ **Task 3.2 — Build Red-Phase Deterministic Gate Authoring:** Configure Archon pre-implementation phase to generate pytest + Pandera + Hypothesis tests and verify they fail (Red phase) before implementation begins.
## Phase 4: Worktree Dispatch, Gate Execution & PR Verification

☐ **Task 4.1 — Configure Archon Worktree Dispatch & PR Creation:** Spawn isolated Git worktrees per task, execute OpenCode with Hindsight prompt enhancement, and open draft PRs linked to child Issues.
☐ **Task 4.2 — Wire Local & GitHub Actions Gate Execution:** Run ruff, mypy, and pytest locally in Archon and mirror checks in .github/workflows/gate-verify.yml.
☐ **Task 4.3 — Build Failure Diagnostician & Retry Loop:** Parse failed assertions, post structured failure summaries as PR comments, store negative constraints in Hindsight, and trigger bounded retries (max 3).
