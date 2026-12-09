"""Rollback-only cleanup for Report storage submissions and fenced recovery."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager


@contextmanager
def rollback_incomplete_storage_transaction(rollback: Callable[[], None]) -> Iterator[None]:
    """Release pending work on failure or cancellation, without committing or retrying."""
    completed = False
    try:
        yield
        completed = True
    finally:
        if not completed:
            rollback()
