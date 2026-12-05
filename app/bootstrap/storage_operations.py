"""Compose domain-owned storage operations before worker initialization."""

from __future__ import annotations

from flask import Flask

from app.artifact_storage.archive_operations import ARCHIVE_OPERATIONS_EXTENSION, ArchiveStorageOperations


def register_storage_operations(app: Flask) -> None:
    from app.platform_operations.data_lifecycle.storage_apply import apply_storage_configuration, require_apply_job
    from app.platform_operations.data_lifecycle.storage_candidate import verify_archive_synthetic_backend, verify_candidate

    app.extensions[ARCHIVE_OPERATIONS_EXTENSION] = ArchiveStorageOperations(
        verify_candidate=verify_candidate,
        verify_synthetic_backend=verify_archive_synthetic_backend,
        require_apply_job=require_apply_job,
        apply_storage_configuration=apply_storage_configuration,
    )
