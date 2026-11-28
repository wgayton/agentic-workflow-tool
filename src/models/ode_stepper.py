"""Deterministic, non-negative, mass-conserving ODE stepper (task-01-solver).

The state is a two-compartment mass vector ``y = [state_a, state_b]``.  The
right-hand side is a skew-symmetric exchange flux, so the continuous system
conserves ``sum(y)`` exactly.  The discrete step adds an explicit Euler update,
clips floating-point negatives, and renormalises so that

    sum(y_next) == sum(y_prev)

holds to machine precision (INV-001).
"""

from __future__ import annotations

import numpy as np
import pandas as pd

# Exchange rate between the two compartments (1 / time unit).
_EXCHANGE_RATE = 0.5

_TRAJECTORY_COLUMNS = ["time", "state_a", "state_b", "total_mass"]


def _conservative_flux(y: np.ndarray) -> np.ndarray:
    """Return a skew-symmetric exchange flux for the two-compartment state."""
    a = float(y[0])
    b = float(y[1])
    exchange = _EXCHANGE_RATE * (b - a)
    return np.array([exchange, -exchange], dtype=np.float64)


def step_conserving_ode(y: np.ndarray, dt: float) -> np.ndarray:
    """Advance ``y`` by one deterministic step while preserving total mass.

    Parameters
    ----------
    y:
        Two-element non-negative state vector ``[state_a, state_b]``.
    dt:
        Positive time step.

    Returns
    -------
    np.ndarray
        Non-negative state vector with the same total mass as ``y``.
    """
    if dt <= 0.0:
        raise ValueError("dt must be positive")

    y_prev = np.asarray(y, dtype=np.float64)
    if y_prev.shape != (2,):
        raise ValueError("y must have shape (2,)")

    total_mass = float(y_prev.sum())
    y_raw = y_prev + dt * _conservative_flux(y_prev)
    y_next = np.clip(y_raw, 0.0, None)

    raw_mass = float(y_next.sum())
    if raw_mass > 0.0 and total_mass > 0.0:
        y_next = y_next * (total_mass / raw_mass)

    return y_next.astype(np.float64, copy=False)


def integrate_trajectory(y0: np.ndarray, dt: float, steps: int) -> pd.DataFrame:
    """Integrate ``steps`` steps and return a validated trajectory DataFrame.

    The returned frame has exactly the columns required by the Pandera
    ``TrajectorySchema`` contract: ``time``, ``state_a``, ``state_b`` and
    ``total_mass`` (all ``float64``).
    """
    if steps < 0:
        raise ValueError("steps must be non-negative")
    if dt <= 0.0:
        raise ValueError("dt must be positive")

    y = np.asarray(y0, dtype=np.float64)
    if y.shape != (2,):
        raise ValueError("y0 must have shape (2,)")

    records: list[dict[str, float]] = []
    time = 0.0
    for _ in range(steps + 1):
        records.append(
            {
                "time": time,
                "state_a": float(y[0]),
                "state_b": float(y[1]),
                "total_mass": float(y[0] + y[1]),
            }
        )
        y = step_conserving_ode(y, dt)
        time += dt

    return pd.DataFrame.from_records(records, columns=_TRAJECTORY_COLUMNS).astype(np.float64)
