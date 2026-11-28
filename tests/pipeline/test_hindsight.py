"""Tests for the Hindsight client and negative-constraint sink (#18)."""

from __future__ import annotations

import json
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from src.pipeline.failure_diagnostician import FailureDiagnosis, record_negative_constraint
from src.pipeline.hindsight import HindsightClient, HindsightEntry, HindsightUnavailable


class _Handler(BaseHTTPRequestHandler):
    received: ClassVar[list[tuple[str, str]]] = []
    status: ClassVar[int] = HTTPStatus.OK
    body: ClassVar[bytes] = (
        b'{"memories": [{"category": "negative_constraint", "task_id": "t", "content": "avoid NaN"}]}'
    )

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        payload = self.rfile.read(length).decode("utf-8")
        type(self).received.append(("POST", payload))
        self.send_response(type(self).status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(type(self).body)))
        self.end_headers()
        self.wfile.write(type(self).body)

    def do_GET(self) -> None:
        type(self).received.append(("GET", self.path))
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
    _Handler.body = (
        b'{"memories": [{"category": "negative_constraint", "task_id": "t", '
        b'"content": "avoid NaN"}]}'
    )
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    thread.join(timeout=5)


def _client(base_url: str, key: str = "secret") -> HindsightClient:
    return HindsightClient(base_url=base_url, api_key=key, bank_id="sci-pipeline", timeout=5)


def test_retain_success_records(server: tuple[ThreadingHTTPServer, str]) -> None:
    _, base = server
    assert _client(base).retain(
        HindsightEntry(task_id="t", category="negative_constraint", content="c")
    )
    method, payload = _Handler.received[0]
    assert method == "POST"
    assert json.loads(payload)["content"] == "c"


def test_retain_non_2xx_returns_false(server: tuple[ThreadingHTTPServer, str]) -> None:
    _Handler.status = HTTPStatus.INTERNAL_SERVER_ERROR
    _Handler.body = b"boom"
    _, base = server
    assert (
        _client(base).retain(
            HindsightEntry(task_id="t", category="negative_constraint", content="c")
        )
        is False
    )


def test_recall_returns_negative_constraints(server: tuple[ThreadingHTTPServer, str]) -> None:
    _, base = server
    entries = _client(base).recall_negative_constraints("t")
    assert entries and entries[0]["content"] == "avoid NaN"
    assert _Handler.received[0][1].endswith("task_id=t")


def test_unreachable_service_raises() -> None:
    with pytest.raises(HindsightUnavailable):
        HindsightClient(base_url="http://127.0.0.1:1", api_key="k", timeout=1).retain(
            HindsightEntry(task_id="t", category="negative_constraint", content="c")
        )


def _diagnosis() -> FailureDiagnosis:
    return FailureDiagnosis(
        task_id="task-01-solver",
        attempt=1,
        category="STATIC_TYPE",
        summary="s",
        repair_instructions="r",
        negative_constraint_entry="n",
    )


def test_record_constraint_uses_hindsight(
    server: tuple[ThreadingHTTPServer, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, base = server
    monkeypatch.setenv("HINDSIGHT_URL", base)
    monkeypatch.setenv("HINDSIGHT_API_KEY", "secret")
    sink = record_negative_constraint(_diagnosis(), log_path=tmp_path / "nc.jsonl")
    assert sink == "hindsight"
    assert not (tmp_path / "nc.jsonl").exists()


def test_record_constraint_falls_back_to_jsonl_on_5xx(
    server: tuple[ThreadingHTTPServer, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _Handler.status = HTTPStatus.INTERNAL_SERVER_ERROR
    _Handler.body = b"boom"
    _, base = server
    monkeypatch.setenv("HINDSIGHT_URL", base)
    monkeypatch.setenv("HINDSIGHT_API_KEY", "secret")
    log = tmp_path / "nc.jsonl"
    sink = record_negative_constraint(_diagnosis(), log_path=log)
    assert sink == "jsonl"
    record = json.loads(log.read_text(encoding="utf-8").splitlines()[0])
    assert record["type"] == "negative_constraint"
    assert record["task_id"] == "task-01-solver"


def test_record_constraint_falls_back_when_unconfigured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("HINDSIGHT_API_KEY", raising=False)
    log = tmp_path / "nc.jsonl"
    assert record_negative_constraint(_diagnosis(), log_path=log) == "jsonl"
    assert log.exists()
