"""Report-owned operations consumed by the shared storage authority."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from flask import current_app, has_app_context

if TYPE_CHECKING:
    from app.artifact_storage.base import ArtifactStorageBackend
    from app.artifact_storage.s3 import S3ArtifactStorage
    from app.integrations.secrets_management.secrets_pki.providers.report_s3_credential_material import (
        ReportS3CredentialMaterial,
    )

REPORT_OPERATIONS_EXTENSION = 'kaori_report_storage_operations'


class ReportStorageOperationsUnavailable(RuntimeError):
    """The current application has no qualified Report storage adapter."""


class ReadSharedStatus(Protocol):
    def __call__(self, backend_name: str, *, allow_stale: bool = False) -> dict[str, Any] | None: ...


class PublishSharedStatus(Protocol):
    def __call__(
        self, status: dict[str, Any], *, source: str, expected_fingerprint: str | None = None
    ) -> dict[str, Any]: ...


class RequirePublishedStatus(Protocol):
    def __call__(
        self, status: dict[str, Any], *, expected_fingerprint: str, expected_source: str = 'manual_verification'
    ) -> None: ...


class VerifyBackend(Protocol):
    def __call__(
        self,
        backend: ArtifactStorageBackend,
        backend_name: str,
        *,
        publish_readiness: bool = False,
        require_readback: bool = False,
    ) -> dict[str, Any]: ...


class BuildCandidateBackend(Protocol):
    def __call__(self, revision: str, *, ca_directory: Path) -> S3ArtifactStorage: ...


class RetainedReaderDigest(Protocol):
    def __call__(self, row: Any, *, require_verified: bool) -> str: ...


@dataclass(frozen=True, slots=True)
class ReportStorageOperations:
    get_shared_status: ReadSharedStatus
    publish_shared_status: PublishSharedStatus
    require_published_status: RequirePublishedStatus
    verify_backend: VerifyBackend
    build_candidate_backend: BuildCandidateBackend
    retained_reader_digest: RetainedReaderDigest
    verify_retained_inventory: Callable[[str, list[dict[str, Any]]], int]
    build_legacy_backend: Callable[[], S3ArtifactStorage]
    resolve_runtime_credentials: Callable[[], ReportS3CredentialMaterial]
    local_root: Callable[[], Path]


def require_report_operations() -> ReportStorageOperations:
    operations = current_app.extensions.get(REPORT_OPERATIONS_EXTENSION) if has_app_context() else None
    if not isinstance(operations, ReportStorageOperations) or not all(
        callable(operation)
        for operation in (
            operations.get_shared_status,
            operations.publish_shared_status,
            operations.require_published_status,
            operations.verify_backend,
            operations.build_candidate_backend,
            operations.retained_reader_digest,
            operations.verify_retained_inventory,
            operations.build_legacy_backend,
            operations.resolve_runtime_credentials,
            operations.local_root,
        )
    ):
        raise ReportStorageOperationsUnavailable('Report storage operations are not initialized.')
    return operations
