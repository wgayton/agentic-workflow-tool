"""The task state machine for the dispatch plane.

Kanban columns are states; the board is a projection of this machine. Every transition is
guarded here, so an illegal move is impossible to persist rather than merely discouraged, and
every legal move is emitted as an event by :mod:`src.dispatch.service`.

Maximal retry semantics: ``failed`` is *not* terminal. A retry re-enters ``ready`` with the
attempt counter already incremented by the caller; crossing ``max_retries`` forces the
escalation state instead.
"""

from __future__ import annotations

from enum import StrEnum


class TaskState(StrEnum):
    """The dispatch states, in the order an agent experiences them."""

    BACKLOG = "backlog"
    READY = "ready"
    CLAIMED = "claimed"
    IN_PROGRESS = "in_progress"
    VERIFYING = "verifying"
    DONE = "done"
    FAILED = "failed"
    ABANDONED = "abandoned"
    BLOCKED = "blocked"
    NEEDS_HUMAN = "gate:needs-human"
    WONTFIX = "wontfix"
    DUPLICATE = "duplicate"


#: Terminal states: no further movement except an explicit reopen.
TERMINAL_STATES: frozenset[TaskState] = frozenset(
    {TaskState.DONE, TaskState.NEEDS_HUMAN, TaskState.WONTFIX, TaskState.DUPLICATE}
)

#: Allowed transitions. Anything absent is rejected by :func:`validate_transition`.
_ALLOWED: dict[TaskState, frozenset[TaskState]] = {
    TaskState.BACKLOG: frozenset({TaskState.READY, TaskState.WONTFIX, TaskState.DUPLICATE, TaskState.BLOCKED}),
    TaskState.READY: frozenset(
        {TaskState.CLAIMED, TaskState.BLOCKED, TaskState.WONTFIX, TaskState.DUPLICATE}
    ),
    TaskState.CLAIMED: frozenset(
        {TaskState.IN_PROGRESS, TaskState.READY, TaskState.BLOCKED, TaskState.ABANDONED}
    ),
    TaskState.IN_PROGRESS: frozenset(
        {
            TaskState.VERIFYING,
            TaskState.FAILED,
            TaskState.READY,
            TaskState.BLOCKED,
            TaskState.ABANDONED,
        }
    ),
    TaskState.VERIFYING: frozenset({TaskState.DONE, TaskState.FAILED, TaskState.BLOCKED}),
    TaskState.FAILED: frozenset({TaskState.READY, TaskState.NEEDS_HUMAN, TaskState.BLOCKED}),
    TaskState.ABANDONED: frozenset({TaskState.READY, TaskState.NEEDS_HUMAN}),
    TaskState.BLOCKED: frozenset(
        {
            TaskState.READY,
            TaskState.CLAIMED,
            TaskState.IN_PROGRESS,
            TaskState.VERIFYING,
            TaskState.WONTFIX,
        }
    ),
    TaskState.NEEDS_HUMAN: frozenset({TaskState.READY, TaskState.WONTFIX}),
    TaskState.DONE: frozenset({TaskState.READY}),
    TaskState.WONTFIX: frozenset(),
    TaskState.DUPLICATE: frozenset(),
}


class IllegalTransition(ValueError):
    """Raised when a transition is not allowed by the state machine."""

    def __init__(self, current: TaskState, requested: TaskState, reason: str = "") -> None:
        detail = f": {reason}" if reason else ""
        super().__init__(f"Illegal transition {current.value} -> {requested.value}{detail}")
        self.current = current
        self.requested = requested


def validate_transition(current: TaskState, requested: TaskState) -> None:
    """Raise :class:`IllegalTransition` when ``current -> requested`` is not allowed."""
    if current == requested:
        raise IllegalTransition(current, requested, "no-op transitions are not recorded")
    allowed = _ALLOWED.get(current, frozenset())
    if requested not in allowed:
        raise IllegalTransition(current, requested)


def requires_reason(requested: TaskState) -> bool:
    """True when a transition must carry a human-readable reason."""
    return requested in {TaskState.BLOCKED, TaskState.WONTFIX, TaskState.DUPLICATE, TaskState.NEEDS_HUMAN}


def claimable(state: TaskState) -> bool:
    """True when a task in ``state`` may be claimed by an agent."""
    return state is TaskState.READY