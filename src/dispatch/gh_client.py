"""``gh``-backed :class:`~src.dispatch.github_projects.ProjectsClient`.

The last mile of SD-5: the projection was only testable against fixtures until the real GitHub
surface existed. Every operation goes through one transport, ``gh api graphql --input -`` with a
JSON body, because ``gh``'s ``-f``/``-F`` flags cannot carry a nested variable
(``CreateProjectV2FieldInput`` and friends are nested) and ``-f`` sends every value as a plain
string.

Three real-API-only bugs are documented in the code because fixtures cannot catch them:

* ``projectsV2(query:)`` filters by **title**, not number — passing the number returns nothing;
  projects are listed and matched on ``number`` client-side.
* ``createProjectV2Field`` returns its payload as ``projectV2Field``, not ``field``.
* An unbalanced brace in a query string passes every fixture test and fails only at runtime, so the
  query constants are also brace-checked in the tests.

Field values are set **by option name**, never by a hard-coded option id: ids are per-field and
opaque, names are the documented vocabulary (``docs/06`` canonical vocabulary, ``docs/08`` §7).
``GH_TOKEN`` comes from the environment (``AGENTS.md`` rule 6 — never the repo).
"""

from __future__ import annotations

import json
import subprocess
from typing import Any

from src.dispatch.github_projects import (
    AGENT_FIELD,
    BLOCKED_FIELD,
    BRANCH_FIELD,
    RETRY_FIELD,
    STATUS_FIELD,
    STORY_POINTS_FIELD,
)

#: Fields the dispatch plane needs, with the type the projection writes. ``Pipeline Phase`` and
#: ``Gate Status`` are single-selects whose option vocabulary is fixed by ``docs/06``.
REQUIRED_FIELDS: dict[str, str] = {
    STATUS_FIELD: "single_select",
    "Pipeline Phase": "single_select",
    "Gate Status": "single_select",
    RETRY_FIELD: "number",
    BRANCH_FIELD: "text",
    AGENT_FIELD: "text",
    BLOCKED_FIELD: "text",
    STORY_POINTS_FIELD: "number",
}

SELECT_FIELDS: frozenset[str] = frozenset({STATUS_FIELD, "Pipeline Phase", "Gate Status"})
NUMBER_FIELDS: frozenset[str] = frozenset({RETRY_FIELD, STORY_POINTS_FIELD})

#: The documented option vocabulary, used only when a select field must be created. Values already
#: on the board are left untouched.
PHASE_OPTIONS: list[str] = [
    "Research & Plan",
    "Spec & Gate Contract",
    "Red-Phase Gate Authoring",
    "Implementation",
    "Verify",
    "Infrastructure",
    "Chore",
    "Done",
]
GATE_STATUS_OPTIONS: list[str] = [
    "Not Started",
    "Phase Isolation",
    "RED-Verified",
    "GREEN",
    "Needs-Human",
    "N/A",
]
STATUS_OPTIONS: list[str] = ["Todo", "In Progress", "Done"]

_PROJECT_FIELDS = (
    "id number title fields(first: 40) {"
    " nodes { ... on ProjectV2Field { id name }"
    " ... on ProjectV2SingleSelectField { id name options { id name } } } }"
)
_LIST_PROJECTS = f"query ListProjects($login: String!) {{ user(login: $login) {{ projectsV2(first: 20) {{ nodes {{ {_PROJECT_FIELDS} }} }} }} }}"


class GhError(RuntimeError):
    """Raised when a ``gh`` call fails."""


def _graphql(query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run one GraphQL operation through ``gh api graphql --input -``."""
    body = json.dumps({"query": query, "variables": variables or {}})
    result = subprocess.run(
        ["gh", "api", "graphql", "--input", "-"],
        input=body,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise GhError(f"gh api graphql failed ({result.returncode}): {result.stderr.strip()}")
    try:
        return json.loads(result.stdout)  # type: ignore[no-any-return]
    except json.JSONDecodeError as exc:
        raise GhError(f"gh returned non-JSON output: {result.stdout[:200]}") from exc


def _select_project(owner: str, project_number: int) -> dict[str, Any]:
    """Resolve a project by **number** by listing the user's projects and matching.

    ``projectsV2(query:)`` filters by title, not number, so passing the number there returns
    nothing at all -- silently, which is why this helper exists.
    """
    payload = _graphql(_LIST_PROJECTS, {"login": owner})
    for project in payload["data"]["user"]["projectsV2"]["nodes"]:
        if int(project["number"]) == project_number:
            return project  # type: ignore[no-any-return]
    raise GhError(f"no project #{project_number} for {owner}")


class GhProjectsClient:
    """Real GitHub Projects v2 client for the projection adapter."""

    def __init__(self, *, owner: str, repo: str, project_number: int) -> None:
        self.owner = owner
        self.repo = repo
        self.project_number = project_number
        self._project_id: str | None = None

    # -- plumbing -------------------------------------------------------------
    def _project(self) -> str:
        if self._project_id is None:
            self._project_id = str(_select_project(self.owner, self.project_number)["id"])
        return self._project_id

    def _fields_node(self) -> list[dict[str, Any]]:
        project = _select_project(self.owner, self.project_number)
        fields: list[dict[str, Any]] = project["fields"]["nodes"]
        return fields

    # -- issues ---------------------------------------------------------------
    def add_issue(self, *, owner: str, repo: str, title: str, body: str, labels: list[str]) -> int:
        cmd = ["gh", "issue", "create", "--repo", f"{owner}/{repo}", "--title", title, "--body", body]
        for label in labels:
            cmd += ["--label", label]
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if result.returncode != 0:
            raise GhError(f"gh issue create failed: {result.stderr.strip()}")
        return int(result.stdout.strip().rsplit("/", 1)[-1])

    def comment(self, *, issue: int, body: str) -> None:
        self._gh_ok(
            ["issue", "comment", str(issue), "--repo", f"{self.owner}/{self.repo}", "--body", body]
        )

    def close_issue(self, *, issue: int, state_reason: str = "completed") -> None:
        self._gh_ok(
            [
                "issue", "close", str(issue), "--repo", f"{self.owner}/{self.repo}",
                "--reason", state_reason,
            ]
        )

    @staticmethod
    def _gh_ok(cmd: list[str]) -> None:
        result = subprocess.run(["gh", *cmd], capture_output=True, text=True, check=False)
        if result.returncode != 0:
            raise GhError(f"gh {' '.join(cmd[:3])} failed: {result.stderr.strip()}")

    # -- project items --------------------------------------------------------
    def add_issue_to_project(self, *, project_number: int, issue: int) -> str:
        issue_id = _graphql(
            "query RepoIssue($owner: String!, $repo: String!, $number: Int!) {"
            " repository(owner: $owner, name: $repo) { issue(number: $number) { id } } }",
            {"owner": self.owner, "repo": self.repo, "number": issue},
        )["data"]["repository"]["issue"]["id"]
        payload = _graphql(
            "mutation AddItem($project: ID!, $issue: ID!) {"
            " addProjectV2ItemById(input: {projectId: $project, contentId: $issue}) {"
            " item { id } } }",
            {"project": self._project(), "issue": str(issue_id)},
        )
        return str(payload["data"]["addProjectV2ItemById"]["item"]["id"])

    def add_draft_to_project(self, *, project_number: int, title: str) -> str:
        payload = _graphql(
            "mutation AddDraft($project: ID!, $title: String!) {"
            " addProjectV2DraftIssue(input: {projectId: $project, title: $title}) {"
            " draftIssue { id } } }",
            {"project": self._project(), "title": title},
        )
        return str(payload["data"]["addProjectV2DraftIssue"]["draftIssue"]["id"])

    # -- fields ---------------------------------------------------------------
    def list_fields(self) -> dict[str, str]:
        return {str(field["name"]): str(field["id"]) for field in self._fields_node()}

    def ensure_fields(self, *, project_number: int) -> dict[str, str]:
        """Verify (and create only what is missing) the fields the projection writes."""
        existing = self.list_fields()
        if all(name in existing for name in REQUIRED_FIELDS):
            return existing
        for name, kind in REQUIRED_FIELDS.items():
            if name not in existing:
                self._create_field(name, kind)
        return self.list_fields()

    def _create_field(self, name: str, kind: str) -> None:
        options = _options_for(name) if kind == "single_select" else None
        variables: dict[str, Any] = {
            "input": {
                "projectId": self._project(),
                "name": name,
                "dataType": "SINGLE_SELECT" if kind == "single_select" else ("NUMBER" if kind == "number" else "TEXT"),
            }
        }
        if options:
            variables["input"]["singleSelectOptions"] = [{"name": option} for option in options]
        _graphql(
            "mutation CreateField($input: CreateProjectV2FieldInput!) {"
            " createProjectV2Field(input: $input) {"
            " projectV2Field { ... on ProjectV2Field { id name } } } }",
            variables,
        )

    def set_field(
        self, *, project_number: int, item_node_id: str, field_name: str, value: str | int | None
    ) -> None:
        """Set a field by **name**; select options are resolved by name, not hard-coded id."""
        if value is None or value == "":
            return
        field_id = self.list_fields().get(field_name)
        if field_id is None:
            raise GhError(f"field '{field_name}' does not exist; call ensure_fields() first")

        if field_name in SELECT_FIELDS:
            self._update(item_node_id, field_id, "singleSelectOptionId", self._option_id(field_name, str(value)))
        elif field_name in NUMBER_FIELDS:
            self._update(item_node_id, field_id, "number", float(value))
        else:
            self._update(item_node_id, field_id, "text", str(value))

    def _option_id(self, field_name: str, option_name: str) -> str:
        for field in self._fields_node():
            if field.get("name") == field_name:
                for option in field.get("options", []):
                    if option["name"] == option_name:
                        return str(option["id"])
        raise GhError(f"field '{field_name}' has no option '{option_name}'")

    def _update(self, item: str, field_id: str, key: str, value: Any) -> None:
        """Write one field value.

        ``UpdateProjectV2ItemFieldValueInput`` takes the value union directly
        (``text`` / ``number`` / ``singleSelectOptionId`` / …) — there is no ``valueType`` key on
        the input, despite the similarly named *payload* type, so sending one is rejected by the
        schema. Another fixture-untestable detail the live API caught.
        """
        _graphql(
            "mutation UpdateField($input: UpdateProjectV2ItemFieldValueInput!) {"
            " updateProjectV2ItemFieldValue(input: $input) { projectV2Item { id } } }",
            {
                "input": {
                    "projectId": self._project(),
                    "itemId": item,
                    "fieldId": field_id,
                    "value": {key: value},
                }
            },
        )


def _options_for(name: str) -> list[str]:
    if name == "Pipeline Phase":
        return PHASE_OPTIONS
    if name == "Gate Status":
        return GATE_STATUS_OPTIONS
    return STATUS_OPTIONS