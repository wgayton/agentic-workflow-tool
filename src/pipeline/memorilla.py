"""Memorilla client — latent semantic memory compression for prompt-bound phases.

Memorilla ("Memorilla: Latent Semantic Memory for LLMs", Stanford SNAP lab,
arXiv:2610.21375, Apache-2.0) reads an *entire document collection* and emits a
fixed budget of query-dependent memory tokens that a **frozen** LLM consumes.
Upstream ships no HTTP API, so this client talks to the thin wrapper in
``container/memorilla-service/`` — the wire contract below is ours and is
documented in ``docs/07_Memorilla_Integration.md``.

Env contract (same canonical style as ``src/pipeline/hindsight.py``):

- ``MEMORILLA_URL``        base URL of the compression service
                           (default ``http://127.0.0.1:8899``)
- ``MEMORILLA_API_KEY``    bearer token (Podman secret ``memorilla_api_key``)
- ``MEMORILLA_MAX_TOKENS`` memory-token budget handed to the frozen LLM
                           (default ``16`` — the paper's QA setting; agent
                           history uses 8)
- ``MEMORILLA_TIMEOUT``    per-request timeout in seconds (default ``60``)

.. note::

    Memorilla must never appear inside the deterministic gate path
    (AGENTS.md rule 3): no network, GPU or model call may be part of offline
    verification. It only serves the prompt-bound phases (research synthesis,
    implement feedback), exactly like the research LLM does.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from src.pipeline.schemas import MemoryCompression

DEFAULT_BASE_URL = "http://127.0.0.1:8899"
DEFAULT_MAX_TOKENS = 16
#: CPU inference of Qwen3-8B takes minutes, and the first call may also download
#: ~25 GB of weights, so the default timeout is deliberately generous.
DEFAULT_TIMEOUT = 900.0

#: Centralised endpoint templates for the wrapper in container/memorilla-service.
#: These are OUR service contract — upstream Memorilla exposes no REST API.
ENDPOINT_PATHS = {
    "health": "/health",
    "answer": "/v1/answer",
    "compress": "/v1/compress",
}


class MemorillaUnavailable(RuntimeError):
    """Raised when the compression service cannot be reached or answers non-2xx."""


@dataclass(frozen=True)
class MemorillaClient:
    """Minimal client for the Memorilla compression service."""

    base_url: str = DEFAULT_BASE_URL
    api_key: str = ""
    max_tokens: int = DEFAULT_MAX_TOKENS
    timeout: float = DEFAULT_TIMEOUT
    #: True only when ``MEMORILLA_URL`` was set explicitly: the loopback default
    #: alone must not silently reroute the pipeline (see ``configured``).
    explicit: bool = False

    @classmethod
    def from_env(cls) -> MemorillaClient:
        url = os.getenv("MEMORILLA_URL", "").rstrip("/")
        return cls(
            base_url=url or DEFAULT_BASE_URL,
            api_key=os.getenv("MEMORILLA_API_KEY", ""),
            max_tokens=int(os.getenv("MEMORILLA_MAX_TOKENS", str(DEFAULT_MAX_TOKENS))),
            timeout=float(os.getenv("MEMORILLA_TIMEOUT", str(DEFAULT_TIMEOUT))),
            explicit=bool(url),
        )

    @property
    def configured(self) -> bool:
        """True only when a service URL is explicitly configured.

        Without this the pipeline would silently switch synthesis backends just
        because the default URL happens to be non-empty.
        """
        return self.explicit and bool(self.base_url)

    def _request(
        self,
        path_template: str,
        *,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, str]:
        url = self.base_url + path_template
        headers = {"Accept": "application/json"}
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # nosec B310
                return int(response.status), response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace") if exc.fp else ""
            return int(exc.code), body
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise MemorillaUnavailable(f"Memorilla unreachable at {url}: {exc}") from exc

    def health(self) -> bool:
        """True when the service reports healthy."""
        status, _ = self._request(ENDPOINT_PATHS["health"])
        return 200 <= status < 300

    def compress(
        self,
        query: str,
        documents: Sequence[str],
        *,
        system_prompt: str | None = None,
    ) -> MemoryCompression:
        """Compress ``documents`` into memory tokens for ``query``.

        Returns a schema-validated :class:`MemoryCompression`. Raises
        :class:`MemorillaUnavailable` when the service cannot be reached, and
        when the response cannot be validated against the schema — callers must
        treat both as failures, never as an empty result.
        """
        payload: dict[str, Any] = {
            "query": query,
            "documents": list(documents),
            "max_tokens": self.max_tokens,
        }
        if system_prompt is not None:
            payload["system_prompt"] = system_prompt
        status, body = self._request(
            ENDPOINT_PATHS["compress"],
            method="POST",
            payload=payload,
        )
        if not 200 <= status < 300 or not body:
            raise MemorillaUnavailable(
                f"Memorilla {ENDPOINT_PATHS['compress']} returned {status}: {body[:300]}"
            )
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError as exc:
            raise MemorillaUnavailable(f"Memorilla returned non-JSON body: {body[:200]}") from exc
        if not isinstance(parsed, dict):
            raise MemorillaUnavailable(f"Memorilla returned a non-object body: {body[:200]}")
        try:
            return MemoryCompression.model_validate(parsed)
        except ValueError as exc:  # pydantic ValidationError
            raise MemorillaUnavailable(f"Memorilla response failed schema: {exc}") from exc