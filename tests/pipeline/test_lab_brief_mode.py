"""Tests for deterministic lab-mode plan-only runs (#22): --brief-json."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from src.pipeline.research_node import run_research_synthesis
from src.pipeline.schemas import ResearchBrief

LAB_BRIEF = {
    "brief_id": "lab-brief-test",
    "research_question": "lab fixture",
    "summary": "fixture",
    "methodology_steps": ["s"],
    "equations": [
        {
            "symbol": "INV-X",
            "expression_plaintext": "sum(y)==sum(y)",
            "variables": {},
            "tolerance_abs": 1e-12,
            "tolerance_rel": 1e-10,
            "citation_id": "lab:1",
        }
    ],
    "dataset_schemas": [],
    "citations": [{"source_id": "lab:1", "title": "t", "excerpt": "e"}],
    "negative_constraints": [],
}


def test_brief_json_mode_writes_and_validates(tmp_path: Path) -> None:
    brief_file = tmp_path / "brief.json"
    brief_file.write_text(json.dumps(LAB_BRIEF), encoding="utf-8")
    out = tmp_path / "research_brief.json"
    brief = run_research_synthesis("q", output_path=out, brief_json=brief_file)
    assert brief.brief_id == "lab-brief-test"
    written = ResearchBrief.model_validate_json(out.read_text(encoding="utf-8"))
    assert written.citations[0].source_id == "lab:1"


def test_brief_json_mode_rejects_invalid_brief(tmp_path: Path) -> None:
    brief_file = tmp_path / "brief.json"
    brief_file.write_text(json.dumps({**LAB_BRIEF, "citations": []}), encoding="utf-8")
    with pytest.raises(ValidationError):
        run_research_synthesis("q", brief_json=brief_file)
