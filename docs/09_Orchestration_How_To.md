# 09 — Orchestration How-To: research brief → gated, reviewed code

> A step-by-step operator guide for the flow this repo now implements: a research
> brief becomes an N-task plan, each task gets a deterministic contract and a
> red-phase gate suite, and tasks are implemented by an implementer agent and
> approved by an *independent* reviewer before a PR is opened.
>
> **Companion docs.** `docs/06` Phase G carries the acceptance criteria (what to
> verify); `docs/08` carries the design and the two deferred slices; `docs/04` is
> the gate SOP; `docs/INSTALL_GUIDE.md` is the environment. This file is the
> "how do I run it" guide.

---

## 0. The flow in one picture

```
research brief ──▶ decompose ──▶ spec + gate contract + RED gate suite
  (human/LLM)      (deterministic)        │
                                          │ commit via gate-amendment review
                                          ▼
                          dispatch: implementer ─▶ verify ─▶ independent reviewer
                                        │            │              │
                                   tampering    fail          request changes
                                        │            │              │
                                  needs-human   diagnose ◀───────────┘
                                                   │ retry (≤3)
                                                   ▼
                                          PASS ─▶ PR ─▶ CI ─▶ merge
```

Two facts that shape everything below:

1. **Gates are authored before implementation and fail first.** A gate that passes
   before you write code is vacuous and the pre-flight will refuse to start.
2. **Generated artifacts must be on `main` before dispatch.** A task's worktree is
   created from `main`, so its spec, contract and gate suite must already be
   committed there (rule 1 of `AGENTS.md`, gate-amendment review). The dispatcher
   fails fast with `WorktreeArtifactError` otherwise — that is by design, not a bug.

---

## 1. Prerequisites (verify once per machine)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# Gate baseline: everything green with no sandbox, LLM or network.
ruff check src/ tests/ && mypy src/ && pytest tests/ -q      # -> 249 passed

# Sandbox image (needed for implement / verify / review modes).
podman build -t localhost/sci-agent-sandbox:latest -f container/Containerfile.agent .

# Dispatch preconditions: a git repo with a commit identity and an `origin` remote.
git config user.email && git remote get-url origin

# LLM credentials (only needed for the implementer and reviewer steps).
export RESEARCH_LLM_BASE_URL=... RESEARCH_LLM_API_KEY=... RESEARCH_LLM_MODEL=...
```

Environment setup is covered in full in `docs/INSTALL_GUIDE.md` (§1–§6) and
`docs/SANDBOX_README.md`.

---

## 2. Get a research brief

The brief is the input contract: `methodology_steps`, `equations` (with
citations), and `dataset_schemas`. Two ways in:

**2a. Real synthesis (needs an OpenAI-compatible endpoint):**

```bash
python -m src.pipeline.run_pipeline --query "two-compartment mass-conserving exchange model"
```

**2b. Deterministic lab mode (no network, reproducible, use this to learn the flow):**

```bash
cat > brief.json <<'JSON'
{
  "brief_id": "queue-brief-001",
  "research_question": "Implement a two-compartment mass-conserving exchange model.",
  "summary": "Dataset contract plus a mass-conserving exchange solver.",
  "methodology_steps": [
    "Define the simulation_state DataFrame contract (dtypes, invariants) and a validated loader.",
    "Implement a deterministic mass-conserving exchange step (sum(y_next) == sum(y_prev))."
  ],
  "equations": [{
    "symbol": "INV-EXCHANGE",
    "expression_plaintext": "sum(y_next) == sum(y_prev)",
    "variables": {"y": "compartment masses", "dt": "timestep"},
    "tolerance_abs": 1e-12, "tolerance_rel": 1e-10,
    "citation_id": "queue:note-1",
    "invariant": {"kind": "conserves_total", "entry_point": "step", "args": [[1.0, 2.0], 0.1]}
  }],
  "dataset_schemas": [{
    "dataset_name": "simulation_state", "format": "parquet",
    "columns": {"step": "int64", "time_s": "float64", "state_a": "float64",
                "state_b": "float64", "total_mass": "float64"},
    "invariants": ["no NaN or Inf", "state_a >= 0", "total_mass == state_a + state_b"]
  }],
  "citations": [{"source_id": "queue:note-1", "title": "Exchange-model note",
                 "excerpt": "Skew-symmetric flux conserves total mass."}],
  "negative_constraints": []
}
JSON

python -m src.pipeline.run_pipeline --query "..." --plan-only --brief-json brief.json
```

A brief is fail-closed: an equation whose `citation_id` is missing from
`citations` is rejected, and no synthesis path ever invents a source.

---

## 3. Decompose (deterministic, no LLM)

`--plan-only` runs Phases 2–3 and stops before dispatch:

```bash
python -m src.pipeline.run_pipeline --query "..." --plan-only --brief-json brief.json
# -> Completed Phase 2 & 3 artifacts: research_brief.json, workflow.yaml, specs/
```

For the brief above you get **4 tasks** — one per dataset schema, one per
methodology step (chained), plus an integration task:

| Task | Owns | Depends on | Provenance |
|---|---|---|---|
| `task-queue-brief-001-data-simulation-state` | `src/data/simulation-state.py` | — | `dataset:simulation_state` |
| `task-...-s01-define-the-simulation-state-dataframe-contract` | `src/steps/01_...py` | data task | `methodology_step[1]` |
| `task-...-s02-implement-a-deterministic-mass-conserving` | `src/steps/02_...py` | s01 | `methodology_step[2]`, `equation:INV-EXCHANGE` |
| `task-queue-brief-001-integrate` | `src/integration/queue-brief-001.py` | all of the above | all markers |

Inspect the plan before committing anything:

```bash
python -c "
import yaml
for t in yaml.safe_load(open('workflow.yaml'))['tasks']:
    print(t['task_id'], '|', t['target_files'])
"
```

**What to check:** every methodology step, every equation and every dataset schema
is claimed by some task (`derived_from` in `workflow.yaml`); no two tasks claim the
same file (the schema rejects it); the same brief always yields the same DAG.

Artifacts produced:

```
research_brief.json                  # the validated brief
workflow.yaml                        # the task DAG
specs/<task_id>/spec.md              # human/agent-readable spec + provenance section
specs/<task_id>/gate_contract.json   # machine-readable contract (tolerances, symbols, invariants)
tests/gates/test_<task_id>.py        # the red-phase gate suite
```

---

## 4. Make the tolerances executable (optional but recommended)

A tolerance that is only plain text reaches the gate as a **comment**. Add an
`invariant` to an equation in the brief and the generated gate asserts it for real:

```jsonc
"invariant": {
  "kind": "conserves_total",        // or one of the five below
  "entry_point": "step",            // symbol in the target module
  "args": [[1.0, 2.0], 0.1]         // literal arguments only -- never code
}
```

| Kind | Generated assertion | Use when |
|---|---|---|
| `approximates` | result ≈ `expected` within `rtol`/`atol` | there is an analytic benchmark (needs `expected`) |
| `conserves_total` | `sum(result) == sum(args[0])` | mass/energy conservation in a stepper |
| `conserves_row_totals` | every returned row has the same total | conservation over a trajectory table |
| `all_finite` | all values finite | no NaN/Inf divergence |
| `all_non_negative` | all values ≥ 0 | positivity constraints |

Arguments and `expected` are JSON literals, validated with `ast.literal_eval`, so
generated suites stay deterministic and side-effect free.

```bash
# the contract now carries the invariant...
python -c "import json,glob;print(json.load(open(glob.glob('specs/*s02*/gate_contract.json')[0]))['numerical_tolerances']['INV-EXCHANGE']['invariant'])"

# ...and the gate asserts it
grep -A6 "def test_invariant" tests/gates/test_task_queue_brief_001_s02*.py
```

**When no kind fits, leave `invariant` out.** The generated suite then documents
the tolerance and checks importability only, and says so in the file. The
generator never invents a check nobody expressed.

---

## 5. Verify the red phase, then commit gates to `main`

The gate suite must fail **because the target module does not exist yet**:

```bash
PYTHONPATH=. python -m pytest tests/gates/ -q 2>&1 | tail -3
# -> FAILED ...::test_invariant_INV_EXCHANGE_conserves_total
#    ... "Red-phase gate failure: target module not implemented"
```

A per-task view (the same command the sandbox verify mode uses). Run it from the
repo root or from a task worktree — it needs `src/` to exist, and says so if it
does not:

```bash
scripts/gates/verify_task.sh <task_id>
# resolves specs/<task_id>/gate_contract.json -> test_file, then
# ruff + mypy + pytest on just that task's suite
# exit 0 = the task meets its contract; non-zero = it does not
```

Expected here: exit non-zero (RED), naming the missing module. That is the correct
pre-implementation state.

Then land the artifacts on `main` through the **gate-amendment** procedure
(`docs/04`, rule 1 of `AGENTS.md`): a reviewed PR that touches only
`tests/gates/**` and `specs/**`. Dispatch will refuse to run until these are on
`main`:

> `WorktreeArtifactError: Task artifacts missing in worktree ...`

---

## 6. Dispatch

### 6a. Serial prompt loop (default, unchanged behaviour)

```bash
python -m src.pipeline.run_pipeline --query "..." --max-retries 3 --open-pr
```

Each ready task gets a worktree, a red-phase pre-flight, an `opencode run`
implement prompt, an offline verify, a bounded retry loop, and — on success — a PR.

### 6b. Delegated roles: implementer + independent reviewer

```bash
python -m src.pipeline.run_pipeline --query "..." --delegate-roles
```

`--delegate-roles` replaces the serial prompt with the LangGraph delegation graph
(`src/pipeline/delegation.py`):

1. **prepare** — creates the worktree, writes the handoff artifact
   (`reports/handoffs/<task_id>/implementer-input.json`), runs the red-phase
   pre-flight. A vacuous gate suite blocks the task here.
2. **implementer** (`PIPELINE_PHASE=IMPLEMENTATION`) — the only role that may write
   `src/**`. Retries carry the previous attempt's findings as feedback.
3. **check_immutability** — any change under `tests/gates/**` or `specs/**` ends
   the task immediately (`needs_human`), it is never retried.
4. **verify** — `ruff` + `mypy` + the task's own gate file, offline
   (`--network=none`), never the whole `tests/gates/` directory (sibling tasks are
   legitimately still red).
5. **reviewer** (`PIPELINE_PHASE=VERIFY`, worktree mounted **read-only**) — a
   separate invocation with its own context that must return a JSON verdict:
   `{"verdict": "approve" | "request_changes", "summary": ..., "findings": [...]}`.
6. **decide** — pass requires **both** green gates and an approving reviewer.
   Gate failures and reviewer rejections share the one retry budget, so
   `Attempt N/3` keeps its meaning; exhaustion → `gate:needs-human`.

Roles are data (`src/pipeline/roles.py`): a role is a phase, a sandbox mode, a
prompt template, handoff reads/writes and a read-only flag. Adding a role does not
require new plumbing.

**Fail-closed rules worth knowing:**

- Reviewer output that is not a valid verdict is treated as `request_changes`
  with a blocker finding. There is no path that returns an approval it could not
  verify.
- An `approve` that carries a blocker or major finding is rejected by the schema.
- Handoff artifacts never land in `specs/**` or `tests/**`; `assert_unprotected`
  rejects those paths (matched on path segments, so absolute paths cannot sneak
  past).

---

## 7. What success produces

```
[delegate:<task_id>] prepared worktree, handoff and artifacts
[delegate:<task_id>] implementer attempt 1 of 3
[delegate:<task_id>] gates unmodified
[delegate:<task_id>] offline verification run
[delegate:<task_id>] reviewer verdict: approve
[delegate:<task_id>] task passed
[PASSED] <task_id> verified with reviewer approval
```

Artifacts to inspect:

| Path | Contents |
|---|---|
| `reports/handoffs/<task_id>/implementer-input.json` | what the implementer was given |
| `reports/handoffs/<task_id>/implementer-summary.json` | exit code + output tail per attempt |
| `reports/handoffs/<task_id>/review-verdict.json` | the structured verdict and findings |
| `../worktrees/<task_id>/` | the preserved worktree |
| `reports/<task_id>.xml` | JUnit report from `verify_task.sh` |

Then the normal close-out: PR → required check `Gate Verification` → merge
(update the issue/board fields in the same PR, per `AGENTS.md`).

---

## 8. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `WorktreeArtifactError: Task artifacts missing in worktree` | spec/contract/gate not on `main` | commit them via a gate-amendment PR, then re-dispatch (§5) |
| `RedPhaseViolation: Gates passed before implementation existed` | vacuous gate suite | tighten the gate (an assertion that can pass on unimplemented code is not a gate) |
| Pre-flight `NO_TESTS_COLLECTED` | empty gate directory | author the suite; exit code 5 is never a valid RED |
| Pre-flight `STATIC_ONLY_FAILURE` | failure came from `ruff`/`mypy` only | the gate suite itself must fail for the missing module |
| `Gate immutability violation` | a role wrote to `tests/gates/**` or `specs/**` | do not retry — the task ends `needs_human`; re-dispatch from a clean worktree |
| Reviewer verdict: unusable output | model did not return the JSON verdict | costs an attempt by design; check the reviewer prompt reached the model |
| `ruff` fails on the generated gate in a scratch dir | linted outside the repo (no pyproject) | run from a worktree, or from the repo root |
| Implementer/reviewer hangs or fails instantly | missing `RESEARCH_LLM_*` credentials, or no sandbox image | §1; build the image, then retry |
| Two tasks in the plan write the same file | hand-built DAG with overlapping `target_files` | the schema rejects this at validation — fix the plan, don't work around it |

---

## 9. Quick reference

**CLI** — `python -m src.pipeline.run_pipeline`

| Flag | Effect |
|---|---|
| `--query "<problem>"` | the research problem / prompt |
| `--brief-json <file>` | deterministic lab mode: read the brief from a file (no LLM) |
| `--plan-only` | stop after Phases 2–3 (artifacts, no dispatch) |
| `--delegate-roles` | Phase 4 via the implementer/reviewer graph instead of the serial loop |
| `--max-retries N` | attempts per task, gate failures **and** reviewer rejections (default 3) |
| `--create-issues` | create a GitHub Issue per DAG node (provenance + ownership in the body) |
| `--open-pr` | open a PR automatically when a task passes |
| `--no-gate-authoring` | skip red-phase gate authoring (only for hand-authored gates) |

**Layout convention** — `src/data/<dataset>.py`, `src/steps/<NN>_<slug>.py`,
`src/integration/<slug>.py`; handoffs under `reports/handoffs/<task_id>/`.

**Sandbox modes** — `gate_authoring` (writes gates/specs), `implement` (writes
`src/**`), `verify` (read-only, `--network=none`), `review` (read-only workspace,
separate invocation, verdict on stdout).

**Where to look next** — design and deferrals: `docs/08`; acceptance criteria:
`docs/06` Phase G; gate SOP and the amendment procedure: `docs/04`; the role
catalog and the graph: `src/pipeline/roles.py`, `src/pipeline/delegation.py`.