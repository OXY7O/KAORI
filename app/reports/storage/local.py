from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from flask import current_app

from app.artifact_storage.base import StoredArtifact
from app.artifact_storage.local import LocalArtifactStorage
from app.artifact_storage.service import resolve_app_path
from app.artifact_storage.runtime_lock import development_report_storage
from app.artifact_storage.local_profile import require_local_profile
from app.extensions.db import db
from app.models.storage_runtime import StorageLocalProfile


class LocalReportStorage(LocalArtifactStorage):
    def save_file(
        self,
        source_path: Path,
        object_key: str,
        *,
        content_type: str = 'application/pdf',
        metadata: Mapping[str, str] | None = None,
    ) -> StoredArtifact:
        report_metadata = {'artifact-kind': 'report', **dict(metadata or {})}
        return super().save_file(
            source_path,
            object_key,
            content_type=content_type,
            metadata=report_metadata,
        )


def resolve_configured_path(
    configured_path: str | Path | None,
    default_path: Path,
) -> Path:
    return resolve_app_path(configured_path, default_path)


def development_local_profile() -> StorageLocalProfile | None:
    if development_report_storage() and db.session.get(StorageLocalProfile, 'report') is not None:
        return require_local_profile('report')
    return None


def report_local_root() -> Path:
    profile = development_local_profile()
    if profile is not None:
        return Path(profile.root_dir)
    return resolve_configured_path(current_app.config.get('REPORT_LOCAL_STORAGE_DIR'), Path(current_app.instance_path))


def build_local_report_storage() -> LocalReportStorage:
    return LocalReportStorage(root_dir=report_local_root())
