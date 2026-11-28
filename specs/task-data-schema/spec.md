# Task Specification: [queue-brief-001] Implement Pandera dataset schemas (`task-data-schema`)

- **Target Module:** `src/data_contracts.py`
- **Gate Test Suite:** `tests/gates/test_data_contracts.py`
- **Max Gate Runtime:** `60s`

## Objective
Implement Pandera schemas and loaders for datasets: simulation_state.

## Mathematical Invariants & Tolerances
- **INV-EXCHANGE**: `sum(y_next) == sum(y_prev)` (rtol=1e-10, atol=1e-12; domain: See spec.md)

## Dataset Schema Contracts (Pandera)
- **simulation_state**: `step: int64`, `time_s: float64`, `state_a: float64`, `state_b: float64`, `total_mass: float64`

## Phase Isolation Rules
- Do **not** modify any files under `tests/gates/**` or `specs/**`.
- All implementation code must reside inside `src/` and pass `ruff`, `mypy`, and `pytest`.
