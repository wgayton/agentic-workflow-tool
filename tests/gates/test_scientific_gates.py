"""Red-phase deterministic scientific verification gates.

Enforces:
1. Contract & symbol existence in `src/models/ode_stepper.py`.
2. Pandera DataFrame schema validation (`trajectory_output`).
3. Hypothesis property-based numerical invariants (mass conservation & positivity).
4. Static AST safety checks against forbidden network/subprocess imports.
"""

from __future__ import annotations

import ast
import importlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pandera as pa
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pandera.typing import Series

CONTRACT_PATH = Path("specs/gate_contract.json")


class TrajectorySchema(pa.DataFrameModel):
    """Pandera schema contract for ODE trajectory outputs."""

    time: Series[float] = pa.Field(ge=0.0, nullable=False)
    state_a: Series[float] = pa.Field(ge=0.0, nullable=False)
    state_b: Series[float] = pa.Field(ge=0.0, nullable=False)
    total_mass: Series[float] = pa.Field(ge=0.0, nullable=False)

    class Config:
        strict = True
        coerce = False


def _load_target_module():
    """Import target implementation module; fails in Red phase until implemented."""
    try:
        return importlib.import_module("src.models.ode_stepper")
    except ModuleNotFoundError as exc:
        pytest.fail(
            f"Red-phase gate failure: target module not yet implemented ({exc})."
        )


def test_contract_and_required_symbols_exist() -> None:
    """Verify gate_contract.json exists and target module exports required symbols."""
    assert CONTRACT_PATH.exists(), f"Missing gate contract at {CONTRACT_PATH}"
    contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    mod = _load_target_module()
    for sym in contract["required_symbols"]:
        assert hasattr(mod, sym), f"Missing required symbol `{sym}` in {mod.__name__}"


def test_no_forbidden_imports_in_target_module() -> None:
    """Ensure target implementation performs no subprocess or network calls."""
    contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    forbidden = set(contract["forbidden_imports"])
    target_path = Path(contract["target_module"])
    if not target_path.exists():
        pytest.fail(f"Red-phase gate failure: {target_path} does not exist.")

    tree = ast.parse(target_path.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)

    violations = imported & forbidden
    assert not violations, f"Forbidden imports detected in {target_path}: {violations}"


@given(
    y0_a=st.floats(min_value=0.0, max_value=1e4, allow_nan=False, allow_infinity=False),
    y0_b=st.floats(min_value=0.0, max_value=1e4, allow_nan=False, allow_infinity=False),
    dt=st.floats(min_value=1e-5, max_value=1.0, allow_nan=False, allow_infinity=False),
)
@settings(max_examples=50, deadline=5000)
def test_mass_conservation_and_positivity_invariant(
    y0_a: float, y0_b: float, dt: float
) -> None:
    """INV-001: Total mass must be conserved within rtol=1e-10, atol=1e-12."""
    mod = _load_target_module()
    y_prev = np.array([y0_a, y0_b], dtype=np.float64)
    y_next = np.asarray(mod.step_conserving_ode(y_prev, dt=dt), dtype=np.float64)

    assert y_next.shape == y_prev.shape
    assert np.all(np.isfinite(y_next))
    assert np.all(y_next >= -1e-15), f"Positivity violated: {y_next}"
    np.testing.assert_allclose(
        np.sum(y_next),
        np.sum(y_prev),
        rtol=1e-10,
        atol=1e-12,
        err_msg="Mass conservation invariant INV-001 violated",
    )


def test_trajectory_dataframe_pandera_contract() -> None:
    """Verify integrate_trajectory output conforms strictly to TrajectorySchema."""
    mod = _load_target_module()
    df = mod.integrate_trajectory(y0=np.array([1.0, 2.0]), dt=0.01, steps=10)
    assert isinstance(df, pd.DataFrame)
    validated = TrajectorySchema.validate(df)
    np.testing.assert_allclose(
        validated["total_mass"].to_numpy(),
        (validated["state_a"] + validated["state_b"]).to_numpy(),
        rtol=1e-10,
        atol=1e-12,
    )
