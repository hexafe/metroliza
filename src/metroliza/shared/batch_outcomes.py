"""Terminal outcomes for a batch of independently executed items."""

from collections.abc import Iterable
from enum import Enum


class BatchItemStatus(Enum):
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    NOT_RUN = "not_run"


class BatchStatus(Enum):
    ALL_SUCCEEDED = "all_succeeded"
    PARTIAL = "partial"
    ALL_FAILED = "all_failed"
    INTERRUPTED = "interrupted"


def classify_batch(
    items: Iterable[BatchItemStatus], *, interrupted: bool = False,
) -> BatchStatus:
    """Classify usable results, with interruption taking precedence."""
    statuses = set(items)
    if interrupted or statuses & {BatchItemStatus.INTERRUPTED, BatchItemStatus.NOT_RUN}:
        return BatchStatus.INTERRUPTED
    if statuses == {BatchItemStatus.SUCCEEDED}:
        return BatchStatus.ALL_SUCCEEDED
    if statuses & {BatchItemStatus.SUCCEEDED, BatchItemStatus.PARTIAL}:
        return BatchStatus.PARTIAL
    return BatchStatus.ALL_FAILED
