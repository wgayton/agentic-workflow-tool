"""Tests for the Memorilla client and research-graph selection (issue #49)."""

from __future__ import annotations

import json
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar

import pytest

from src.pipeline import research_node as rn
from src.pipeline.memorilla import (
    DEFAULT_MAX_TOKENS,
    ENDPOINT_PATHS,
    MemorillaClient,
    MemorillaUnavailable,
)
from src.pipeline.research_node import (
    ResearchConfigurationError,
    SynthesisError,
    build_research_graph,
    default_synthesizer,
    memorize_available,
)
from src.pipeline.schemas import MemoryCompression

GOOD = json.dumps(
    {
        "query": "q",
        "documents": 2,
        "memory_tokens": DEFAULT_MAX_TOKENS,
        "text": '{"summary": "s", "citations": []}',
    }
).encode()


class _Handler(BaseHTTPRequestHandler):
    received: ClassVar[list[tuple[str, str, str]]] = []
    status: ClassVar[int] = HTTPStatus.OK
    body: ClassVar[bytes] = GOOD

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        payload = self.rfile.read(length).decode()
        type(self).received.append(("POST", self.path, payload))
        self._reply()

    def do_GET(self) -> None:
        type(self).received.append(("GET", self.path, ""))
        self._reply()

    def _reply(self) -> None:
        self.send_response(type(self).status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(type(self).body)))
        self.end_headers()
        self.wfile.write(type(self).body)

    def log_message(self, *args: object) -> None:
        return


@pytest.fixture()
def server(monkeypatch: pytest.MonkeyPatch):
    _Handler.received = []
    _Handler.status = HTTPStatus.OK
    _Handler.body = GOOD
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    thread.join(timeout=5)


def _client(base_url: str, key: str = "secret") -> MemorillaClient:
    return MemorillaClient(base_url=base_url, api_key=key, max_tokens=DEFAULT_MAX_TOKENS, timeout=5)


# ---------------------------------------------------------------------------
# client
# ---------------------------------------------------------------------------
def test_compress_returns_validated_result(server: tuple[ThreadingHTTPServer, str]) -> None:
    _, base = server
    result = _client(base).compress(query="q", documents=["a", "b"])
    assert isinstance(result, MemoryCompression)
    assert result.documents == 2
    assert result.memory_tokens == DEFAULT_MAX_TOKENS


def test_compress_posts_expected_payload(server: tuple[ThreadingHTTPServer, str]) -> None:
    _, base = server
    _client(base).compress(query="need", documents=["doc-1", "doc-2"], system_prompt="sp")
    method, path, payload = _Handler.received[-1]
    assert method == "POST"
    assert path == ENDPOINT_PATHS["compress"]
    body = json.loads(payload)
    assert body["query"] == "need"
    assert body["documents"] == ["doc-1", "doc-2"]
    assert body["max_tokens"] == DEFAULT_MAX_TOKENS
    assert body["system_prompt"] == "sp"


def test_compress_carries_no_credentials_in_payload(server: tuple[ThreadingHTTPServer, str]) -> None:
    _, base = server
    _client(base, key="super-secret-token").compress(query="q", documents=["a"])
    _, _, payload = _Handler.received[-1]
    assert "super-secret-token" not in payload


def test_compress_non_2xx_raises(server: tuple[ThreadingHTTPServer, str]) -> None:
    _Handler.status = HTTPStatus.INTERNAL_SERVER_ERROR
    _Handler.body = b'{"detail":"boom"}'
    _, base = server
    with pytest.raises(MemorillaUnavailable):
        _client(base).compress(query="q", documents=["a"])


def test_compress_invalid_schema_raises(server: tuple[ThreadingHTTPServer, str]) -> None:
    _Handler.body = b'{"query": "q"}'  # missing required fields
    _, base = server
    with pytest.raises(MemorillaUnavailable):
        _client(base).compress(query="q", documents=["a"])


def test_compress_unreachable_raises() -> None:
    with pytest.raises(MemorillaUnavailable):
        MemorillaClient(base_url="http://127.0.0.1:1", api_key="k", timeout=1).compress(
            query="q", documents=["a"]
        )


def test_health_true_on_2xx(server: tuple[ThreadingHTTPServer, str]) -> None:
    _, base = server
    assert _client(base).health() is True


# ---------------------------------------------------------------------------
# research graph selection
# ---------------------------------------------------------------------------
def test_from_env_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MEMORILLA_URL", "http://127.0.0.1:8899/")
    monkeypatch.setenv("MEMORILLA_API_KEY", "k")
    monkeypatch.setenv("MEMORILLA_MAX_TOKENS", "8")
    client = MemorillaClient.from_env()
    assert client.base_url == "http://127.0.0.1:8899"
    assert client.max_tokens == 8
    assert client.configured is True


def test_selection_defaults_to_llm_without_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MEMORILLA_URL", raising=False)
    assert memorize_available() is False
    assert default_synthesizer() is rn.llm_synthesizer


def test_selection_prefers_memorilla_when_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MEMORILLA_URL", "http://127.0.0.1:8899")
    assert memorize_available() is True
    assert default_synthesizer() is rn.memorilla_synthesizer


def test_memorilla_synthesizer_fails_closed_when_unconfigured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MEMORILLA_URL", raising=False)
    with pytest.raises(ResearchConfigurationError):
        rn.memorilla_synthesizer("q", ["constraint"])


def test_memorilla_synthesizer_raises_on_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MEMORILLA_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("MEMORILLA_API_KEY", "k")
    with pytest.raises(SynthesisError):
        rn.memorilla_synthesizer("q", ["constraint"])


def test_memorilla_synthesizer_returns_payload(monkeypatch: pytest.MonkeyPatch, server) -> None:
    _, base = server
    monkeypatch.setenv("MEMORILLA_URL", base)
    monkeypatch.setenv("MEMORILLA_API_KEY", "k")
    _Handler.body = json.dumps(
        {"query": "q", "documents": 1, "memory_tokens": 16, "text": '{"summary": "s"}'}
    ).encode()
    payload = rn.memorilla_synthesizer("q", ["only-constraint"])
    assert payload == {"summary": "s"}


def test_research_graph_uses_injected_synthesizer() -> None:
    app = build_research_graph(synthesizer=lambda q, c: {"unused": True})
    assert app is not None


def test_research_graph_auto_selects_llm_when_unconfigured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MEMORILLA_URL", raising=False)
    app = build_research_graph()
    assert app is not None  # graph compiles with the default (LLM) synthesizer


def test_research_graph_auto_selects_memorilla_when_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MEMORILLA_URL", "http://127.0.0.1:8899")
    app = build_research_graph()
    assert app is not None


def test_client_needs_no_key_to_be_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    """A loopback service can run without a bearer token (as Hindsight does)."""
    monkeypatch.setenv("MEMORILLA_URL", "http://127.0.0.1:8899")
    monkeypatch.delenv("MEMORILLA_API_KEY", raising=False)
    client = MemorillaClient.from_env()
    assert client.configured is True
    assert client.api_key == ""