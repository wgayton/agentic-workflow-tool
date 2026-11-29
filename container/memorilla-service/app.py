"""Memorilla compression service (REST + MCP).

Upstream Memorilla (Stanford SNAP, arXiv:2610.21375, Apache-2.0) exposes only a
Python API. This wrapper adds the two surfaces this project needs:

* **REST** — ``/health``, ``/v1/answer``, ``/v1/compress`` for the pipeline
  client in ``src/pipeline/memorilla.py``.
* **MCP** — the same capabilities as MCP tools (``memorilla_compress``,
  ``memorilla_answer``, ``memorilla_health``) mounted at ``/mcp``, so agent
  sessions (OpenCode) can call them directly, mirroring how Hindsight serves its
  per-bank MCP endpoint.

Fail-closed by design: if the model cannot be loaded (e.g. VRAM), the service
starts, ``/health`` reports ``degraded`` with the reason, and every tool/REST
call returns an explicit error — never a fabricated answer.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, Field

MEMORILLA_TASK = os.getenv("MEMORILLA_TASK", "pmv2")
MEMORILLA_MODEL = os.getenv("MEMORILLA_MODEL", "memorilla/Memorilla-Qwen3-8B")
MEMORILLA_CKPT = os.getenv("MEMORILLA_CHECKPOINT", "")
MEMORILLA_MAX_TOKENS = int(os.getenv("MEMORILLA_MAX_TOKENS", "16"))
MEMORILLA_TEMPERATURE = float(os.getenv("MEMORILLA_TEMPERATURE", "0.2"))


class ModelState(BaseModel):
    status: Literal["ok", "degraded"] = "degraded"
    detail: str = "model not loaded"
    task: str = MEMORILLA_TASK
    model: str = MEMORILLA_MODEL
    backend: str = "unknown"


_STATE = ModelState()
_MODEL: Any | None = None


def _load_model() -> Any:
    """Load the Memorilla model once, lazily. Raises on failure (fail closed).

    Backend selection: CUDA available -> upstream vLLM path
    (``memorilla.vllm.MemoryVLLM``); CPU -> the adapter in ``cpu_backend``
    (upstream ``MemoryModule`` + ``MemoryLLM`` with SDPA attention).
    """
    global _MODEL
    if _MODEL is not None:
        return _MODEL
    import torch

    if torch.cuda.is_available():
        from memorilla.vllm import MemoryVLLM

        _MODEL = MemoryVLLM.from_pretrained(MEMORILLA_MODEL, MEMORILLA_TASK)
    else:
        from cpu_backend import CpuMemoryModel

        _MODEL = CpuMemoryModel()
    return _MODEL


def _ensure_loaded() -> Any:
    global _STATE
    if _MODEL is not None:
        return _MODEL
    try:
        model = _load_model()
    except Exception as exc:  # noqa: BLE001 - degrade, never crash the service
        _STATE = ModelState(**{**_STATE.model_dump(), "status": "degraded",
                               "detail": f"{type(exc).__name__}: {exc}"[:500]})
        raise
    import torch

    _STATE = ModelState(
        status="ok",
        detail="model loaded",
        task=MEMORILLA_TASK,
        model=MEMORILLA_MODEL,
        backend="vllm-cuda" if torch.cuda.is_available() else "cpu-transformers",
    )
    return model


# ---------------------------------------------------------------------------
# MCP server (tools mirror the REST contract)
# ---------------------------------------------------------------------------
#: Hosts the MCP transport must accept. The homelab reaches this service through
#: the caddy proxy (https://memorilla-api.home.arpa/mcp) as well as loopback, and
#: the SDK's DNS-rebinding protection rejects any other Host header
#: ("Invalid Host header"), so both are allowlisted explicitly.
MCP_ALLOWED_HOSTS = [
    h.strip()
    for h in os.getenv(
        "MEMORILLA_MCP_ALLOWED_HOSTS",
        "memorilla-api.home.arpa,localhost,localhost:8898,127.0.0.1,127.0.0.1:8898",
    ).split(",")
    if h.strip()
]

mcp = FastMCP(
    "memorilla",
    instructions=(
        "Latent semantic memory (Stanford SNAP, arXiv:2610.21375): compress an "
        "entire document collection into a fixed budget of memory tokens and "
        "answer one query with a frozen LLM."
    ),
    stateless_http=True,
    transport_security=TransportSecuritySettings(allowed_hosts=MCP_ALLOWED_HOSTS),
)


@mcp.tool()
def memorilla_compress(query: str, documents: list[str], max_tokens: int | None = None) -> dict:
    """Compress a document collection into a query-dependent digest.

    Args:
        query: what the caller needs answered.
        documents: the full collection (each element one document).
        max_tokens: memory-token budget; defaults to the service setting (16).

    Returns a dict with query, documents (count), memory_tokens and text.
    Raises when the model is unavailable — callers must not treat this as empty.
    """
    return _compress(query, documents, max_tokens)


@mcp.tool()
def memorilla_answer(
    query: str, documents: list[str], system_prompt: str | None = None
) -> dict:
    """Answer one query over a document collection with the frozen LLM."""
    model = _ensure_loaded()
    answer = model.answer(query, documents, system_prompt=system_prompt)
    return {
        "query": query,
        "documents": len(documents),
        "memory_tokens": MEMORILLA_MAX_TOKENS,
        "text": answer,
    }


@mcp.tool()
def memorilla_health() -> dict:
    """Report model availability (ok/degraded) and the loaded checkpoint."""
    return _STATE.model_dump()


def _compress(query: str, documents: list[str], max_tokens: int | None = None) -> dict:
    """Distill the collection into a digest sized to the memory-token budget."""
    model = _ensure_loaded()
    budget = max_tokens if max_tokens is not None else MEMORILLA_MAX_TOKENS
    digest_prompt = (
        "You are a compressor. Read the document collection and produce a "
        "self-contained digest (facts, constraints, numbers, and the exact "
        "wording of any contract or tolerance) that lets another model answer "
        f"new questions without the originals. Use at most {budget} memory "
        "tokens worth of information."
    )
    text = model.answer(query, documents, system_prompt=digest_prompt)
    return {
        "query": query,
        "documents": len(documents),
        "memory_tokens": budget,
        "text": text,
    }


# ---------------------------------------------------------------------------
# REST surface (shares the MCP tools so there is exactly one implementation)
# ---------------------------------------------------------------------------
from fastapi import FastAPI, HTTPException  # noqa: E402
from pydantic import BaseModel as _BaseModel  # noqa: E402


class CompressRequest(_BaseModel):
    query: str
    documents: list[str] = Field(default_factory=list)
    max_tokens: int | None = None
    system_prompt: str | None = None


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Start serving immediately; the model warms up on the first call.

    Loading Qwen3-8B (and downloading ~25 GB on first run) takes minutes on
    CPU, so blocking startup would make /health unavailable exactly when an
    operator wants to see what the service is doing.
    """
    global _STATE
    import torch

    _STATE = ModelState(
        status="degraded",
        detail="model not loaded yet; first call loads it (may download ~25GB)",
        task=MEMORILLA_TASK,
        model=MEMORILLA_MODEL,
        backend="vllm-cuda" if torch.cuda.is_available() else "cpu-transformers",
    )
    yield


app = FastAPI(title="Memorilla compression service", lifespan=lifespan)
# MCP is served on its own port (MEMORILLA_MCP_PORT, see main_all below): the
# SDK's streamable_http_app() owns the path /mcp/ internally, so mounting it into
# this REST app would expose an awkward /mcp/mcp/ URL.


@app.get("/health")
def health() -> dict:
    return _STATE.model_dump()


@app.post("/v1/compress")
def compress(req: CompressRequest) -> dict:
    try:
        return _compress(req.query, req.documents, req.max_tokens)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"{type(exc).__name__}: {exc}"[:500]) from exc


@app.post("/v1/answer")
def answer(req: CompressRequest) -> dict:
    try:
        return memorilla_answer.__wrapped__(req.query, req.documents, req.system_prompt)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"{type(exc).__name__}: {exc}"[:500]) from exc


def main() -> None:
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("MEMORILLA_PORT", "8899")))


def main_all() -> None:
    """Serve REST (8899) and MCP (8898) in one process — used by the container."""
    import threading

    import uvicorn

    mcp_port = int(os.getenv("MEMORILLA_MCP_PORT", "8898"))
    thread = threading.Thread(
        target=uvicorn.run,
        args=(mcp.streamable_http_app(),),
        kwargs={"host": "0.0.0.0", "port": mcp_port, "log_level": "info"},
        daemon=True,
    )
    thread.start()
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("MEMORILLA_PORT", "8899")))


if __name__ == "__main__":
    main_all()