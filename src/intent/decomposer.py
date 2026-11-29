"""Deterministic recursive decomposition of a story-based intent into a task DAG.

``decompose_intent`` turns a validated :class:`~src.intent.schemas.IntentTree` into a
:class:`~src.pipeline.schemas.WorkflowDAG`. It is deterministic and fail-closed:

* determinism -- the same intent always yields the same task ids, edges and owned files, so
  artifact generation (``workflow.yaml``, specs, gate proposals) is idempotent;
* fail-closed -- a story that cannot be represented as atomic tasks raises
  :class:`~src.intent.schemas.IntentValidationError` naming the story and the gap, instead of
  emitting a DAG that silently drops an acceptance criterion.

Recursion rules (in order):

1. A story whose ``story_points`` is at or below ``LEAF_STORY_POINTS`` becomes one leaf task
   owning ``src/features/<story-slug>.py`` and claiming **all** of its acceptance criteria.
2. A larger story splits **one child per acceptance criterion** -- the only structurally safe
   split, because it keeps every criterion independently verifiable and gives each child a
   disjoint module under ``src/features/<story-slug>/``.
3. A story with a single acceptance criterion that is still too large is **rejected**: splitting
   it would require inventing sub-steps (``AGENTS.md`` rule 5). Under-specified is a hard error.

Every generated node records provenance in ``derived_from`` as ``epic:<id>``, ``story:<id>`` and
``ac:<ordinal>`` markers, which is what the coverage check and the gate-contract scoping consume.

One integration task per epic depends on every other task when the DAG is wider than a single node.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from src.intent.schemas import (
    LEAF_STORY_POINTS,
    MAX_DEPTH,
    IntentTree,
    IntentValidationError,
    Story,
)
from src.pipeline.schemas import (
    GateRequirement,
    WorkflowDAG,
    WorkflowTaskNode,
)

MAX_SLUG_LEN: Final = 48


def slugify(text: str, *, max_len: int = MAX_SLUG_LEN) -> str:
    """Lowercase ``[a-z0-9-]`` slug; clipping happens on token boundaries."""
    tokens = [token for token in re.split(r"[^A-Za-z0-9]+", text.lower()) if token]
    parts: list[str] = []
    length = 0
    for token in tokens:
        extra = len(token) + (1 if parts else 0)
        if length + extra > max_len:
            break
        parts.append(token)
        length += extra
    slug = "-".join(parts) or "".join(tokens)[:max_len]
    return slug.strip("-") or "item"


def _story_slug(story: Story) -> str:
    """Slug a story from its id, which is unique inside its epic.

    The action statement reads better in a title, but it is *not* unique -- two stories can
    easily share wording -- and a slug collision would make two tasks claim the same module.
    Ids are validated unique, so they are the safe basis for file paths.
    """
    return slugify(story.story_id, max_len=24)


@dataclass(frozen=True)
class DecompositionLimits:
    """Thresholds governing how deep the recursion may go."""

    leaf_story_points: int = LEAF_STORY_POINTS
    max_depth: int = MAX_DEPTH


class _IdRegistry:
    """Deterministic, collision-free ``task-*`` identifiers."""

    def __init__(self) -> None:
        self._seen: set[str] = set()

    def claim(self, candidate: str) -> str:
        unique = candidate
        suffix = 2
        while unique in self._seen:
            unique = f"{candidate}-{suffix}"
            suffix += 1
        self._seen.add(unique)
        return unique


class _Node:
    """One unit of work: a leaf task claiming a specific set of acceptance criteria."""

    __slots__ = ("ac_ordinals", "depth", "epic_id", "module", "story", "task_id")

    def __init__(
        self,
        *,
        task_id: str,
        story: Story,
        ac_ordinals: tuple[int, ...],
        depth: int,
        module: str,
        epic_id: str,
    ) -> None:
        self.task_id = task_id
        self.story = story
        self.ac_ordinals = ac_ordinals
        self.depth = depth
        self.module = module
        self.epic_id = epic_id

    @property
    def provenance(self) -> list[str]:
        markers = [f"epic:{self.epic_id}", f"story:{self.story.story_id}"]
        markers.extend(f"ac:{ordinal}" for ordinal in self.ac_ordinals)
        return markers

    def describe(self) -> str:
        """The work order handed to the implementing agent: ECA + the exact criteria."""
        lines = [
            f"Story {self.story.story_id} (decomposition depth {self.depth})",
            f"Trigger: {self.story.trigger}",
            f"Action: {self.story.action}",
            f"Outcome: {self.story.outcome}",
        ]
        for ordinal in self.ac_ordinals:
            criterion = self.story.acceptance_criteria[ordinal - 1]
            lines.append(f"Acceptance criterion AC-{ordinal}: {criterion.text}")
        if self.story.notes:
            lines.append(f"Notes: {self.story.notes}")
        return "\n".join(lines)

    def title(self) -> str:
        first = self.story.acceptance_criteria[self.ac_ordinals[0] - 1].text
        return f"{self.story.story_id}: {first}"


def _leaf_task(node: _Node) -> WorkflowTaskNode:
    """Build the workflow task for a leaf node."""
    gate_path = f"tests/gates/test_{node.task_id.replace('-', '_')}.py"
    criteria = ", ".join(f"AC-{ordinal}" for ordinal in node.ac_ordinals)
    return WorkflowTaskNode(
        task_id=node.task_id,
        title=node.title(),
        description=node.describe(),
        depends_on=[],
        target_files=[node.module],
        gate_files=[gate_path],
        gates=[
            GateRequirement(
                gate_type="pytest",
                target_path=gate_path,
                description=f"Verify {criteria} against its observable behaviour.",
            ),
            GateRequirement(
                gate_type="ruff",
                target_path=node.module,
                description="Enforce lint and formatting rules.",
            ),
            GateRequirement(
                gate_type="mypy",
                target_path=node.module,
                description="Enforce strict static typing.",
            ),
        ],
        derived_from=node.provenance,
    )


def _decompose_unit(
    registry: _IdRegistry,
    story: Story,
    *,
    ac_ordinal: int | None,
    points: int,
    depth: int,
    story_slug: str,
    epic_id: str,
    limits: DecompositionLimits,
) -> list[_Node]:
    """Recursively decompose one unit of work (a whole story, or one criterion of it).

    ``ac_ordinal`` is ``None`` while the unit is still the whole story; once a story is split,
    each child unit carries the **original** criterion ordinal so provenance markers keep pointing
    at the story's declared criteria.
    """
    if depth > limits.max_depth:
        raise IntentValidationError(
            f"Decomposition exceeded max depth {limits.max_depth} at story '{story.story_id}': "
            "the intent is under-specified; declare more acceptance criteria"
        )

    splittable = ac_ordinal is None and len(story.acceptance_criteria) > 1
    if points <= limits.leaf_story_points or not splittable:
        if points > limits.leaf_story_points:
            raise IntentValidationError(
                f"Story '{story.story_id}' estimates {points} points with "
                f"{len(story.acceptance_criteria)} acceptance criterion(s) and cannot be split "
                "without inventing sub-steps. Declare more criteria or lower the estimate."
            )
        module = (
            f"src/features/{story_slug}.py"
            if ac_ordinal is None
            else f"src/features/{story_slug.rsplit('-ac', 1)[0]}/ac{ac_ordinal}.py"
        )
        node = _Node(
            task_id=registry.claim(f"task-{story_slug}"),
            story=story,
            ac_ordinals=(ac_ordinal,) if ac_ordinal is not None
            else tuple(range(1, len(story.acceptance_criteria) + 1)),
            depth=depth,
            module=module,
            epic_id=epic_id,
        )
        return [node]

    # Split: one child per acceptance criterion, each with its own disjoint module.
    share = -(-points // len(story.acceptance_criteria))
    leaves: list[_Node] = []
    for criterion in story.acceptance_criteria:
        leaves.extend(
            _decompose_unit(
                registry,
                story,
                ac_ordinal=criterion.ordinal,
                points=share,
                depth=depth + 1,
                story_slug=f"{story_slug}-ac{criterion.ordinal}",
                epic_id=epic_id,
                limits=limits,
            )
        )
    return leaves


def _validate_coverage(tree: IntentTree, dag: WorkflowDAG) -> None:
    """Fail closed when an acceptance criterion is not claimed by exactly one task."""
    claimed: dict[tuple[str, int], int] = {}
    for task in dag.tasks:
        story_ids = [m.split(":", 1)[1] for m in task.derived_from if m.startswith("story:")]
        for ac_marker in task.derived_from:
            if not ac_marker.startswith("ac:"):
                continue
            ordinal = int(ac_marker.split(":", 1)[1])
            for story_id in story_ids:
                key = (story_id, ordinal)
                claimed[key] = claimed.get(key, 0) + 1

    for story in tree.stories:
        for criterion in story.acceptance_criteria:
            key = (story.story_id, criterion.ordinal)
            count = claimed.get(key, 0)
            if count == 0:
                raise IntentValidationError(
                    f"Decomposition dropped {story.story_id} AC-{criterion.ordinal}: "
                    "no task claims it"
                )
            if count > 1:
                raise IntentValidationError(
                    f"Decomposition claimed {story.story_id} AC-{criterion.ordinal} {count} "
                    "times: an acceptance criterion must map to exactly one task"
                )


def decompose_intent(
    tree: IntentTree,
    *,
    epic_slug: str | None = None,
    limits: DecompositionLimits | None = None,
) -> WorkflowDAG:
    """Decompose a validated intent tree into an acyclic ``WorkflowDAG``.

    Deterministic (same tree -> same DAG) and fail-closed: an intent whose acceptance criteria
    cannot be represented as atomic tasks raises
    :class:`~src.intent.schemas.IntentValidationError`.
    """
    effective = limits or DecompositionLimits()
    registry = _IdRegistry()
    slug = epic_slug or slugify(tree.epic.epic_id, max_len=32)
    epic_id = tree.epic.epic_id

    tasks: list[WorkflowTaskNode] = []
    for story in tree.stories:
        story_slug = f"{slug}-{_story_slug(story)}"
        for node in _decompose_unit(
            registry,
            story,
            ac_ordinal=None,
            points=story.story_points,
            depth=1,
            story_slug=story_slug,
            epic_id=epic_id,
            limits=effective,
        ):
            tasks.append(_leaf_task(node))

    if len(tasks) > 1:
        integration_id = registry.claim(f"task-{slug}-integrate")
        gate_path = f"tests/gates/test_{integration_id.replace('-', '_')}.py"
        tasks.append(
            WorkflowTaskNode(
                task_id=integration_id,
                title=f"Integrate the {slug} workflow",
                description=(
                    "Assemble the decomposed stories into a single runnable entry point over the "
                    "upstream feature modules.\n\nUpstream modules:\n"
                    + "\n".join(
                        f"- {task.task_id} ({', '.join(task.target_files)})" for task in tasks
                    )
                ),
                depends_on=[task.task_id for task in tasks],
                target_files=[f"src/features/{slug}/integration.py"],
                gate_files=[gate_path],
                gates=[
                    GateRequirement(
                        gate_type="pytest",
                        target_path=gate_path,
                        description="End-to-end behaviour across the assembled features.",
                    ),
                    GateRequirement(
                        gate_type="ruff",
                        target_path=f"src/features/{slug}/integration.py",
                        description="Enforce lint and formatting rules.",
                    ),
                    GateRequirement(
                        gate_type="mypy",
                        target_path=f"src/features/{slug}/integration.py",
                        description="Enforce strict static typing.",
                    ),
                ],
                derived_from=[f"epic:{epic_id}", "integration"],
            )
        )

    dag = WorkflowDAG(
        workflow_name=f"workflow-{slug}",
        brief_id=epic_id,
        tasks=tasks,
    )
    _validate_coverage(tree, dag)
    return dag