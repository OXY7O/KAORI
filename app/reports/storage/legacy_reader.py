"""DEV-only immutable custody of original Report S3 objects.

The historical role never approves a writer or a purge. The operator must
provision a dedicated provider-side read-only credential scoped to the old
Report prefix. The adapter additionally enforces the exact recorded keys.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from flask import current_app
from sqlalchemy import select, text

from app.artifact_storage import database_cutover as cutover
from app.artifact_storage.committed_adapter import CommittedS3Storage, require_scoped_key
from app.artifact_storage.retained_readers import _read_digest, _report_inventory
from app.artifact_storage.runtime_lock import development_report_storage, require_exclusive_runtime_lock
from app.artifact_storage.s3 import S3TransportOptions
from app.artifact_storage.transport_policy import https_origin
from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.report_s3_credential_material import (
    SCHEMA,
    qualify_report_s3_credential_payload,
)
from app.models.archive import ArchiveStorageCandidate
from app.models.report import Report, ReportStorageCandidate


def _require_historical_scope(row: Any) -> None:
    if not development_report_storage() or not row.prefix:
        raise ValueError('Original Report reader requires a dedicated nonempty prefix.')
    require_scoped_key(row.prefix, '')
    origin = https_origin(row.endpoint_url, endpoint=True)
    config = current_app.config
    peer_endpoint = str(config.get('ARCHIVE_S3_ENDPOINT_URL') or '')
    if (
        not cutover._has_committed_runtime_authority('archive')
        and peer_endpoint
        and str(config.get('ARCHIVE_S3_BUCKET') or '') == row.bucket
        and https_origin(peer_endpoint, endpoint=True) == origin
    ):
        peer_prefix = str(config.get('ARCHIVE_S3_PREFIX') or '').strip().strip('/')
        if not peer_prefix:
            raise ValueError('Original Report and Archive prefixes are not independent.')
        require_scoped_key(peer_prefix, '')
        if (
            row.prefix == peer_prefix
            or row.prefix.startswith(peer_prefix + '/')
            or peer_prefix.startswith(row.prefix + '/')
        ):
            raise ValueError('Original Report and Archive prefixes are not independent.')
    # A previously admitted Archive generation reserves its entire bucket.
    peers = db.session.execute(
        select(ArchiveStorageCandidate.endpoint_url).where(
            ArchiveStorageCandidate.approved_target_digest.is_not(None),
            ArchiveStorageCandidate.bucket == row.bucket,
        )
    ).all()
    if any(https_origin(endpoint, endpoint=True) == origin for (endpoint,) in peers):
        raise ValueError('Original Report reader conflicts with admitted Archive storage.')


def require_original_reader_reservation(profile: dict[str, Any]) -> None:
    """Reject an admitted Report writer on the original reader bucket."""
    rows = db.session.execute(
        select(ReportStorageCandidate.endpoint_url).where(
            ReportStorageCandidate.bucket == profile['bucket'],
            ReportStorageCandidate.retained_read_only.is_(False),
            ReportStorageCandidate.approved_target_digest.is_not(None),
        )
    ).all()
    if any(
        https_origin(endpoint, endpoint=True) == https_origin(profile['endpoint_url'], endpoint=True)
        for (endpoint,) in rows
    ):
        raise ValueError('Original reader conflicts with an admitted Report writer.')


def retained_reader_digest(row: Any, *, require_verified: bool) -> str:
    if not getattr(row, 'retained_read_only', False) or not cutover._REVISION.fullmatch(row.revision):
        raise ValueError('Original Report reader role is unqualified.')
    # This DEV-only role always opens the adapter with explicit custodied
    # TLS trust. Ambient trust cannot override the bound reader proof.
    profile = {key: getattr(row, key) for key in ('endpoint_url', 'bucket', 'region', 'prefix', 'force_path_style')}
    if (
        type(row.force_path_style) is not bool
        or cutover.validate_candidate_profile(
            {
                **profile,
                'force_path_style': 'true' if row.force_path_style else 'false',
            }
        )
        != profile
    ):
        raise ValueError('Original Report reader destination is unqualified.')
    _require_historical_scope(row)
    material = row.approved_ca_bundle
    if material is not None:
        cutover._validate_ca_material(material)
    # Role separation is included in the proof, not only an ORM flag.
    digest = cutover._profile_digest('report-retained-read-only-v1', row, cutover._trust_digest(material))
    if row.approved_target_digest != digest or (require_verified and row.verified_target_digest != digest):
        raise ValueError('Original Report reader evidence is unqualified.')
    return digest


def reader_presentation() -> dict[str, Any]:
    """Metadata-only; never reveal or load old credential material."""
    if not development_report_storage():
        return {}
    from app.artifact_storage.runtime_lock import runtime_status_selection

    selection = runtime_status_selection('report')
    if selection is None or selection.source != 'legacy':
        return {}
    exists = db.session.scalar(select(Report.id).where(Report.file_path.like('s3:%')).limit(1))
    if exists is None:
        return {}
    try:
        return {'required': True, **cutover.legacy_report_destination()}
    except (ValueError, KeyError):
        return {'required': True, 'unavailable': True}


def stage_original_reader(*, access_key: str, secret_key: str, target_revision: str) -> str | None:
    """Stage one original destination using a separately submitted read-only pair."""
    if not development_report_storage():
        raise ValueError('Original Report reader requires DEV PostgreSQL.')
    from app.artifact_storage.runtime_lock import runtime_status_selection

    selection = runtime_status_selection('report')
    if selection is None or selection.source not in {'legacy', 'committed'}:
        raise ValueError('Storage configuration is busy.')
    if selection.source == 'committed' or not _report_inventory(''):
        if access_key or secret_key:
            raise ValueError('Original Report reader is not required.')
        return None
    target = cutover._row('report', target_revision)
    cutover.candidate_qualification_digest('report', target)
    if cutover.matches_legacy_report_destination(target):
        if access_key or secret_key:
            raise ValueError('Original Report reader is not required for the same target.')
        return None
    if not access_key or not secret_key:
        raise ValueError('Enter a separate read-only credential pair for the original Report destination.')
    profile = cutover.legacy_report_destination()
    if (
        https_origin(str(profile['endpoint_url']), endpoint=True) == https_origin(target.endpoint_url, endpoint=True)
        and profile['bucket'] == target.bucket
    ):
        raise ValueError('Original Report bucket is reserved for read-only access.')
    pair = qualify_report_s3_credential_payload(
        {
            'schema': SCHEMA,
            'access_key_id': access_key,
            'secret_access_key': secret_key,
        }
    )
    if pair.access_key_id.startswith('enc:v1:') or pair.secret_access_key.startswith('enc:v1:'):
        raise ValueError('Enter raw S3 credentials.')
    # The new writer pair must be distinct; never reuse it for historical custody.
    target_pair = cutover._qualified_pair('report', cutover._row('report', target_revision, secrets=True))
    if pair.access_key_id == target_pair[0] or pair.secret_access_key == target_pair[1]:
        raise ValueError('Original Report reader requires separate credentials.')
    db.session.execute(text('SELECT pg_advisory_xact_lock(hashtext(:key))'), {'key': 'kaori:storage-target-authority'})
    latest = cutover.latest_candidate(ReportStorageCandidate, lock=True, include_retained=True)
    if latest is None:
        raise ValueError('New Report candidate is missing.')
    row = ReportStorageCandidate(
        id=latest.id + 1,
        revision=uuid4().hex,
        retained_read_only=True,
        endpoint_url=str(profile['endpoint_url']),
        bucket=str(profile['bucket']),
        region=str(profile['region']),
        prefix=str(profile['prefix']),
        force_path_style=bool(profile['force_path_style']),
        access_key_id=pair.access_key_id,
        secret_access_key=pair.secret_access_key,
        updated_at=datetime.now(UTC),
    )
    _require_historical_scope(row)
    material = cutover._read_legacy_ca('report')
    if material is not None:
        cutover._validate_ca_material(material)
    row.approved_ca_bundle = material
    row.approved_target_digest = cutover._profile_digest(
        'report-retained-read-only-v1', row, cutover._trust_digest(material)
    )
    retained_reader_digest(row, require_verified=False)
    db.session.add(row)
    db.session.flush()
    return row.revision


def verify_original_reader(revision: str) -> int:
    """Prove every original registered S3 object, without a provider write."""
    require_exclusive_runtime_lock('report')
    # Staged reader rows do not reserve a bucket. Serialize final readback
    # and admission against both domains' writer candidate approval.
    db.session.execute(
        text('SELECT pg_advisory_xact_lock(hashtext(:key))'),
        {'key': 'kaori:storage-target-authority'},
    )
    row = cutover._row('report', revision, secrets=True)
    digest = retained_reader_digest(row, require_verified=False)
    require_original_reader_reservation({'bucket': row.bucket, 'endpoint_url': row.endpoint_url})
    if not cutover.matches_legacy_report_destination(row):
        raise ValueError('Original Report destination changed before custody.')
    if cutover._trust_digest(cutover._read_legacy_ca('report')) != cutover._trust_digest(row.approved_ca_bundle):
        raise ValueError('Original Report TLS trust changed before custody.')
    inventory = _report_inventory(row.prefix)
    if not inventory:
        raise ValueError('Original Report reader is not required.')
    pair = cutover._qualified_pair('report', row)
    with TemporaryDirectory(prefix='kaori-original-report-reader-') as temporary:
        directory = Path(temporary)
        ca = None
        if row.approved_ca_bundle is not None:
            ca_path = directory / 'storage-ca.pem'
            with ca_path.open('xb') as stream:
                stream.write(row.approved_ca_bundle)
            ca_path.chmod(0o600)
            ca = str(ca_path)
        storage = CommittedS3Storage(
            domain='report',
            writable=False,
            bucket=row.bucket,
            region=row.region,
            endpoint_url=row.endpoint_url,
            prefix=row.prefix,
            force_path_style=row.force_path_style,
            access_key_id=pair[0],
            secret_access_key=pair[1],
            cache_dir=directory / 'cache',
            transport=S3TransportOptions(
                ca_bundle=ca,
                explicit_tls_trust=True,
                strict_profile=True,
            ),
        )
        try:
            for item in inventory:
                _read_digest(storage, item['key'], item['size'])
        finally:
            storage.client.close()
    if _report_inventory(row.prefix) != inventory or retained_reader_digest(row, require_verified=False) != digest:
        raise ValueError('Original Report estate changed during qualification.')
    row.verified_target_digest = digest
    db.session.flush()
    return len(inventory)


def verify_retained_inventory(revision: str, inventory: list[dict[str, Any]]) -> int:
    """Repeat exact readback under the same transition fence, using stored custody."""
    from app.artifact_storage.committed_adapter import open_committed_s3

    require_exclusive_runtime_lock('report')
    row = cutover.require_custodied_generation('report', revision, retained_reader=True)
    if not row.retained_read_only:
        raise ValueError('Original Report reader role is unqualified.')
    with TemporaryDirectory(prefix='kaori-retained-report-reader-') as temporary:
        with open_committed_s3('report', revision, cache_root=Path(temporary), retained_reader=True) as storage:
            for item in inventory:
                _read_digest(storage, item['key'], item['size'])
    return len(inventory)
