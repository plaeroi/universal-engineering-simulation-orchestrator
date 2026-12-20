"""Run lifecycle state machine and legal transition matrix."""

from __future__ import annotations

from ueso.contracts import RunStatus
from ueso.errors import LifecycleTransitionError

ACTIVE_STATUSES: frozenset[RunStatus] = frozenset(
    {
        RunStatus.VALIDATING,
        RunStatus.PREPARING,
        RunStatus.RUNNING,
        RunStatus.COLLECTING,
    }
)

TERMINAL_STATUSES: frozenset[RunStatus] = frozenset(
    {
        RunStatus.SUCCEEDED,
        RunStatus.FAILED,
        RunStatus.CANCELLED,
        RunStatus.TIMED_OUT,
        RunStatus.INTERRUPTED,
        RunStatus.UNSUPPORTED,
    }
)

RETRYABLE_TERMINAL_STATUSES: frozenset[RunStatus] = frozenset(
    {
        RunStatus.FAILED,
        RunStatus.TIMED_OUT,
        RunStatus.INTERRUPTED,
    }
)

LEGAL_TRANSITIONS: dict[RunStatus, frozenset[RunStatus]] = {
    RunStatus.CREATED: frozenset(
        {
            RunStatus.VALIDATING,
            RunStatus.CANCELLED,
            RunStatus.UNSUPPORTED,
        }
    ),
    RunStatus.VALIDATING: frozenset(
        {
            RunStatus.READY,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
            RunStatus.UNSUPPORTED,
        }
    ),
    RunStatus.READY: frozenset(
        {
            RunStatus.PREPARING,
            RunStatus.CANCELLED,
        }
    ),
    RunStatus.PREPARING: frozenset(
        {
            RunStatus.RUNNING,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
            RunStatus.TIMED_OUT,
            RunStatus.INTERRUPTED,
        }
    ),
    RunStatus.RUNNING: frozenset(
        {
            RunStatus.COLLECTING,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
            RunStatus.TIMED_OUT,
            RunStatus.INTERRUPTED,
        }
    ),
    RunStatus.COLLECTING: frozenset(
        {
            RunStatus.SUCCEEDED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
            RunStatus.TIMED_OUT,
            RunStatus.INTERRUPTED,
        }
    ),
    RunStatus.SUCCEEDED: frozenset(),
    RunStatus.FAILED: frozenset({RunStatus.READY}),
    RunStatus.CANCELLED: frozenset(),
    RunStatus.TIMED_OUT: frozenset({RunStatus.READY}),
    RunStatus.INTERRUPTED: frozenset({RunStatus.READY}),
    RunStatus.UNSUPPORTED: frozenset(),
}


def is_valid_transition(from_status: RunStatus, to_status: RunStatus) -> bool:
    """Return True if transitioning from from_status to to_status is legal."""
    return to_status in LEGAL_TRANSITIONS[from_status]


def assert_valid_transition(from_status: RunStatus, to_status: RunStatus) -> None:
    """Raise LifecycleTransitionError if transition is illegal."""
    if not is_valid_transition(from_status, to_status):
        raise LifecycleTransitionError(from_status.value, to_status.value)
