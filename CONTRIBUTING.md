# Contributing

Thanks for helping build the Research & Scientific Coding Agentic Pipeline.

**Before your first change, read [AGENTS.md](AGENTS.md)** — it explains the pipeline, the
deterministic gate discipline, and the rules every contribution must respect.

## Ground rules

1. **Never modify `tests/gates/**` or `specs/**`.** They are the specification and are enforced as
   read-only by the sandbox (`:ro,Z`), the `gate-guard` lifecycle hook, `assert_gates_unmodified`,
   and the CI `Verify gate immutability` step. If a gate seems wrong, open an issue and discuss —
   don't change it inside your implementation PR.
2. **Gates decide, not opinions.** A change is done when its deterministic acceptance criteria pass
   (`ruff check src/ tests/`, `mypy src/`, `pytest tests/gates/`, offline `--network=none` in verify
   mode). See [`docs/06_Project_Plan_and_Acceptance_Criteria.md`](docs/06_Project_Plan_and_Acceptance_Criteria.md)
   for the per-task commands and pass/fail conditions.
3. **No fabrication.** No invented results, citations, benchmarks, or "verified" labels. Report
   failures — including your own — and mark verified vs. inferred.
4. **No secrets in the repo.** Use Podman/Kubernetes Secrets and env vars.

## Workflow

1. Pick an issue from the [project board](https://github.com/users/wgayton/projects/3) — work under
   epic [#12](https://github.com/wgayton/agentic-workflow-tool/issues/12) needs acceptance criteria
   met and recorded.
2. Branch from `main`: `agent/<task_id>` for implementation, `docs/…` for documentation.
3. Run the gates locally (see `README.md` → Quick start). In verify mode everything runs offline.
4. Open a PR against `main`. The required check **`Gate Verification`** must pass; merges are blocked
   otherwise. Update the issue, board fields (Pipeline Phase / Gate Status / Retry Count /
   Worktree Branch), and `05_Pipeline_Task_Tracker.xlsx` in the same PR.
5. Be kind and specific in review. Numerical disagreements are settled by the contract
   (`specs/gate_contract.json`), not by taste.

## House style

- Python 3.11+, `from __future__ import annotations`, full PEP 484 type annotations.
- `ruff` for lint/format, `mypy` for typing — both must be clean.
- Deterministic numerics: `float64`, analytical/conservation invariants, Pandera schemas,
  Hypothesis properties, documented `rtol`/`atol` — no magic constants.
- Keep schema names aligned with `src/pipeline/schemas.py`; don't introduce parallel vocabularies.
- Conventional-ish commit messages (`feat:`, `fix:`, `docs:`, `chore:`).

## Found a bug in the gates or the pipeline?

Open an issue with: the exact command you ran, the observed output, the expected output, and the
commit you ran against. Do not weaken a gate to make a failure disappear — that is the one change
this project exists to prevent.