"""Mass-conserving two-compartment exchange step (task-core-solver).

# e2e proof artifact: dispatcher PR path verification.

Contract (specs/task-core-solver/gate_contract.json):
    INV-EXCHANGE: sum(y_next) == sum(y_prev), rtol=1e-10, atol=1e-12,
    domain y >= 0, dt > 0.
"""

from __future__ import annotations

import numpy as np

EXCHANGE_RATE = 0.5


def solve(y: np.ndarray, dt: float, rate: float = EXCHANGE_RATE) -> np.ndarray:
    """Advance the two-compartment state one exchange step, preserving total mass.

    The flux is skew-symmetric, so ``sum(y_next) == sum(y_prev)`` holds to
    machine precision; tiny negative values are clipped and the remainder is
    renormalised so mass is exactly conserved (INV-EXCHANGE).
    """
    state = np.asarray(y, dtype=np.float64)
    if state.shape != (2,):
        raise ValueError(f"expected a 2-compartment state, got shape {state.shape}")
    if not np.all(np.isfinite(state)):
        raise ValueError("state contains NaN or Inf")
    if not float(dt) > 0.0:
        raise ValueError(f"dt must be positive, got {dt}")

    a, b = float(state[0]), float(state[1])
    exchange = rate * (b - a)
    y_next = np.array([a + dt * exchange, b - dt * exchange], dtype=np.float64)
    y_next = np.clip(y_next, 0.0, None)

    total_mass = float(state.sum())
    raw_mass = float(y_next.sum())
    if raw_mass > 0.0 and total_mass > 0.0:
        y_next = y_next * (total_mass / raw_mass)
    return y_next.astype(np.float64, copy=False)
