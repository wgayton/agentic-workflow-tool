# Task Specification: Implement Mass-Conserving ODE Stepper (`task-01-solver`)

- **Target Module:** `src/models/ode_stepper.py`
- **Gate Test Suite:** `tests/gates/test_scientific_gates.py`
- **Max Gate Runtime:** `60s`

## Objective
Implement a deterministic, non-negative, mass-conserving ordinary differential equation integrator (`step_conserving_ode` and `integrate_trajectory`) that outputs a validated trajectory DataFrame.

## Mathematical Invariants & Tolerances
- **INV-001**: `sum(y_next) == sum(y_prev)` (`rtol=1e-10`, `atol=1e-12`; domain: `y >= 0, dt > 0`)

## Dataset Schema Contracts (Pandera)
- **trajectory_output**: `time: float64`, `state_a: float64`, `state_b: float64`, `total_mass: float64`

## Phase Isolation Rules
- Do **not** modify any files under `tests/gates/**` or `specs/**`.
- All implementation code must reside inside `src/` and pass `ruff`, `mypy`, and `pytest`.
