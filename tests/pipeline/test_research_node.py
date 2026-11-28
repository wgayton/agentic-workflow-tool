"""Tests for Phase 2.1 research synthesis (#17): fail-closed, no fabrication."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.pipeline.research_node import (
    ResearchConfigurationError,
    build_research_graph,
    llm_synthesizer,
    run_research_synthesis,
)

GOOD_PAYLOAD = {
    "brief_id": "brief-test",
    "research_question": "q",
    "summary": "Method summary.",
    "methodology_steps": ["derive", "implement", "verify"],
    "equations": [
        {
            "symbol": "INV-1",
            "expression_plaintext": "sum(y_next) == sum(y_prev)",
            "variables": {"y": "state"},
            "tolerance_abs": 1e-12,
            "tolerance_rel": 1e-10,
            "citation_id": "doi:10.1234/example",
        }
    ],
    "dataset_schemas": [
        {
            "dataset_name": "sim",
            "format": "parquet",
            "columns": {"t": "float64"},
            "invariants": [],
        }
    ],
    "citations": [
        {
            "source_id": "doi:10.1234/example",
            "title": "A real paper",
            "authors": ["A. Author"],
            "year": 2024,
            "excerpt": "statement",
        }
    ],
}

FABRICATED_CITATION_PAYLOAD = {
    **GOOD_PAYLOAD,
    "citations": [
        {
            "source_id": "arxiv:2401.00001",
            "title": "Placeholder",
            "authors": ["Nobody"],
            "year": 2024,
            "excerpt": "fabricated",
        }
    ],
}


def test_unconfigured_synthesis_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RESEARCH_LLM_BASE_URL", raising=False)
    monkeypatch.delenv("RESEARCH_LLM_API_KEY", raising=False)
    monkeypatch.delenv("RESEARCH_LLM_MODEL", raising=False)
    with pytest.raises(ResearchConfigurationError, match="refusing to fabricate"):
        llm_synthesizer("q", [])


def test_no_hardcoded_citations_in_source() -> None:
    """The fabricated arxiv:2401.00001 placeholder must not exist in the module."""
    source = Path("src/pipeline/research_node.py").read_text(encoding="utf-8")
    assert "arxiv:2401.00001" not in source
    assert "Placeholder synthesis payload" not in source


def test_graph_validates_good_synthesis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SPECS_DIR", str(tmp_path))  # keep specs/ pristine
    app = build_research_graph(synthesizer=lambda q, c: GOOD_PAYLOAD)
    result = app.invoke({"brief_id": "brief-test", "research_question": "q"})
    assert result["validated_brief"].brief_id == "brief-test"
    assert result["validated_brief"].equations[0].citation_id == "doi:10.1234/example"


def test_graph_rejects_fabricated_or_incomplete_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SPECS_DIR", str(tmp_path))
    # A citation that no equation references -> schema + citation-integrity failure.
    broken = {
        **GOOD_PAYLOAD,
        "citations": [{"source_id": "other", "title": "t", "excerpt": "e"}],
    }
    app = build_research_graph(synthesizer=lambda q, c: broken)
    with pytest.raises(RuntimeError, match="failed schema validation"):
        app.invoke({"brief_id": "brief-test", "research_question": "q"})


def test_graph_rejects_missing_content(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SPECS_DIR", str(tmp_path))
    app = build_research_graph(synthesizer=lambda q, c: {"brief_id": "b"})
    with pytest.raises(RuntimeError, match="failed schema validation"):
        app.invoke({"brief_id": "brief-test", "research_question": "q"})


def test_run_research_synthesis_writes_brief(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SPECS_DIR", str(tmp_path))  # keep specs/ pristine
    import src.pipeline.research_node as rn

    original = rn.build_research_graph
    rn.build_research_graph = lambda: build_research_graph(  # type: ignore[assignment]
        synthesizer=lambda q, c: GOOD_PAYLOAD
    )
    try:
        brief = run_research_synthesis(
            "q", output_path=tmp_path / "research_brief.json", brief_id="brief-test"
        )
    finally:
        rn.build_research_graph = original  # type: ignore[assignment]
    assert brief.brief_id == "brief-test"
    written = json.loads((tmp_path / "research_brief.json").read_text(encoding="utf-8"))
    assert written["citations"][0]["source_id"] == "doi:10.1234/example"
