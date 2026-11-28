"""Hindsight memory client (bank_id: sci-pipeline).

Thin, dependency-free client over the Hindsight REST API. Env contract (one
canonical set, per ``AGENTS.md`` / ``docs/06``):

- ``HINDSIGHT_URL``      base URL of the Hindsight service
                          (default ``http://127.0.0.1:8888``; in-cluster use
                          ``http://hindsight-service.sci-pipeline:8888``, host
                          NodePort use ``http://127.0.0.1:<nodePort>``)
- ``HINDSIGHT_API_KEY``  bearer token (Podman/K8s secret key ``hindsight_api_key``)
- ``HINDSIGHT_BANK_ID``  memory bank (default ``sci-pipeline``)

.. note::

   The exact REST paths (``/v1/banks/<bank>/memories``) are the client's working
   assumption and are **not yet verified against a live Hindsight deployment**
   (issue #18). ``ENDPOINT_PATHS`` centralises them so a verified deployment can
   correct them in one place.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

DEFAULT_BASE_URL = "http://127.0.0.1:8888"
DEFAULT_BANK_ID = "sci-pipeline"

#: Centralised endpoint templates (verify against your Hindsight build).
ENDPOINT_PATHS = {
    "memories": "/v1/banks/{bank_id}/memories",
    "recall": "/v1/banks/{bank_id}/memories?task_id={task_id}",
}


class HindsightUnavailable(RuntimeError):
    """Raised when Hindsight cannot be reached or answers with a non-2xx status."""


@dataclass(frozen=True)
class HindsightEntry:
    """A memory entry stored in / recalled from Hindsight."""

    task_id: str
    category: str
    content: str
    metadata: dict[str, Any] = field(default_factory=dict)


class HindsightClient:
    """Minimal Hindsight REST client used by the research and failure paths."""

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        api_key: str = "",
        bank_id: str = DEFAULT_BANK_ID,
        timeout: float = 5.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.bank_id = bank_id
        self.timeout = timeout

    @classmethod
    def from_env(cls) -> HindsightClient:
        return cls(
            base_url=os.getenv("HINDSIGHT_URL", DEFAULT_BASE_URL),
            api_key=os.getenv("HINDSIGHT_API_KEY", ""),
            bank_id=os.getenv("HINDSIGHT_BANK_ID", DEFAULT_BANK_ID),
        )

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def _request(
        self,
        path_template: str,
        *,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
        **params: str,
    ) -> tuple[int, str]:
        url = self.base_url + path_template.format(bank_id=self.bank_id, **params)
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
            raise HindsightUnavailable(f"Hindsight unreachable at {url}: {exc}") from exc

    def retain(self, entry: HindsightEntry) -> bool:
        """Persist an entry; returns True on 2xx, raises on unreachable service."""
        status, _ = self._request(
            ENDPOINT_PATHS["memories"],
            method="POST",
            payload={
                "category": entry.category,
                "task_id": entry.task_id,
                "content": entry.content,
                "metadata": entry.metadata,
            },
        )
        return 200 <= status < 300

    def recall_negative_constraints(self, task_id: str) -> list[dict[str, Any]]:
        """Recall ``negative_constraint`` entries for a task (empty on none)."""
        status, body = self._request(ENDPOINT_PATHS["recall"], task_id=task_id)
        if not 200 <= status < 300 or not body:
            return []
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            return []
        if isinstance(payload, dict):
            payload = payload.get("memories", [])
        if not isinstance(payload, list):
            return []
        return [
            entry
            for entry in payload
            if isinstance(entry, dict) and entry.get("category") == "negative_constraint"
        ]
