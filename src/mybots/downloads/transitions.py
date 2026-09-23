"""State machine validation and aggregate status calculation for download requests and items."""

from __future__ import annotations

from collections.abc import Sequence

from mybots.core.errors import InvalidStatusTransitionError
from mybots.downloads.models import DownloadItemStatus, DownloadRequestStatus

# ─── Allowed transitions tables ───────────────────────────────────────────────

_ALLOWED_REQUEST_TRANSITIONS: dict[DownloadRequestStatus, frozenset[DownloadRequestStatus]] = {
    DownloadRequestStatus.RECEIVED: frozenset(
        {
            DownloadRequestStatus.QUEUED,
            DownloadRequestStatus.RUNNING,
            DownloadRequestStatus.CANCELLED,
            DownloadRequestStatus.FAILED,
        }
    ),
    DownloadRequestStatus.QUEUED: frozenset(
        {
            DownloadRequestStatus.RUNNING,
            DownloadRequestStatus.CANCELLED,
            DownloadRequestStatus.FAILED,
        }
    ),
    DownloadRequestStatus.RUNNING: frozenset(
        {
            DownloadRequestStatus.COMPLETED,
            DownloadRequestStatus.PARTIALLY_COMPLETED,
            DownloadRequestStatus.FAILED,
            DownloadRequestStatus.CANCELLED,
        }
    ),
    # Terminal states allow no further transitions
    DownloadRequestStatus.COMPLETED: frozenset(),
    DownloadRequestStatus.PARTIALLY_COMPLETED: frozenset(),
    DownloadRequestStatus.FAILED: frozenset(),
    DownloadRequestStatus.CANCELLED: frozenset(),
}

_ALLOWED_ITEM_TRANSITIONS: dict[DownloadItemStatus, frozenset[DownloadItemStatus]] = {
    DownloadItemStatus.RECEIVED: frozenset(
        {
            DownloadItemStatus.NORMALIZED,
            DownloadItemStatus.QUEUED,
            DownloadItemStatus.CANCELLED,
            DownloadItemStatus.FAILED,
        }
    ),
    DownloadItemStatus.NORMALIZED: frozenset(
        {
            DownloadItemStatus.QUEUED,
            DownloadItemStatus.RUNNING,
            DownloadItemStatus.CANCELLED,
            DownloadItemStatus.FAILED,
        }
    ),
    DownloadItemStatus.QUEUED: frozenset(
        {
            DownloadItemStatus.RUNNING,
            DownloadItemStatus.CANCELLED,
            DownloadItemStatus.FAILED,
        }
    ),
    DownloadItemStatus.RUNNING: frozenset(
        {
            DownloadItemStatus.COMPLETED,
            DownloadItemStatus.FAILED,
            DownloadItemStatus.CANCELLED,
        }
    ),
    # Terminal states
    DownloadItemStatus.COMPLETED: frozenset(),
    DownloadItemStatus.FAILED: frozenset(),
    DownloadItemStatus.CANCELLED: frozenset(),
}


def validate_request_transition(
    current: DownloadRequestStatus, target: DownloadRequestStatus
) -> None:
    """Validate that moving from ``current`` to ``target`` is permissible."""
    if current == target:
        return
    allowed = _ALLOWED_REQUEST_TRANSITIONS.get(current, frozenset())
    if target not in allowed:
        raise InvalidStatusTransitionError("DownloadRequest", current.value, target.value)


def validate_item_transition(current: DownloadItemStatus, target: DownloadItemStatus) -> None:
    """Validate that moving an item from ``current`` to ``target`` is permissible."""
    if current == target:
        return
    allowed = _ALLOWED_ITEM_TRANSITIONS.get(current, frozenset())
    if target not in allowed:
        raise InvalidStatusTransitionError("DownloadRequestItem", current.value, target.value)


def calculate_aggregate_request_status(
    item_statuses: Sequence[DownloadItemStatus],
) -> DownloadRequestStatus:
    """Calculate deterministic aggregate request status from individual item statuses.

    Rules:
      - If empty items list: RECEIVED.
      - If any item is RUNNING: RUNNING.
      - If all items are COMPLETED: COMPLETED.
      - If all items are FAILED: FAILED.
      - If all items are CANCELLED: CANCELLED.
      - If some items COMPLETED and others FAILED/CANCELLED: PARTIALLY_COMPLETED.
      - If any item is QUEUED or NORMALIZED: QUEUED.
      - Default / initial: RECEIVED.
    """
    if not item_statuses:
        return DownloadRequestStatus.RECEIVED

    status_set = set(item_statuses)

    # Any running item means the request as a whole is running
    if DownloadItemStatus.RUNNING in status_set:
        return DownloadRequestStatus.RUNNING

    # All identical terminal states
    if status_set == {DownloadItemStatus.COMPLETED}:
        return DownloadRequestStatus.COMPLETED
    if status_set == {DownloadItemStatus.FAILED}:
        return DownloadRequestStatus.FAILED
    if status_set == {DownloadItemStatus.CANCELLED}:
        return DownloadRequestStatus.CANCELLED

    # Mixed completed with failure/cancellation
    has_completed = DownloadItemStatus.COMPLETED in status_set
    has_terminal_failure = bool(
        status_set & {DownloadItemStatus.FAILED, DownloadItemStatus.CANCELLED}
    )
    has_pending = bool(
        status_set
        & {DownloadItemStatus.RECEIVED, DownloadItemStatus.NORMALIZED, DownloadItemStatus.QUEUED}
    )

    # If some items are already finished but others are still pending, the request is in progress
    if (has_completed or has_terminal_failure) and has_pending:
        return DownloadRequestStatus.RUNNING

    if has_completed and has_terminal_failure and not has_pending:
        return DownloadRequestStatus.PARTIALLY_COMPLETED

    # Active pending/queued items (work has not started yet)
    if bool(status_set & {DownloadItemStatus.NORMALIZED, DownloadItemStatus.QUEUED}):
        return DownloadRequestStatus.QUEUED

    if not has_completed and has_terminal_failure and not has_pending:
        if DownloadItemStatus.FAILED in status_set:
            return DownloadRequestStatus.FAILED
        return DownloadRequestStatus.CANCELLED

    return DownloadRequestStatus.RECEIVED
