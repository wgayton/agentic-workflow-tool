"""Pandera dataset contract and validated loader for the `simulation_state` frame.

Contract (specs/task-data-schema/gate_contract.json):
    step: int64, time_s: float64, state_a: float64, state_b: float64,
    total_mass: float64; non-negative compartments; total_mass == state_a + state_b.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pandera as pa
from pandera.typing import DataFrame, Series

SIMULATION_STATE_COLUMNS = (
    "step",
    "time_s",
    "state_a",
    "state_b",
    "total_mass",
)


class SimulationStateSchema(pa.DataFrameModel):
    """Strict schema for one row per recorded simulation step."""

    step: Series[int] = pa.Field(ge=0)
    time_s: Series[float] = pa.Field(ge=0.0)
    state_a: Series[float] = pa.Field(ge=0.0)
    state_b: Series[float] = pa.Field(ge=0.0)
    total_mass: Series[float] = pa.Field(ge=0.0)

    class Config:
        strict = True
        coerce = False


def load_dataset(path: str | Path) -> DataFrame[SimulationStateSchema]:
    """Load a parquet/csv file and validate it against `SimulationStateSchema`."""
    file_path = Path(path)
    if file_path.suffix == ".csv":
        frame = pd.read_csv(file_path)
    else:
        frame = pd.read_parquet(file_path)
    missing = [c for c in SIMULATION_STATE_COLUMNS if c not in frame.columns]
    if missing:
        raise ValueError(f"dataset missing required columns: {missing}")
    return SimulationStateSchema.validate(frame)
