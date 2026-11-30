"""LangGraph Research & Synthesis Node (Phase 2.1).

Literature synthesis is **not** stubbed: the node calls an OpenAI-compatible
chat-completions endpoint (Open Deep Research / LLM structured output, per
docs/03 Prompt 2.1) and requires the model to return a JSON payload whose
``citations`` resolve to the identifiers used by its ``equations``. If no
endpoint is configured, synthesis **fails closed** rather than fabricating
sources (issue #17).
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Protocol, TypedDict

from langgraph.graph import END, StateGraph
from pydantic import ValidationError

from .schemas import ResearchBrief


class ResearchConfigurationError(RuntimeError):
    """Raised when literature synthesis cannot run (no endpoint configured)."""


class SynthesisError(RuntimeError):
    """Raised when the research model does not return a usable brief payload."""


class Synthesizer(Protocol):
    """Structured-output literature synthesizer (Open Deep Research / LLM)."""

    def __call__(self, question: str, constraints: list[str]) -> dict:
        """Return a candidate brief payload (validated against ResearchBrief)."""
        ...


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
    """Fetch prior ``negative_constraint`` entries from Hindsight (fail-open recall)."""
    from .hindsight import HindsightClient, HindsightUnavailable

    existing = state.get("hindsight_constraints", [])
    try:
        client = HindsightClient.from_env()
        entries = client.recall_negative_constraints(task_id=state.get("brief_id", "brief-001"))
    except HindsightUnavailable:
        entries = []
    return {
        "hindsight_constraints": [*existing, *[e.get("content", "") for e in entries]],
        "retry_count": state.get("retry_count", 0),
    }


_LLM_SYSTEM_PROMPT = (
    "You are a scientific research synthesiser. Given the research question and any "
    "negative_constraints, return ONLY a JSON object matching this shape: "
    '{"brief_id", "research_question", "summary", "methodology_steps": [..], '
    '"equations": [{"symbol", "expression_plaintext", "variables", "tolerance_abs", '
    '"tolerance_rel", "citation_id", "invariant"}], "dataset_schemas": [{"dataset_name", '
    '"format", "columns", "invariants"}], "citations": [{"source_id", "title", "authors", '
    '"year", "excerpt"}], "negative_constraints": [..]}. '
    "Every citation_id used by an equation MUST appear in citations, and every "
    "citation must be a real, resolvable source (arXiv ID, DOI, PubMed ID or URL). "
    "Never invent sources. "
    "OPTIONAL 'invariant' on an equation makes the tolerance *executable* in the generated "
    "gate suite: {\"kind\": <kind>, \"entry_point\": <symbol to call>, \"args\": [literal "
    "arguments], ...}. Allowed kinds: approximates (needs \"expected\": literal result), "
    "conserves_total (sum(result) == sum(args[0])), conserves_row_totals (every returned row "
    "has the same total, == sum(args[0])), all_finite, all_non_negative. Choose the kind "
    "that matches the physics; omit 'invariant' when no kind fits -- a free-text tolerance "
    "is documentation only. Arguments and expected values must be JSON literals (numbers, "
    "lists), never code."
)


def llm_synthesizer(question: str, constraints: list[str]) -> dict:
    """Call an OpenAI-compatible endpoint for structured literature synthesis."""
    base_url = os.getenv("RESEARCH_LLM_BASE_URL", "").rstrip("/")
    api_key = os.getenv("RESEARCH_LLM_API_KEY", "")
    model = os.getenv("RESEARCH_LLM_MODEL", "")
    if not base_url or not api_key or not model:
        raise ResearchConfigurationError(
            "Literature synthesis requires RESEARCH_LLM_BASE_URL, RESEARCH_LLM_API_KEY "
            "and RESEARCH_LLM_MODEL; refusing to fabricate research sources."
        )
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": _LLM_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": "Research question: "
                + question
                + "\nNegative constraints to respect: "
                + "\n".join(constraints),
            },
        ],
        "response_format": {"type": "json_object"},
        "temperature": 0.2,
    }
    request = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:  # nosec B310
            body = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise SynthesisError(f"Literature synthesis call failed: {exc}") from exc
    try:
        content = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise SynthesisError(f"Unexpected synthesis response shape: {body!r}") from exc
    if isinstance(content, list):  # some providers return content blocks
        content = "".join(str(block.get("text", "")) for block in content)
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError as exc:
        raise SynthesisError(f"Synthesis content is not valid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise SynthesisError("Synthesis content is not a JSON object")
    return parsed


def memorize_available() -> bool:
    """True when a Memorilla compression service is configured (issue #49)."""
    from .memorilla import MemorillaClient

    return MemorillaClient.from_env().configured


def memorilla_synthesizer(question: str, constraints: list[str]) -> dict:
    """Structured synthesis via the Memorilla compression service (issue #49).

    Same payload contract as :func:`llm_synthesizer`, so the two are
    interchangeable in the research graph. Fail-closed: an unconfigured service
    or an unreachable/invalid response raises instead of returning a degraded
    brief (AGENTS.md rule 5).
    """
    from .memorilla import MemorillaClient, MemorillaUnavailable

    client = MemorillaClient.from_env()
    if not client.configured:
        raise ResearchConfigurationError(
            "Memorilla synthesis requires MEMORILLA_URL to point at the compression service."
        )
    try:
        result = client.compress(
            query=question,
            documents=constraints,
            system_prompt=_LLM_SYSTEM_PROMPT,
        )
    except MemorillaUnavailable as exc:
        raise SynthesisError(f"Memorilla synthesis failed: {exc}") from exc
    try:
        parsed = json.loads(result.text)
    except json.JSONDecodeError as exc:
        raise SynthesisError(f"Memorilla synthesis content is not valid JSON: {result.text[:200]}") from exc
    if not isinstance(parsed, dict):
        raise SynthesisError("Memorilla synthesis content is not a JSON object")
    return parsed


def default_synthesizer() -> Synthesizer:
    """Pick the synthesizer: Memorilla when configured, else the LLM endpoint."""
    return memorilla_synthesizer if memorize_available() else llm_synthesizer


def synthesize_literature(
    state: ResearchState, synthesizer: Synthesizer | None = None
) -> ResearchState:
    """Synthesize retrieved literature sources into a candidate ResearchBrief.

    ``synthesizer=None`` selects the default (Memorilla when configured, else
    the LLM endpoint); an explicit synthesizer is used verbatim, which is how
    the tests inject fixtures.
    """
    question = state["research_question"]
    brief_id = state.get("brief_id", "brief-001")
    constraints = state.get("hindsight_constraints", [])
    chosen = synthesizer if synthesizer is not None else default_synthesizer()

    payload = chosen(question, constraints)
    candidate = {
        "brief_id": brief_id,
        "research_question": question,
        "negative_constraints": constraints,
    }
    # All substantive content comes from the synthesizer; missing keys are
    # absent deliberately so schema validation fails closed instead of
    # silently substituting placeholder values (issue #17).
    for key in (
        "summary",
        "methodology_steps",
        "equations",
        "dataset_schemas",
        "citations",
    ):
        if key in payload:
            candidate[key] = payload[key]
    # Fields owned by the synthesizer override the local scaffolding; keys the
    # synthesizer did not provide are intentionally absent (fail-closed schema
    # validation rejects incomplete briefs rather than inventing values).
    for key in ("summary", "methodology_steps", "equations", "dataset_schemas", "citations"):
        if key in payload:
            candidate[key] = payload[key]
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


def build_research_graph(synthesizer: Synthesizer | None = None):
    """Compile the research graph.

    ``synthesizer=None`` (the default) selects the configured backend —
    Memorilla when ``MEMORILLA_URL`` is set, else the LLM endpoint. Passing a
    synthesizer explicitly overrides the selection (used by tests).
    """
    if synthesizer is None:
        synthesizer = default_synthesizer()
    graph = StateGraph(ResearchState)
    graph.add_node("recall_memory", recall_hindsight_constraints)
    graph.add_node("synthesize", lambda state: synthesize_literature(state, synthesizer))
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
    brief_id: str = "brief-001",
    brief_json: Path | None = None,
) -> ResearchBrief:
    """Run the LangGraph research graph and persist the validated brief.

    Returns the Pydantic-validated ``ResearchBrief`` and writes it to
    ``output_path`` (root ``research_brief.json`` by default) so that Phase 2.2
    and Phase 3 can consume it.

    ``brief_json`` selects deterministic lab mode: the brief is read from a file
    and schema-validated (fail-closed) instead of calling the research LLM.
    """
    if brief_json is not None:
        # Deterministic lab mode: the brief is supplied and schema-validated;
        # no synthesis call, no fabricated sources.
        brief = ResearchBrief.model_validate_json(brief_json.read_text(encoding="utf-8"))
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(brief.model_dump_json(indent=2), encoding="utf-8")
        return brief
    app = build_research_graph()
    result = app.invoke(
        {
            "brief_id": brief_id,
            "research_question": query,
        }
    )
    validated: ResearchBrief = result["validated_brief"]
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(validated.model_dump_json(indent=2), encoding="utf-8")
    return validated


if __name__ == "__main__":
    app = build_research_graph()
    result = app.invoke(
        {
            "brief_id": "brief-001",
            "research_question": "Implement conservative 1D advection solver with CFL stability check",
        }
    )
    print(f"Validated brief saved: {result['validated_brief'].brief_id}")
