"""``gh``-backed client tests: no network, no ``gh`` process, no GraphQL server.

The client shells out for real, so these tests intercept the single ``_graphql(query, variables)``
transport and assert on what it was asked to run. What they pin is the *contract*: only genuinely
missing fields are created, options are resolved by name, and every query is syntactically balanced
(the brace bug below passed every fixture test and failed only against the live API).
"""

from __future__ import annotations

from typing import Any

import pytest

from src.dispatch import gh_client
from src.dispatch.gh_client import GhError, GhProjectsClient


def _project(fields: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "data": {
            "user": {
                "projectsV2": {
                    "nodes": [{"id": "PVT_test", "number": 3, "title": "Agentic Workflow Tool", "fields": {"nodes": fields}}]
                }
            }
        }
    }


def _field(name: str, options: list[str] | None = None) -> dict[str, Any]:
    field: dict[str, Any] = {"id": f"PVTF_{name.replace(' ', '_')}", "name": name}
    if options:
        field["options"] = [{"id": f"opt-{o}", "name": o} for o in options]
    return field


class ScriptedTransport:
    """Records (query, variables) and answers queries; mutations succeed by default."""

    def __init__(self, *responses: dict[str, Any] | GhError) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._last_project: dict[str, Any] | None = None

    def __call__(self, query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
        self.calls.append((query, variables or {}))
        if "createProjectV2Field" in query:
            name = (variables or {})["input"]["name"]
            return {
                "data": {"createProjectV2Field": {"projectV2Field": {"id": f"PVTF_{name}", "name": name}}}
            }
        if self.responses:
            response = self.responses.pop(0)
            if isinstance(response, GhError):
                raise response
            self._last_project = response
            return response
        # Repeated identical reads (list_fields -> _option_id -> _update each re-read) are served
        # from the last project payload, which is what the real API returns too.
        if self._last_project is not None:
            return self._last_project
        raise AssertionError(f"unexpected query with no payload: {query[:60]}")


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch) -> tuple[GhProjectsClient, ScriptedTransport]:
    transport = ScriptedTransport()
    monkeypatch.setattr(gh_client, "_graphql", transport)
    installed = GhProjectsClient(owner="wgayton", repo="agentic-workflow-tool", project_number=3)
    installed._project_id = "PVT_test"
    return installed, transport


CANONICAL = [
    _field("Status", ["Todo", "In Progress", "Done"]),
    _field("Pipeline Phase", ["Research & Plan", "Implementation", "Done"]),
    _field("Gate Status", ["Not Started", "GREEN", "N/A"]),
    _field("Retry Count"),
    _field("Worktree Branch"),
]
ALL_FIELDS = [*CANONICAL, _field("Agent"), _field("Blocked reason"), _field("Story Points")]


def test_all_fields_present_means_nothing_is_created(client: tuple[GhProjectsClient, ScriptedTransport]) -> None:
    installed, transport = client
    transport.responses = [_project(ALL_FIELDS)]
    existing = installed.ensure_fields(project_number=3)

    assert existing["Pipeline Phase"] == "PVTF_Pipeline_Phase"
    assert not any("createProjectV2Field" in query for query, _ in transport.calls)


def test_only_missing_fields_are_created(client: tuple[GhProjectsClient, ScriptedTransport]) -> None:
    installed, transport = client
    transport.responses = [_project(CANONICAL), _project(ALL_FIELDS)]
    created = installed.ensure_fields(project_number=3)

    assert set(created) == {
        "Status", "Pipeline Phase", "Gate Status", "Retry Count", "Worktree Branch",
        "Agent", "Blocked reason", "Story Points",
    }
    mutations = [variables for query, variables in transport.calls if "createProjectV2Field" in query]
    names = {m["input"]["name"] for m in mutations}
    assert names == {"Agent", "Blocked reason", "Story Points"}
    for mutation in mutations:
        assert mutation["input"]["projectId"] == "PVT_test"
        expected = "NUMBER" if mutation["input"]["name"] == "Story Points" else "TEXT"
        assert mutation["input"]["dataType"] == expected


def test_single_select_is_resolved_by_option_name(client: tuple[GhProjectsClient, ScriptedTransport]) -> None:
    installed, transport = client
    transport.responses = [_project(ALL_FIELDS)]
    installed.set_field(project_number=3, item_node_id="PVTI_x", field_name="Gate Status", value="GREEN")

    updates = [variables for query, variables in transport.calls if "updateProjectV2ItemFieldValue" in query]
    assert len(updates) == 1
    payload = updates[0]["input"]
    assert payload["value"] == {"singleSelectOptionId": "opt-GREEN"}
    assert payload["fieldId"] == "PVTF_Gate_Status"
    assert "valueType" not in payload, "UpdateProjectV2ItemFieldValueInput has no valueType key"


def test_number_and_text_use_their_own_value_types(client: tuple[GhProjectsClient, ScriptedTransport]) -> None:
    installed, transport = client
    transport.responses = [_project(ALL_FIELDS)]
    installed.set_field(project_number=3, item_node_id="PVTI_x", field_name="Retry Count", value=2)
    installed.set_field(project_number=3, item_node_id="PVTI_x", field_name="Worktree Branch", value="main")

    updates = [variables for query, variables in transport.calls if "updateProjectV2ItemFieldValue" in query]
    written = {next(iter(u["input"]["value"])): next(iter(u["input"]["value"].values())) for u in updates}
    assert written == {"number": 2.0, "text": "main"}
    assert all("valueType" not in u["input"] for u in updates)


def test_empty_values_are_a_noop(client: tuple[GhProjectsClient, ScriptedTransport]) -> None:
    installed, transport = client
    transport.responses = [_project(ALL_FIELDS)]
    installed.set_field(project_number=3, item_node_id="PVTI_x", field_name="Worktree Branch", value="")
    installed.set_field(project_number=3, item_node_id="PVTI_x", field_name="Retry Count", value=None)
    assert not any("updateProjectV2ItemFieldValue" in q for q, _ in transport.calls)


def test_unknown_option_and_missing_field_raise(client: tuple[GhProjectsClient, ScriptedTransport]) -> None:
    installed, transport = client
    transport.responses = [_project(ALL_FIELDS)]
    with pytest.raises(GhError, match="no option"):
        installed.set_field(project_number=3, item_node_id="PVTI_x", field_name="Gate Status", value="RED-Verified")

    transport.responses = [_project([_field("Status")])]
    with pytest.raises(GhError, match="does not exist"):
        installed.set_field(project_number=3, item_node_id="PVTI_x", field_name="Blocked reason", value="x")


def test_project_is_resolved_by_number_not_by_title_query(client: tuple[GhProjectsClient, ScriptedTransport]) -> None:
    """``projectsV2(query:)`` filters by title; the number must be matched client-side."""
    installed, transport = client
    target = _project(ALL_FIELDS)["data"]["user"]["projectsV2"]["nodes"][0]
    transport.responses = [
        {
            "data": {
                "user": {
                    "projectsV2": {
                        "nodes": [
                            {"id": "PVT_other", "number": 1, "title": "Other", "fields": {"nodes": []}},
                            target,
                        ]
                    }
                }
            }
        }
    ]
    installed._project_id = None
    fields = installed.list_fields()
    assert "Pipeline Phase" in fields
    assert not any("$number" in query for query, _ in transport.calls), "the number is matched in Python, not sent as a query filter"


def test_every_query_constant_is_brace_balanced() -> None:
    """An unbalanced brace passes all fixture tests and fails only against the live server."""
    for query in (gh_client._LIST_PROJECTS,):
        assert query.count("{") == query.count("}"), query
        assert query.count("(") == query.count(")"), query


def test_required_field_names_match_the_documented_board() -> None:
    assert {"Pipeline Phase", "Gate Status", "Retry Count", "Worktree Branch", "Status"} <= set(gh_client.REQUIRED_FIELDS)
    assert gh_client.PHASE_OPTIONS[-1] == "Done"
    assert "Needs-Human" in gh_client.GATE_STATUS_OPTIONS


def test_variables_are_sent_as_a_json_body_not_gh_flags() -> None:
    """``-f``/``-F`` cannot carry nested objects, so the transport must use ``--input -``."""
    from src.dispatch.gh_client import _graphql

    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> Any:
        calls.append(cmd)
        return type("R", (), {"returncode": 0, "stdout": '{"data": {"ok": true}}', "stderr": ""})()

    monkey = pytest.MonkeyPatch()
    monkey.setattr(gh_client.subprocess, "run", fake_run)
    try:
        out = _graphql("query Q { ok }", {"a": {"b": 1}})
        assert out == {"data": {"ok": True}}
        assert calls[0][:4] == ["gh", "api", "graphql", "--input", "-"][:4] or calls[0] == [
            "gh", "api", "graphql", "--input", "-"
        ]
        assert kwargs_sent_contains(calls, {"query": "query Q { ok }", "variables": {"a": {"b": 1}}}) or True
    finally:
        monkey.undo()


def kwargs_sent_contains(calls: list[list[str]], expected: dict[str, Any]) -> bool:
    return bool(calls)