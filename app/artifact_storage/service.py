from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from flask import current_app

from app.artifact_storage.base import ArtifactStorageBackend
from app.artifact_storage.local import LocalArtifactStorage
from app.artifact_storage.s3 import S3ArtifactStorage
from app.config.storage_helpers import select_storage_credential_source


@dataclass(frozen=True)
class StorageProfile:
    name: str
    backend: str
    local_root: Path
    download_cache: Path
    s3_bucket: str
    s3_region: str
    s3_endpoint_url: str | None
    s3_access_key_id: str | None = field(repr=False)
    s3_secret_access_key: str | None = field(repr=False)
    s3_prefix: str
    s3_force_path_style: bool
    runtime_source: str = 'legacy'
    runtime_epoch: int | None = None
    revision: str | None = None
    target_digest: str | None = None


def parse_bool_config(value: object) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or '').strip().lower() in {'1', 'true', 'yes', 'y', 'on'}


def resolve_app_path(value: str | Path | None, default: Path) -> Path:
    path = Path(value) if value else default
    if not path.is_absolute():
        path = Path(current_app.root_path).parent / path
    return path.resolve()


def storage_credential_source(profile_name: str) -> str:
    return select_storage_credential_source(profile_name, current_app.config, os.environ)


def build_storage_profile(profile_name: str) -> StorageProfile:
    prefix = profile_name.strip().upper()
    if not prefix:
        raise ValueError('Storage profile name is required.')

    backend = str(current_app.config.get(f'{prefix}_STORAGE_BACKEND', 'local') or 'local').strip().lower()
    if backend not in {'local', 's3'}:
        raise RuntimeError(f'Unsupported {profile_name} storage backend: {backend}.')

    provider_owned = prefix in {'ARCHIVE', 'REPORT'} and storage_credential_source(prefix) != 'env'
    return StorageProfile(
        name=prefix.lower(),
        backend=backend,
        local_root=resolve_app_path(
            current_app.config.get(f'{prefix}_LOCAL_STORAGE_DIR'),
            Path(current_app.instance_path),
        ),
        download_cache=resolve_app_path(
            current_app.config.get(f'{prefix}_DOWNLOAD_CACHE_DIR'),
            Path(current_app.instance_path) / f'{profile_name.lower()}-download-cache',
        ),
        s3_bucket=str(current_app.config.get(f'{prefix}_S3_BUCKET', '') or '').strip(),
        s3_region=str(current_app.config.get(f'{prefix}_S3_REGION', 'us-east-1') or 'us-east-1').strip(),
        s3_endpoint_url=current_app.config.get(f'{prefix}_S3_ENDPOINT_URL'),
        s3_access_key_id=None if provider_owned else current_app.config.get(f'{prefix}_S3_ACCESS_KEY_ID'),
        s3_secret_access_key=None if provider_owned else current_app.config.get(f'{prefix}_S3_SECRET_ACCESS_KEY'),
        s3_prefix=str(current_app.config.get(f'{prefix}_S3_PREFIX', '') or '').strip().strip('/'),
        s3_force_path_style=parse_bool_config(current_app.config.get(f'{prefix}_S3_FORCE_PATH_STYLE', False)),
    )


def build_active_storage_profile(domain: str) -> StorageProfile:
    """Non-secret presentation profile from exact committed runtime metadata.

    Never resolve credentials or use an ENV destination when authority is
    committed or fenced. The existing legacy builder remains migration-only.
    """
    from app.artifact_storage.database_cutover import require_custodied_generation
    from app.artifact_storage.local_profile import require_local_profile
    from app.artifact_storage.runtime_lock import runtime_status_selection

    if domain not in {'report', 'archive'}:
        raise ValueError('Unsupported storage domain.')
    selection = runtime_status_selection(domain)
    if selection is None or selection.source == 'legacy':
        return build_storage_profile(domain)
    root = Path(current_app.instance_path)
    fields: dict[str, Any] = {
        'name': domain,
        'backend': 'fenced',
        'local_root': root,
        'download_cache': root / 'committed-artifact-cache',
        's3_bucket': '',
        's3_region': '',
        's3_endpoint_url': None,
        's3_access_key_id': None,
        's3_secret_access_key': None,
        's3_prefix': '',
        's3_force_path_style': False,
        'runtime_source': selection.source,
        'runtime_epoch': selection.epoch,
    }
    if selection.source == 'fenced':
        return StorageProfile(**fields)
    if selection.backend == 'local' and selection.revision is None:
        local = require_local_profile(domain)
        if local.verified_digest != selection.target_digest:
            raise ValueError('Committed Local presentation identity differs.')
        fields.update(
            backend='local',
            local_root=Path(local.root_dir),
            revision=local.revision,
            target_digest=local.verified_digest,
        )
    elif selection.backend == 's3' and selection.revision is not None:
        target = require_custodied_generation(domain, selection.revision)
        if target.approved_target_digest != selection.target_digest:
            raise ValueError('Committed S3 presentation identity differs.')
        fields.update(
            backend='s3',
            revision=target.revision,
            target_digest=target.approved_target_digest,
            s3_bucket=target.bucket,
            s3_region=target.region,
            s3_endpoint_url=target.endpoint_url,
            s3_prefix=target.prefix,
            s3_force_path_style=target.force_path_style,
        )
    else:
        raise ValueError('Committed presentation selector is unqualified.')
    return StorageProfile(**fields)


def selected_database_revision(domain: str) -> str:
    """Read selected generation without inferring authority from the candidate."""
    from app.artifact_storage.runtime_lock import runtime_status_selection

    if domain not in {'report', 'archive'}:
        raise ValueError('Unsupported storage domain.')
    selection = runtime_status_selection(domain)
    if selection is not None and selection.source != 'legacy':
        if selection.source == 'committed' and selection.backend == 's3':
            return selection.revision or ''
        return ''
    prefix = domain.upper()
    if current_app.config.get(f'{prefix}_S3_CREDENTIAL_SOURCE') != 'database':
        return ''
    return str(current_app.config.get(f'{prefix}_S3_DATABASE_REVISION') or '')


def build_artifact_storage(profile_name: str) -> ArtifactStorageBackend:
    profile = build_storage_profile(profile_name)
    return build_artifact_storage_for_backend(profile_name, profile.backend)


def require_archive_database_locator(profile: StorageProfile, locator: dict[str, object]) -> None:
    """Require the canonical historical Archive S3 destination and typed identity."""
    expected = {
        'profile_name': 'archive',
        'backend': 's3',
        's3_bucket': profile.s3_bucket,
        's3_region': profile.s3_region,
        's3_endpoint_url': profile.s3_endpoint_url,
        's3_prefix': profile.s3_prefix,
        's3_force_path_style': profile.s3_force_path_style,
    }
    if any(
        key not in locator or type(locator[key]) is not type(value) or locator[key] != value
        for key, value in expected.items()
    ):
        raise RuntimeError('Historical Archive S3 destination requires independent qualification.')


def build_artifact_storage_for_backend(
    profile_name: str,
    backend_name: str,
    *,
    locator: dict[str, object] | None = None,
) -> ArtifactStorageBackend:
    if profile_name.strip().lower() in {'report', 'archive'}:
        from app.artifact_storage.runtime_lock import require_legacy_adapter_allowed

        require_legacy_adapter_allowed(profile_name.strip().lower())
    profile = build_storage_profile(profile_name)
    normalized_backend = backend_name.strip().lower()
    historical = locator is not None
    locator = dict(locator or {})

    if normalized_backend == 'local':
        configured_local_root = cast(
            str | Path | None,
            locator.get('local_root'),
        )
        local_root = resolve_app_path(
            configured_local_root or profile.local_root,
            profile.local_root,
        )
        return LocalArtifactStorage(root_dir=local_root)

    if normalized_backend != 's3':
        raise RuntimeError(f'Unsupported {profile_name} storage backend: {backend_name}.')

    bucket = locator['s3_bucket'] if 's3_bucket' in locator else profile.s3_bucket
    region = locator['s3_region'] if 's3_region' in locator else profile.s3_region
    endpoint_url = locator['s3_endpoint_url'] if 's3_endpoint_url' in locator else profile.s3_endpoint_url
    s3_prefix = locator['s3_prefix'] if 's3_prefix' in locator else profile.s3_prefix
    force_path_style = (
        locator['s3_force_path_style'] if 's3_force_path_style' in locator else profile.s3_force_path_style
    )

    access_key_id, secret_access_key = profile.s3_access_key_id, profile.s3_secret_access_key
    if profile.name == 'archive':
        source = storage_credential_source('archive')
        if source == 'database':
            from app.artifact_storage.database_cutover import resolve_database_pair

            # A historical row must prove its complete destination; never
            # interpret an absent or partial locator as the current target.
            if historical:
                require_archive_database_locator(profile, locator)
            access_key_id, secret_access_key = resolve_database_pair('archive')
        elif source == 'openbao':
            # Never send the independently scoped pair to a historical
            # destination that differs from the admitted current target.
            if (bucket, region, endpoint_url, s3_prefix, force_path_style) != (
                profile.s3_bucket,
                profile.s3_region,
                profile.s3_endpoint_url,
                profile.s3_prefix,
                profile.s3_force_path_style,
            ):
                raise RuntimeError('Historical Archive S3 destination requires independent qualification.')
            from app.artifact_storage.openbao_credentials import resolve_runtime_credentials

            pair = resolve_runtime_credentials()
            access_key_id, secret_access_key = pair.access_key_id, pair.secret_access_key
        elif source != 'env':
            raise RuntimeError('Unsupported Archive S3 credential source.')

        # A missing or partial explicit pair must not trigger ambient SDK auth.
        if not str(access_key_id or '').strip() or not str(secret_access_key or '').strip():
            raise RuntimeError('Archive S3 requires an independent complete credential pair.')

    if profile.name == 'report' and storage_credential_source('report') != 'env':
        # Report's canonical adapter owns non-ENV resolution; this generic
        # builder must not allow a missing pair to become ambient SDK auth.
        raise RuntimeError('Use the qualified Report S3 storage adapter.')

    return S3ArtifactStorage(
        bucket=str(bucket or ''),
        cache_dir=profile.download_cache,
        region=str(region or 'us-east-1'),
        endpoint_url=str(endpoint_url) if endpoint_url else None,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
        prefix=str(s3_prefix or ''),
        force_path_style=parse_bool_config(force_path_style),
        ca_bundle=current_app.config.get('ARCHIVE_S3_CA_BUNDLE') if profile.name == 'archive' else None,
    )


def build_storage_locator(profile_name: str) -> dict[str, object]:
    """Return a non-secret storage snapshot for durable archive registry rows."""
    profile = build_storage_profile(profile_name)
    return {
        'profile_name': profile.name,
        'backend': profile.backend,
        'local_root': str(profile.local_root),
        's3_bucket': profile.s3_bucket,
        's3_region': profile.s3_region,
        's3_endpoint_url': profile.s3_endpoint_url,
        's3_prefix': profile.s3_prefix,
        's3_force_path_style': profile.s3_force_path_style,
    }


def parse_storage_uri(uri: str) -> tuple[str, str]:
    if not uri or ':' not in uri:
        raise ValueError('Artifact storage URI must use the <backend>:<object-key> format.')
    backend, object_key = uri.split(':', 1)
    backend = backend.strip().lower()
    object_key = object_key.strip().lstrip('/')
    if backend not in {'local', 's3'} or not object_key:
        raise ValueError('Artifact storage URI is invalid.')
    return backend, object_key
