"""Story-based intent models: Epic -> Story -> AcceptanceCriterion.

This is the *front door* for non-technical ideation. The shapes mirror story-based Agile
practice (epic, story, acceptance criteria, story points) but are Pydantic-validated so the
decomposition in :mod:`src.intent.decomposer` can stay deterministic and fail-closed: an
under-specified intent is rejected here rather than guessed at later.

Nothing in this module calls an LLM. An agent may *draft* the JSON conversationally, but the
pipeline only ever consumes validated structures (``AGENTS.md`` rule 5).
"""

from __future__ import annotations

from typing import Final

from pydantic import BaseModel, ConfigDict, Field, field_validator


class AcceptanceCriterion(BaseModel):
    """One independently verifiable condition a Story must satisfy.

    Each criterion maps to exactly one unit test (SD-3); that mapping is enforced by the
    coverage checks in :mod:`src.intent.decomposer`, not by convention.
    """

    model_config = ConfigDict(frozen=True)

    ordinal: int = Field(..., ge=1, description="1-based position inside its story")
    text: str = Field(..., min_length=1, description="The verifiable condition")

    @field_validator("text")
    @classmethod
    def _text_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Acceptance criterion text must not be blank")
        return value.strip()


class Story(BaseModel):
    """An ECA-shaped unit of work: when ``trigger`` occurs, ``action``, so that ``outcome``.

    ``story_points`` is an advisory estimate used by the atomicity predicate in the decomposer
    (a story whose estimate exceeds a task threshold must be split).
    """

    model_config = ConfigDict(frozen=True)

    story_id: str = Field(..., pattern=r"^story-[a-z0-9-]+$")
    trigger: str = Field(..., min_length=1, description="When <Z> occurs")
    action: str = Field(..., min_length=1, description="Do <X> via <Y>")
    outcome: str = Field(..., min_length=1, description="So that <observable result>")
    acceptance_criteria: list[AcceptanceCriterion] = Field(..., min_length=1)
    story_points: int = Field(..., ge=1, le=21, description="Advisory size estimate")
    labels: list[str] = Field(default_factory=list)
    notes: str = Field(default="", description="Free-form clarification; never parsed")

    @field_validator("trigger", "action", "outcome")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Story fields must not be blank")
        return value.strip()

    @field_validator("acceptance_criteria")
    @classmethod
    def _unique_and_ordered(
        cls, value: list[AcceptanceCriterion]
    ) -> list[AcceptanceCriterion]:
        texts = [criterion.text for criterion in value]
        if len(set(texts)) != len(texts):
            raise ValueError("Duplicate acceptance criteria are rejected (each must be independently verifiable)")
        for position, criterion in enumerate(value, start=1):
            if criterion.ordinal != position:
                raise ValueError(
                    f"Acceptance criterion ordinals must be 1..N in order; "
                    f"expected {position}, got {criterion.ordinal}"
                )
        return value


class Epic(BaseModel):
    """The raw intent: a goal plus the context, non-goals and priority that bound it."""

    model_config = ConfigDict(frozen=True)

    epic_id: str = Field(..., pattern=r"^epic-[a-z0-9-]+$")
    title: str = Field(..., min_length=1)
    priority: str = Field(default="P2", pattern=r"^P[0-3]$")
    context: str = Field(default="", description="Existing systems / repo / constraints")
    non_goals: list[str] = Field(default_factory=list)
    labels: list[str] = Field(default_factory=list)


class IntentTree(BaseModel):
    """A validated Epic and its Stories, in dependency-neutral declaration order."""

    model_config = ConfigDict(frozen=True)

    epic: Epic
    stories: list[Story] = Field(..., min_length=1)

    @field_validator("stories")
    @classmethod
    def _unique_story_ids(cls, value: list[Story]) -> list[Story]:
        ids = [story.story_id for story in value]
        if len(set(ids)) != len(ids):
            raise ValueError("Story ids must be unique inside an epic")
        return value


#: A story whose estimate is at or below this may stay a leaf task.
LEAF_STORY_POINTS: Final = 3
#: Hard ceiling on decomposition depth; deeper trees are rejected, not guessed.
MAX_DEPTH: Final = 4


class IntentValidationError(ValueError):
    """Raised when an intent cannot be represented as a complete, valid task DAG."""