"""Operator qualification of existing Report credential consumer contracts."""

import os
import re

import click
from flask import current_app
from flask.cli import with_appcontext

from app.reports.storage.openbao_credentials import (
    credential_source,
    resolve_runtime_credentials,
    selector,
)


def verify_database_initial(revision: str) -> str:
    """Read-only snapshot; caller must separately fence writers and recoverability."""
    from sqlalchemy import select

    from app.artifact_storage.database_cutover import generation_verified, latest_candidate, qualification_digest
    from app.extensions.db import db
    from app.models.job import JobExecution
    from app.models.report import Report, ReportStorageCandidate
    from app.platform_operations.jobs.constants import ACTIVE_JOB_STATUSES
    from app.reports.storage.database_candidate import initial_activation_posture, require_candidate_target
    from app.reports.storage.health import build_storage_artifact_summary

    if (
        current_app.config.get('REPORT_STORAGE_BACKEND') != 'local'
        or credential_source() != 'env'
        or any(
            os.getenv(f'KAORI_{domain}_NATIVE_{mode}') == 'true'
            for domain in ('REPORT', 'ARCHIVE')
            for mode in ('ACTIVE', 'CANDIDATE')
        )
    ):
        raise ValueError('Initial storage profile is unqualified.')
    require_candidate_target(revision)
    row = latest_candidate(ReportStorageCandidate)
    if row is None or row.revision != revision or not generation_verified('report', row):
        raise ValueError('Exact candidate is not verified.')
    digest = qualification_digest('report', row)
    if row.verified_target_digest != digest:
        raise ValueError('Candidate proof changed.')
    posture = initial_activation_posture('local', build_storage_artifact_summary())
    if posture['state'] != 'local_estate_only':
        raise ValueError('Historical storage estate requires review.')
    if (
        db.session.scalar(
            select(JobExecution.id)
            .where(
                JobExecution.status.in_(ACTIVE_JOB_STATUSES),
            )
            .limit(1)
        )
        is not None
        or db.session.scalar(select(Report.id).where(Report.status == 'generating').limit(1)) is not None
    ):
        raise ValueError('Operation estate is not quiescent.')
    require_candidate_target(revision)
    row = latest_candidate(ReportStorageCandidate)
    if (
        row is None
        or row.revision != revision
        or row.verified_target_digest != digest
        or qualification_digest('report', row) != digest
    ):
        raise ValueError('Candidate proof changed.')
    return digest


def verify_database_runtime(revision: str, *, retained_reader: bool = False) -> str:
    """Qualify the pinned S3 pair in the selected write profile without provider I/O."""
    from app.artifact_storage.database_cutover import (
        candidate_digest,
        database_configuration_ready,
        resolve_database_pair,
    )

    if (
        current_app.config.get('REPORT_STORAGE_BACKEND') != ('local' if retained_reader else 's3')
        or credential_source() != 'database'
        or current_app.config.get('REPORT_S3_DATABASE_REVISION') != revision
    ):
        raise ValueError('Database runtime selector is unqualified.')
    before = candidate_digest('report', revision)
    resolve_database_pair('report')
    after = candidate_digest('report', revision)
    if before != after or not database_configuration_ready('report'):
        raise ValueError('Runtime qualification target changed.')
    return after


def require_database_transition_quiescence() -> None:
    from sqlalchemy import select

    from app.extensions.db import db
    from app.models.job import JobExecution
    from app.models.report import Report
    from app.platform_operations.jobs.constants import ACTIVE_JOB_STATUSES

    if (
        db.session.scalar(
            select(JobExecution.id)
            .where(
                JobExecution.status.in_(ACTIVE_JOB_STATUSES),
            )
            .limit(1)
        )
        is not None
        or db.session.scalar(select(Report.id).where(Report.status == 'generating').limit(1)) is not None
    ):
        raise ValueError('Operation estate is not quiescent.')


def verify_database_transition_write(revision: str) -> str:
    """Fenced candidate only: fresh canonical worker verification and shared evidence."""
    from datetime import UTC, datetime

    from app.extensions.db import db
    from app.models.job import JobExecution
    from app.reports.storage.jobs import enqueue_report_storage_verification
    from app.reports.storage.state import (
        get_shared_report_storage_status,
        get_storage_config_fingerprint,
        require_published_report_storage_status,
    )

    backend = str(current_app.config.get('REPORT_STORAGE_BACKEND'))
    retained = backend == 'local'
    proof = verify_database_runtime(revision, retained_reader=retained)
    fingerprint = get_storage_config_fingerprint(backend)
    require_database_transition_quiescence()
    if any(get_shared_report_storage_status(name, allow_stale=True) is not None for name in ('local', 's3')):
        raise ValueError('Selected profile readiness must first be invalidated.')
    started = datetime.now(UTC)
    dispatched = enqueue_report_storage_verification(requested_by_user_id=None)
    if not dispatched.created or dispatched.job is None or not dispatched.job.celery_task_id:
        raise ValueError('Fresh verification dispatch required.')
    job_id, task_id = dispatched.job.id, dispatched.job.celery_task_id
    db.session.remove()
    celery = current_app.extensions['celery']
    result = celery.AsyncResult(task_id).get(timeout=130)
    db.session.remove()
    job = db.session.get(JobExecution, job_id)
    if (
        not isinstance(result, dict)
        or result.get('verified') is not True
        or result.get('readback_verified') is not True
        or job is None
        or job.status != 'succeeded'
        or job.celery_task_id != task_id
        or job.job_type != 'report_storage'
        or job.operation != 'verify_backend'
        or job.scope_type != 'report_storage_backend'
        or job.scope_key != backend
        or job.completed_at is None
        or job.active_deduplication_key is not None
        or (job.payload_json or {}).get('config_fingerprint') != fingerprint
        or (job.result_summary_json or {}).get('readback_verified') is not True
        or verify_database_runtime(revision, retained_reader=retained) != proof
    ):
        raise ValueError('Canonical verification evidence is unqualified.')
    status = get_shared_report_storage_status(backend)
    if status is None or datetime.fromisoformat(status['checked_at']) < started:
        raise ValueError('Fresh shared readiness required.')
    require_published_report_storage_status(status, expected_fingerprint=fingerprint)
    require_database_transition_quiescence()
    return proof


def verify_database_retained_estate(revision: str, *, require_s3: bool = False) -> str:
    """Bounded candidate estate: verify actual downloads, never rewrite references."""
    from sqlalchemy import select

    from app.extensions.db import db
    from app.models.report import Report
    from app.reports.storage.service import build_report_download_path, parse_report_storage_uri

    retained = current_app.config.get('REPORT_STORAGE_BACKEND') == 'local'
    proof = verify_database_runtime(revision, retained_reader=retained)
    require_database_transition_quiescence()
    rows = db.session.execute(
        select(Report.file_path, Report.file_size_bytes)
        .where(
            Report.file_path.is_not(None),
            Report.file_path != '',
        )
        .order_by(Report.id)
        .limit(501)
    ).all()
    if len(rows) > 500:
        raise ValueError('Candidate estate exceeds bounded qualification.')
    saw_s3 = False
    for uri, size in rows:
        backend, key = parse_report_storage_uri(uri)
        if uri != f'{backend}:{key}' or '\\' in key or any(part in ('', '.', '..') for part in key.split('/')):
            raise ValueError('Noncanonical retained reference.')
        if backend == 's3':
            saw_s3 = True
        path = build_report_download_path(uri)
        if not path.is_file() or (size is not None and path.stat().st_size != size):
            raise ValueError('Retained artifact continuity failed.')
        with path.open('rb') as stream:
            while stream.read(1024 * 1024):
                pass
    if (retained or require_s3) and not saw_s3:
        raise ValueError('Retained-reader rollback requires an actual historical S3 report.')
    if verify_database_runtime(revision, retained_reader=retained) != proof:
        raise ValueError('Retained artifact profile changed.')
    require_database_transition_quiescence()
    return proof


@click.command('report-credentials-store')
@click.option(
    '--action',
    type=click.Choice(
        [
            'verify-runtime',
            'verify-candidate',
            'verify-active',
            'verify-database-initial',
            'verify-database-runtime',
            'verify-database-retained-reader',
            'invalidate-database-readiness',
            'verify-database-transition-write',
            'verify-database-retained-estate',
            'verify-database-rollback-estate',
        ]
    ),
    default='verify-runtime',
)
@click.option('--revision', default=None, help='Exact database candidate revision; database actions only.')
@with_appcontext
def report_credentials_store(action: str, revision: str | None = None) -> None:
    if action in {
        'verify-database-initial',
        'verify-database-runtime',
        'verify-database-retained-reader',
        'invalidate-database-readiness',
        'verify-database-transition-write',
        'verify-database-retained-estate',
        'verify-database-rollback-estate',
    }:
        if not revision or not re.fullmatch(r'[a-f0-9]{32}', revision):
            raise click.ClickException('An exact database revision is required.')
        try:
            if action == 'verify-database-initial':
                digest = verify_database_initial(revision)
            elif action == 'verify-database-retained-reader':
                digest = verify_database_runtime(revision, retained_reader=True)
            elif action == 'verify-database-transition-write':
                digest = verify_database_transition_write(revision)
            elif action in {'verify-database-retained-estate', 'verify-database-rollback-estate'}:
                digest = verify_database_retained_estate(
                    revision, require_s3=action == 'verify-database-rollback-estate'
                )
            elif action == 'invalidate-database-readiness':
                from app.reports.storage.service import clear_report_storage_status_cache
                from app.reports.storage.state import invalidate_database_profile_readiness

                # Operator-only transition step; caller must have fenced all writers.
                retained = current_app.config.get('REPORT_STORAGE_BACKEND') == 'local'
                digest = verify_database_runtime(revision, retained_reader=retained)
                invalidate_database_profile_readiness()
                clear_report_storage_status_cache()
                if verify_database_runtime(revision, retained_reader=retained) != digest:
                    raise ValueError('Storage readiness profile changed.')
            else:
                digest = verify_database_runtime(revision)
        except Exception:
            raise click.ClickException(
                'Report database qualification failed; review exact proof, profile and operation estate.'
            ) from None
        marker = {
            'verify-database-initial': 'INITIAL',
            'verify-database-runtime': 'RUNTIME',
            'verify-database-retained-reader': 'RETAINED_READER',
            'invalidate-database-readiness': 'READINESS_INVALIDATED',
            'verify-database-transition-write': 'TRANSITION_WRITE',
            'verify-database-retained-estate': 'RETAINED_ESTATE',
            'verify-database-rollback-estate': 'ROLLBACK_ESTATE',
        }[action]
        click.echo(f'REPORT_DATABASE_{marker}=PASS revision={revision} proof={digest}')
        return
    if revision is not None:
        raise click.ClickException('Revision is supported only by database qualification actions.')
    try:
        _, version = selector()
        if action == 'verify-candidate':
            from app.integrations.secrets_management.secrets_pki.providers.openbao.service import (
                internal_provider_enabled,
            )
            from app.reports.storage.service import verify_active_report_storage

            if (
                os.getenv('KAORI_REPORT_NATIVE_CANDIDATE') != 'true'
                or os.getenv('APP_ENV') != 'production'
                or not internal_provider_enabled()
                or current_app.config.get('REPORT_STORAGE_BACKEND') != 's3'
                or credential_source() != 'openbao'
            ):
                raise ValueError('Unqualified candidate verification context')
            from sqlalchemy import or_, select

            from app.extensions.db import db
            from app.models.archive import ArchiveArtifact
            from app.models.report import Report

            if (
                current_app.config.get('ARCHIVE_STORAGE_BACKEND') != 'local'
                or current_app.config.get('ARCHIVE_S3_BUCKET')
                or db.session.scalar(
                    select(ArchiveArtifact.id)
                    .where(
                        or_(
                            ArchiveArtifact.storage_backend == 's3',
                            ArchiveArtifact.data_uri.like('s3:%'),
                            ArchiveArtifact.manifest_uri.like('s3:%'),
                        )
                    )
                    .limit(1)
                )
                is not None
                or db.session.scalar(select(Report.id).where(Report.file_path.like('s3:%')).limit(1)) is not None
            ):
                raise ValueError('Candidate requires no historical S3 dependencies')
            # The existing S3 backend resolves and qualifies native material
            # itself; do not spend a second AppRole login before the probe.
            result = verify_active_report_storage(publish_readiness=False)
            if result.get('verified') is not True or result.get('cleanup_confirmed') is not True:
                raise ValueError('Candidate verification incomplete')
        elif action == 'verify-active':
            from app.reports.storage.service import verify_active_report_storage

            if (
                os.getenv('KAORI_REPORT_NATIVE_ACTIVE') != 'true'
                or current_app.config.get('REPORT_STORAGE_BACKEND') != 's3'
                or credential_source() != 'openbao'
            ):
                raise ValueError('Unqualified active verification context')
            result = verify_active_report_storage(publish_readiness=False)
            if result.get('verified') is not True or result.get('cleanup_confirmed') is not True:
                raise ValueError('Active verification incomplete')
        else:
            resolve_runtime_credentials()
    except Exception:
        raise click.ClickException(
            'Report credential runtime verification failed; check scoped access and exact version.'
        ) from None
    click.echo(f'Report credential store {action}: PASS (version {version}; material not displayed).')
