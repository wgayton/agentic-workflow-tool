"""Deterministic, fail-closed decomposition of a story-based intent into a task DAG."""

from __future__ import annotations

import pytest

from src.intent.decomposer import DecompositionLimits, decompose_intent
from src.intent.schemas import (
    AcceptanceCriterion,
    Epic,
    IntentTree,
    IntentValidationError,
    Story,
)


def _criteria(*texts: str) -> list[AcceptanceCriterion]:
    return [AcceptanceCriterion(ordinal=index, text=text) for index, text in enumerate(texts, start=1)]


def _tree(*stories: Story, epic_id: str = "epic-pong") -> IntentTree:
    return IntentTree(
        epic=Epic(epic_id=epic_id, title="Pong replica", priority="P2"),
        stories=list(stories),
    )


def _story(story_id: str, points: int, *ac_texts: str) -> Story:
    return Story(
        story_id=story_id,
        trigger="when a player presses up/down",
        action="the paddle accelerates and is clamped to the court bounds",
        outcome="paddle never crosses the opposite half",
        acceptance_criteria=_criteria(*ac_texts),
        story_points=points,
    )


def test_leaf_story_becomes_one_task_claiming_every_criterion() -> None:
    tree = _tree(_story("story-paddle-motion", 2, "stays in bounds", "accelerates per tick"))
    dag = decompose_intent(tree)
    assert [task.task_id for task in dag.tasks] == ["task-epic-pong-story-paddle-motion"]
    task = dag.tasks[0]
    assert task.derived_from == [
        "epic:epic-pong",
        "story:story-paddle-motion",
        "ac:1",
        "ac:2",
    ]
    assert task.target_files == ["src/features/epic-pong-story-paddle-motion.py"]


def test_oversized_story_splits_one_task_per_criterion() -> None:
    tree = _tree(_story("story-paddle-motion", 6, "stays in bounds", "accelerates per tick"))
    dag = decompose_intent(tree)
    assert len(dag.tasks) == 3  # two criterion tasks + integration
    criteria_tasks = [t for t in dag.tasks if "integrate" not in t.task_id]
    assert [t.derived_from for t in criteria_tasks] == [
        ["epic:epic-pong", "story:story-paddle-motion", "ac:1"],
        ["epic:epic-pong", "story:story-paddle-motion", "ac:2"],
    ]
    assert criteria_tasks[0].target_files != criteria_tasks[1].target_files


def test_every_acceptance_criterion_is_claimed_exactly_once() -> None:
    tree = _tree(
        _story("story-paddle-motion", 6, "stays in bounds", "accelerates per tick", "reverses on key press"),
        _story("story-ball-physics", 2, "reflection is symmetric", "spin is bounded"),
    )
    dag = decompose_intent(tree)
    claimed: list[tuple[str, int]] = []
    for task in dag.tasks:
        story_ids = [m.split(":", 1)[1] for m in task.derived_from if m.startswith("story:")]
        claimed.extend((sid, int(m.split(":", 1)[1])) for m in task.derived_from if m.startswith("ac:") for sid in story_ids)
    expected = [
        ("story-paddle-motion", 1),
        ("story-paddle-motion", 2),
        ("story-paddle-motion", 3),
        ("story-ball-physics", 1),
        ("story-ball-physics", 2),
    ]
    assert sorted(claimed) == sorted(expected)
    assert len(claimed) == len(set(claimed)), "an AC must map to exactly one task"


def test_decomposition_is_deterministic() -> None:
    tree = _tree(_story("story-paddle-motion", 9, "a", "b", "c"), _story("story-ball-physics", 5, "x", "y"))
    first = decompose_intent(tree)
    second = decompose_intent(tree)
    assert first.model_dump(mode="json") == second.model_dump(mode="json")


def test_single_criterion_story_that_is_too_large_fails_closed() -> None:
    tree = _tree(_story("story-paddle-motion", 5, "one enormous criterion"))
    with pytest.raises(IntentValidationError, match="cannot be split"):
        decompose_intent(tree)


def test_split_children_cannot_split_further_and_fail_closed() -> None:
    """Each split yields single-criterion children, so an oversized child is a hard error."""
    limits = DecompositionLimits(leaf_story_points=1, max_depth=4)
    tree = _tree(_story("story-paddle-motion", 8, "a", "b", "c"))
    with pytest.raises(IntentValidationError, match="cannot be split"):
        decompose_intent(tree, limits=limits)


def test_defensive_depth_guard_rejects_impossible_limits() -> None:
    """The depth ceiling is a defensive guard, not the primary failure mode."""
    limits = DecompositionLimits(leaf_story_points=1, max_depth=0)
    tree = _tree(_story("story-paddle-motion", 2, "a"))
    with pytest.raises(IntentValidationError, match="under-specified"):
        decompose_intent(tree, limits=limits)


def test_duplicate_acceptance_criteria_are_rejected() -> None:
    with pytest.raises(ValueError, match="Duplicate acceptance criteria"):
        _story("story-paddle-motion", 2, "same text", "same text")


def test_ownership_is_disjoint_and_enforced() -> None:
    tree = _tree(_story("story-paddle-motion", 6, "a", "b"))
    dag = decompose_intent(tree)
    assert len({task.target_files[0] for task in dag.tasks}) == len(dag.tasks)

    shared = dag.model_copy(deep=True)
    shared.tasks[1].target_files = [shared.tasks[0].target_files[0]]
    with pytest.raises(ValueError, match="claimed by both"):
        shared.validate_disjoint_ownership()


def test_integration_task_depends_on_every_other_task() -> None:
    tree = _tree(_story("story-a", 2, "a"), _story("story-b", 2, "b"))
    dag = decompose_intent(tree)
    integration = [t for t in dag.tasks if t.task_id.endswith("-integrate")]
    assert len(integration) == 1
    others = {t.task_id for t in dag.tasks if t.task_id != integration[0].task_id}
    assert set(integration[0].depends_on) == others
    assert "integration" in integration[0].derived_from


def test_single_story_single_task_gets_no_integration_node() -> None:
    tree = _tree(_story("story-paddle-motion", 1, "only"))
    dag = decompose_intent(tree)
    assert len(dag.tasks) == 1
    assert "integration" not in dag.tasks[0].task_id