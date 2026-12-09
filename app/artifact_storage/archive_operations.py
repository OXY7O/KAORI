"""Consumer contract for Archive-owned storage operations."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from flask import current_app, has_app_context

if TYPE_CHECKING:
    from app.artifact_storage.s3 import S3ArtifactStorage
    from app.models.job import JobExecution

ARCHIVE_OPERATIONS_EXTENSION = 'kaori_archive_storage_operations'


@dataclass(frozen=True, slots=True)
class ArchiveStorageOperations:
    verify_candidate: Callable[[str], str]
    verify_synthetic_backend: Callable[[S3ArtifactStorage, Path], None]
    require_apply_job: Callable[[int, str], JobExecution]
    apply_storage_configuration: Callable[[int, str], dict[str, Any]]


def require_archive_operations() -> ArchiveStorageOperations:
    operations = current_app.extensions.get(ARCHIVE_OPERATIONS_EXTENSION) if has_app_context() else None
    if not isinstance(operations, ArchiveStorageOperations) or not all(
        callable(operation)
        for operation in (
            operations.verify_candidate,
            operations.verify_synthetic_backend,
            operations.require_apply_job,
            operations.apply_storage_configuration,
        )
    ):
        raise RuntimeError('Archive storage operations are not initialized.')
    return operations
