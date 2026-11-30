# 04 — Deterministic Gates and Test Harness SOP

This standard operating procedure defines how deterministic pass/fail gates are authored, protected from agent tampering, executed locally in Archon worktrees, and enforced in GitHub Pull Requests.
## 1. Red-Phase Gate Authoring Rules

☐ **Contract-First Mapping:** Every entry in gate_contract.json (shapes, dtypes, NaN/Inf guards, numerical tolerances, and runtime limits) must have a corresponding pytest assertion in tests/gates/test_<task_id>.py.
☐ **No Vacuous Tests:** The gate authoring phase passes only when pytest returns a non-zero exit code against the unimplemented src/ module (Red phase).
☐ **Analytical & Invariant Benchmarks:** Use known analytical solutions, conservation laws (mass, energy, probability sum = 1), or high-resolution reference baselines rather than brittle magic constants.
## 2. Scientific Assertion Patterns (pytest + Pandera + Hypothesis)

import json
import time
from pathlib import Path
import numpy as np
import pandera as pa
from pandera.typing import Series
import pytest
from hypothesis import given, settings, strategies as st

CONTRACT = json.loads(Path("specs/task_01/gate_contract.json").read_text())

class SimulationOutputSchema(pa.DataFrameModel):
    x: Series[float] = pa.Field(nullable=False)
    u_final: Series[float] = pa.Field(nullable=False, in_range={"min_value": -10.0, "max_value": 10.0})

def test_contract_numerical_accuracy_and_runtime():
    from src.solvers.advection import solve_1d_advection

    x = np.linspace(0.0, 1.0, 500, dtype=np.float64)
    u0 = np.sin(2.0 * np.pi * x)

    t0 = time.perf_counter()
    u_final = solve_1d_advection(u0=u0, x=x, c=1.0, t_end=1.0)
    elapsed = time.perf_counter() - t0

    assert elapsed < CONTRACT["max_runtime_seconds"], f"Runtime {elapsed:.3f}s exceeded ceiling"
    assert isinstance(u_final, np.ndarray)
    assert u_final.shape == u0.shape
    assert str(u_final.dtype) == CONTRACT["expected_dtypes"]["u_final"]
    assert not np.isnan(u_final).any(), "NaN values detected in output"
    assert not np.isinf(u_final).any(), "Inf values detected in output"

    rel_err = np.linalg.norm(u_final - u0) / np.linalg.norm(u0)
    assert rel_err < 1e-4, f"L2 relative error {rel_err:.2e} exceeded 1e-4"

@given(amplitude=st.floats(min_value=0.1, max_value=5.0))
@settings(max_examples=25)
def test_mass_conservation_property(amplitude: float):
    from src.solvers.advection import solve_1d_advection

    x = np.linspace(0.0, 1.0, 200, dtype=np.float64)
    u0 = amplitude * np.exp(-((x - 0.5) ** 2) / 0.01)
    u_final = solve_1d_advection(u0=u0, x=x, c=1.0, t_end=0.5)

    mass_drift = abs(np.trapezoid(u_final, x) - np.trapezoid(u0, x))
    assert mass_drift < 1e-9, f"Mass conservation drift {mass_drift:.2e} exceeded 1e-9"
## 3. OpenCode Read-Only Gate Protection Hook (.opencode/plugins/gate-guard.ts)

This lifecycle plugin prevents the implementation agent from modifying gate tests or contracts to force a false pass.
import type { Plugin } from "@opencode-ai/plugin";

const PROTECTED_PREFIXES = ["tests/gates/", "specs/"];

export const GateGuardPlugin: Plugin = async () => {
  return {
    "tool.execute.before": async (input, output) => {
      const phase = process.env.PIPELINE_PHASE || "IMPLEMENTATION";
      if (phase === "GATE_AUTHORING") return;

      const toolName = input.tool;
      const argsStr = JSON.stringify(output.args || {});

      if (["write", "edit", "patch", "bash"].includes(toolName)) {
        for (const prefix of PROTECTED_PREFIXES) {
          if (argsStr.includes(prefix)) {
            throw new Error(
              `GATE GUARD VIOLATION: Modification of '${prefix}' is forbidden during ${phase}. Fix the implementation in src/ instead.`
            );
          }
        }
      }
    },
  };
};
## 4. Failure Diagnostician & GitHub PR Feedback Protocol


| Step | Action | Artifact / Destination |
| --- | --- | --- |
| 1. Capture | Parse JUnit XML and pytest stdout/stderr for exact AssertionError metrics and tracebacks. | reports/<task_id>.xml |
| 2. Retain | Write structured negative constraint (root cause + failed parameter/approach) to Hindsight. | Hindsight bank (tag: negative_constraint) |
| 3. Report | Post formatted failure diagnostics and attempt counter (e.g., Attempt 1/3) to the GitHub PR. | gh pr comment <pr_id> |
| 4. Escalate | If attempt == max_retries, apply label gate:needs-human and block downstream DAG nodes. | gh issue edit <issue_id> --add-label gate:needs-human |


## 5. Amendment procedure (changing a gate or contract after the fact)

The default rule is absolute: `tests/gates/**` and `specs/**` never change on an implementation
PR. There is exactly one sanctioned exception, and it is **reviewed and label-gated**:

1. **Open a dedicated PR** from `gate-amendment/<what>` (never bundled with implementation).
2. **Add the `gate-amendment` label.** The `gate-verify.yml` immutability step is waived only for
   PRs carrying that label; without it, any change under `tests/gates/` or `specs/` fails CI.
3. **State, in the PR body:** the defect in the current gate/contract (with the bypass or vacuity
   it allows), the exact change, and the evidence that the change *strengthens* verification
   (new vectors now rejected, previously-passing implementation still passing).
4. **Gate state before merge:**
   - Amendments that **harden/change existing green gates**: the full suite must be green.
   - Amendments that **author new red-phase gates**: the suite is *supposed* to be red. The PR must
     pass `ruff`/`mypy`, and the new suite must be red **for the right reason** — verified by the
     pre-flight classifier (`CORRECT_RED`: failure names the missing target module/symbols). Such a
     PR merges with the required check bypassed by an admin (documented in the PR), and the linked
     implementation PR is what turns the suite green.
5. **Merge only after review.** Gate amendments are never merged by the same pass that authors an
   implementation.
6. **Record it:** update this section and `AGENTS.md` if the procedure itself changes.

### What is *not* an amendment: Phase 3 additions

Phase 3 emits a spec, a gate contract and a red-phase suite **for each new task**, so a
feature or epic PR legitimately *adds* files under `specs/<task_id>/` and
`tests/gates/test_<task_id>.py`. Those files did not exist on the base branch and cannot
weaken anything that did, so the immutability step in `gate-verify.yml` allows status `A`
(additions) and still rejects `M`, `D` and `R` (modifications, deletions, renames of
anything already on `main`). The check reports the additions as a notice so they stay
visible in the run log.

This is what lets the plan, its contracts and its gates land together with the feature
they describe, while the amendment procedure above still governs every *change* to an
existing gate or contract.

### Why this exists

Issue #15 found real bypasses in the forbidden-import AST check (`os.system`, `urllib.request`,
`socket`, `http.client`, `__import__`, `eval`/`exec`). Fixing a broken gate is legitimate — but it
must be visible, reviewable, and impossible to smuggle into an implementation PR.

## 6. Generated red-phase gates (Phase 3.2)

`src/pipeline/gate_authoring.py` compiles each `WorkflowTaskNode` +
`gate_contract.json` into `tests/gates/test_<task_id>.py` with one test per
contract entry:

| Contract entry | Generated test |
|---|---|
| `target_module` importable | `_load_target_module` -> fails with "Red-phase gate failure" while unimplemented |
| `required_symbols` | `test_required_symbols_exist` |
| `forbidden_imports` / `forbidden_calls` | `test_forbidden_imports_and_calls` (delegates to `gate_integrity`) |
| `numerical_tolerances` / `dataframe_contracts` | markers in-file, asserted by `test_contract_markers_present` |
| `max_runtime_seconds` | `test_import_and_smoke_call_runtime` |

Authoring is idempotent: an existing gate file is never silently overwritten;
`compile_task_artifacts` re-verifies that every contract entry is still mapped
(`gate_authoring.verify_mapping`) and raises if not.

## 7. Red-phase pre-flight verdicts (src/pipeline/preflight.py)

`WorktreeDispatcher.verify_red_phase` now classifies the verify run instead of
accepting any non-zero exit code:

| Verdict | Meaning |
|---|---|
| `CORRECT_RED` | Gates failed because the target module is missing -> implementation may start |
| `VACUOUS_GREEN` | Gates passed with no implementation -> gate suite is vacuous |
| `NO_TESTS_COLLECTED` | pytest collected 0 tests (exit 5) |
| `SCRIPT_MISSING` | exit 127 (launcher not found) |
| `STATIC_ONLY_FAILURE` | only ruff/mypy failed; the suite never ran |
| `GATE_FILE_MISSING` | no gate file in the worktree |
| `UNKNOWN_FAILURE` | unrecognized failure; manual inspection |

Only `CORRECT_RED` unlocks implementation; anything else raises
`RedPhaseViolation` with the reason.

## 8. Phase vocabulary

| Phase | `PIPELINE_PHASE` | Sandbox mode | May write |
|---|---|---|---|
| Gate authoring | `GATE_AUTHORING` | `gate_authoring` | `tests/gates/**`, `specs/**` (never `src/**`) |
| Implementation | `IMPLEMENTATION` | `implement` | `src/**` (never gates/specs) |
| Verification | `VERIFY` | `verify` | nothing (read-only gates, `--network=none`) |

The sandbox launcher (`scripts/sandbox/run_worktree_sandbox.sh`) accepts
`gate_authoring` in addition to `implement`/`verify` and honours a caller-set
`PIPELINE_PHASE`; `.opencode/plugins/gate-guard.ts` normalises the value to
lower case before comparing.
