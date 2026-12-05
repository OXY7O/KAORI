"""Compose domain-owned storage operations before worker initialization."""

from __future__ import annotations

from flask import Flask

from app.artifact_storage.archive_operations import ARCHIVE_OPERATIONS_EXTENSION, ArchiveStorageOperations
from app.artifact_storage.report_operations import REPORT_OPERATIONS_EXTENSION, ReportStorageOperations


def register_storage_operations(app: Flask) -> None:
    from app.platform_operations.data_lifecycle.storage_apply import apply_storage_configuration, require_apply_job
    from app.platform_operations.data_lifecycle.storage_candidate import (
        verify_archive_synthetic_backend,
        verify_candidate,
    )

    app.extensions[ARCHIVE_OPERATIONS_EXTENSION] = ArchiveStorageOperations(
        verify_candidate=verify_candidate,
        verify_synthetic_backend=verify_archive_synthetic_backend,
        require_apply_job=require_apply_job,
        apply_storage_configuration=apply_storage_configuration,
    )

    from app.reports.storage import database_candidate, legacy_reader, local, openbao_credentials, s3, service, state

    app.extensions[REPORT_OPERATIONS_EXTENSION] = ReportStorageOperations(
        get_shared_status=state.get_shared_report_storage_status,
        publish_shared_status=state.publish_shared_report_storage_status,
        require_published_status=state.require_published_report_storage_status,
        verify_backend=service.verify_report_storage_backend,
        build_candidate_backend=database_candidate.build_candidate_backend,
        retained_reader_digest=legacy_reader.retained_reader_digest,
        verify_retained_inventory=legacy_reader.verify_retained_inventory,
        build_legacy_backend=s3.build_s3_report_storage,
        resolve_runtime_credentials=openbao_credentials.resolve_runtime_credentials,
        local_root=local.report_local_root,
    )
