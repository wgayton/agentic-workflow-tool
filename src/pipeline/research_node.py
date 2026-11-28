"""LangGraph Research & Synthesis Node (Phase 2.1).

Queries scientific literature (arXiv/PubMed) and Hindsight memory (`sci-pipeline`)
to produce a schema-validated `research_brief.json` artifact.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TypedDict

from langgraph.graph import END, StateGraph
from pydantic import ValidationError

from .schemas import Citation, DatasetSchemaSpec, ResearchBrief, VerifiedEquation


class ResearchState(TypedDict, total=False):
    brief_id: str
    research_question: str
    hindsight_constraints: list[str]
    raw_sources: list[dict]
    draft_brief: dict
    validated_brief: ResearchBrief
    validation_errors: list[str]
    retry_count: int


def recall_hindsight_constraints(state: ResearchState) -> ResearchState:
    """Fetch prior negative_constraints and verified formulas from Hindsight MCP."""
    # In production, invoke the Hindsight MCP client (`bank_id="sci-pipeline"`).
    bank_id = os.getenv("HINDSIGHT_BANK_ID", "sci-pipeline")
    existing = state.get("hindsight_constraints", [])
    note = f"Loaded historical negative constraints from Hindsight bank '{bank_id}'."
    return {
        "hindsight_constraints": [*existing, note],
        "retry_count": state.get("retry_count", 0),
    }


def synthesize_literature(state: ResearchState) -> ResearchState:
    """Synthesize retrieved arXiv/PubMed sources into a candidate ResearchBrief."""
    question = state["research_question"]
    brief_id = state.get("brief_id", "brief-001")
    constraints = state.get("hindsight_constraints", [])

    # Placeholder synthesis payload; replace with Open Deep Research / LLM structured output call.
    candidate = {
        "brief_id": brief_id,
        "research_question": question,
        "summary": f"Synthesized scientific methodology and numerical invariants for: {question}",
        "methodology_steps": [
            "Validate input dataset schema and physical units via Pandera.",
            "Implement core numerical solver in double precision (float64).",
            "Verify conservation laws and boundary tolerances via Hypothesis property tests.",
        ],
        "equations": [
            VerifiedEquation(
                symbol="primary_invariant",
                expression_plaintext="u(x, t + Δt) = u(x, t) + Δt · F(u(x, t))",
                variables={
                    "u": "State vector (dimensionless)",
                    "Δt": "Time step (s), must satisfy CFL <= 0.5",
                },
                tolerance_abs=1e-8,
                tolerance_rel=1e-6,
                citation_id="arxiv:2401.00001",
            ).model_dump()
        ],
        "dataset_schemas": [
            DatasetSchemaSpec(
                dataset_name="simulation_state",
                format="parquet",
                columns={"step": "int64", "time_s": "float64", "value": "float64"},
                invariants=["No NaN or Inf values", "time_s strictly monotonic increasing"],
            ).model_dump()
        ],
        "citations": [
            Citation(
                source_id="arxiv:2401.00001",
                title="Deterministic Numerical Schemes for Scientific Computing",
                authors=["Researcher, A."],
                year=2024,
                excerpt="Explicit time-stepping requires CFL <= 0.5 for L2 stability.",
            ).model_dump()
        ],
        "negative_constraints": constraints,
    }
    return {"draft_brief": candidate}


def validate_research_brief(state: ResearchState) -> ResearchState:
    """Enforce Pydantic v2 schema and citation integrity on the synthesized brief."""
    try:
        brief = ResearchBrief.model_validate(state["draft_brief"])
        return {"validated_brief": brief, "validation_errors": []}
    except ValidationError as exc:
        errors = [err["msg"] for err in exc.errors()]
        return {
            "validation_errors": errors,
            "retry_count": state.get("retry_count", 0) + 1,
        }


def route_after_validation(state: ResearchState) -> str:
    if not state.get("validation_errors"):
        return "persist"
    if state.get("retry_count", 0) >= 3:
        raise RuntimeError(
            f"ResearchBrief failed schema validation after 3 attempts: {state['validation_errors']}"
        )
    return "synthesize"


def persist_brief(state: ResearchState) -> ResearchState:
    """Write validated research_brief.json to specs/ for Phase 2.2 DAG compilation."""
    brief = state["validated_brief"]
    out_dir = Path(os.getenv("SPECS_DIR", "specs"))
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{brief.brief_id}_research_brief.json"
    out_path.write_text(brief.model_dump_json(indent=2), encoding="utf-8")
    return state


def build_research_graph():
    graph = StateGraph(ResearchState)
    graph.add_node("recall_memory", recall_hindsight_constraints)
    graph.add_node("synthesize", synthesize_literature)
    graph.add_node("validate", validate_research_brief)
    graph.add_node("persist", persist_brief)

    graph.set_entry_point("recall_memory")
    graph.add_edge("recall_memory", "synthesize")
    graph.add_edge("synthesize", "validate")
    graph.add_conditional_edges(
        "validate",
        route_after_validation,
        {"persist": "persist", "synthesize": "synthesize"},
    )
    graph.add_edge("persist", END)
    return graph.compile()


def run_research_synthesis(
    query: str,
    output_path: Path = Path("research_brief.json"),
) -> ResearchBrief:
    """Run the LangGraph research graph and persist the validated brief.

    Returns the Pydantic-validated ``ResearchBrief`` and writes it to
    ``output_path`` (root ``research_brief.json`` by default) so that Phase 2.2
    and Phase 3 can consume it.
    """
    app = build_research_graph()
    result = app.invoke(
        {
            "brief_id": "brief-001",
            "research_question": query,
        }
    )
    brief: ResearchBrief = result["validated_brief"]
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(brief.model_dump_json(indent=2), encoding="utf-8")
    return brief


if __name__ == "__main__":
    app = build_research_graph()
    result = app.invoke(
        {
            "brief_id": "brief-001",
            "research_question": "Implement conservative 1D advection solver with CFL stability check",
        }
    )
    print(f"Validated brief saved: {result['validated_brief'].brief_id}")
