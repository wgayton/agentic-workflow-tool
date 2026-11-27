# Research & Scientific Coding Agentic Pipeline Architecture

This document outlines an end-to-end research and project management pipeline for scientific coding tasks, pairing **LangGraph (Deep Agents)** for upstream research and planning with **Archon** (wrapping **OpenCode** or **Pi**) for downstream deterministic, worktree-isolated execution, backed by **Hindsight** as a shared cross-stage memory layer.
## Recommended Tool Stack


| Pipeline Stage | Primary Tool | Why It Fits |
| --- | --- | --- |
| 1. Research & Plan Generation | LangGraph + Open Deep Research | Enforces a typed state machine for literature and API synthesis and generates structured JSON/YAML plans rather than free-form chat. |
| 2. Shared Memory & Prompt Enhancement | Hindsight (MCP + Lifecycle Hooks) | Provides cross-harness memory so scientific hypotheses, dataset schemas, and failed numerical approaches persist from research into coding. |
| 3. Gated Orchestration & Dispatch | Archon | Defines explicit YAML execution phases, isolates each coding task in its own Git worktree, and blocks progression until deterministic gates pass. |
| 4. Execution Harness | OpenCode (or Pi) | Executes code inside the worktree using lifecycle hooks (messages.transform, tool.execute.after) to inject memory and trap runtime and numerical errors. |
| 5. Deterministic Gate Runner | pytest + Pandera / Hypothesis + Ruff | Provides concrete pass/fail verification for scientific code (numerical tolerances, array shapes, schema validation, and static typing). |

## End-to-End Pipeline Flow

[1. Research (Open Deep Research / LangGraph)]
       |  (Writes validated findings & equations to Hindsight)
       v
[2. Gated Orchestration Plan (LangGraph StateGraph)]
       |  (Schema Gate: Pydantic validates DAG & dependency graph)
       v
[3. Agentic Task Specification (task_spec.yaml + task_contract.json)]
       |  (Pairs prompt instructions with concrete pass/fail assertions)
       v
[4. Deterministic Gate Authoring (Red-Phase Test Generation)]
       |  (Gate Check: Harness verifies test fails before implementation)
       v
[5. Task Dispatch (Archon -> Isolated Git Worktree + OpenCode)]
       |  (Lifecycle hooks inject Hindsight memories into OpenCode prompt)
       v
[6. Gate Execution (pytest + Pandera + Ruff)]
       |-> PASS: Merge worktree -> Commit -> Retain learnings in Hindsight
       |-> FAIL: Capture stderr/metrics -> Inject into retry loop (max N) -> Escalate
## Stage-by-Stage Integration Guide

### Stage 1: Research

**Execution:** Run **Open Deep Research** inside a LangGraph node to query arXiv, PubMed, documentation, and local datasets.
**Memory Integration:** Configure the **Hindsight MCP server** so the research agent writes verified equations, library constraints, and data schemas into a project-scoped memory bank (bank_id: project-x).
**Output:** A structured research_brief.json containing cited methods, mathematical formulations, and edge cases.
### Stage 2: Gated Orchestration Plan

**Execution:** A LangGraph planner node ingests research_brief.json and compiles a directed acyclic graph (DAG) of milestones into an **Archon** workflow definition (workflow.yaml).
**Deterministic Plan Gate:** Before any coding agent is spawned, a Python validation node runs **Pydantic** and cycle-detection checks on workflow.yaml to ensure every node declares inputs, outputs, compute/timeout budgets, and a verification command. Optional human-in-the-loop (interrupt()) approval can pause here for high-cost compute runs.
### Stage 3: Agentic Task Specification

Each node in the plan is compiled into a strict **Task Spec** bundle consisting of two files:
**spec.md (Context & Constraints):** Mathematical specification, target file paths, allowed dependencies, and expected input/output tensor or DataFrame shapes.
**gate_contract.json (Machine-Readable Acceptance Criteria):** Explicit thresholds (e.g., max_rmse < 1e-4, mass_conservation_error < 1e-9, runtime_seconds < 30, zero_nans: true).
### Stage 4: Pass/Fail Deterministic Gate Authoring

Before dispatching the implementation task, **Archon** runs a dedicated **Gate Authoring Phase** in a clean Git worktree:
**Test Generation:** An agent translates gate_contract.json into executable verification scripts (tests/gates/test_task_id.py) using **pytest** + numpy.testing.assert_allclose for numerical convergence and physical invariants, **Pandera** for scientific DataFrame schemas, dtypes, and value bounds, and **Hypothesis** for property-based testing across edge-case parameter spaces.
**Pre-Flight Gate Check:** Archon executes pytest tests/gates/test_task_id.py against the unimplemented codebase. The gate authoring phase **only passes if the test fails as expected (Red phase)**, preventing tautological or vacuous tests.
### Stage 5: Task Dispatch & Prompt Enhancement

Once the gate tests are locked in the worktree, **Archon** dispatches the implementation phase to **OpenCode** (or **Pi**):
**Lifecycle Hook Enhancement:** On chat.message / messages.transform, OpenCode's **Hindsight plugin** queries the research memory bank using the spec.md objective and injects relevant domain formulas and prior failure notes into the system prompt. On tool.execute.before, a custom hook blocks the coding agent from modifying files inside tests/gates/ so it cannot weaken its own acceptance criteria.
**Isolation:** Because Archon runs each task in a separate Git worktree, independent research branches (e.g., testing two numerical solvers in parallel) execute concurrently without file conflicts.
### Stage 6: Gate Execution & Feedback Loop

When OpenCode signals completion, **Archon** executes the deterministic verification command defined in workflow.yaml (e.g., ruff check . && mypy src/ && pytest tests/gates/test_task_id.py --json-report):
**On Pass (Exit Code 0):** Archon merges the worktree branch into the integration branch, Hindsight retains the successful implementation summary and benchmark metrics for downstream tasks, and Archon unlocks dependent nodes in the orchestration DAG.
**On Fail (Non-Zero Exit Code):** A parser extracts the exact assertion failure and logs it to Hindsight as a negative constraint. Archon triggers a bounded retry (up to 3 attempts) inside the same worktree, injecting the structured failure diagnostics into OpenCode's next prompt. If retries are exhausted, Archon halts the branch and flags the task for human inspection.
