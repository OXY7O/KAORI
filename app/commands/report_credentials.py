"""Read-only operator verification of the Report native runtime consumer."""

import os

import click
from flask import current_app
from flask.cli import with_appcontext

from app.reports.storage.openbao_credentials import (
    credential_source,
    resolve_runtime_credentials,
    selector,
)


@click.command('report-credentials-store')
@click.option('--action', type=click.Choice(['verify-runtime', 'verify-candidate', 'verify-active']), default='verify-runtime')
@with_appcontext
def report_credentials_store(action: str) -> None:
    try:
        _, version = selector()
        if action == 'verify-candidate':
            from app.integrations.secrets_management.secrets_pki.providers.openbao.service import internal_provider_enabled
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
                or db.session.scalar(select(ArchiveArtifact.id).where(or_(
                    ArchiveArtifact.storage_backend == 's3',
                    ArchiveArtifact.data_uri.like('s3:%'),
                    ArchiveArtifact.manifest_uri.like('s3:%'),
                )).limit(1)) is not None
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

            if (os.getenv('KAORI_REPORT_NATIVE_ACTIVE') != 'true'
                    or current_app.config.get('REPORT_STORAGE_BACKEND') != 's3'
                    or credential_source() != 'openbao'):
                raise ValueError('Unqualified active verification context')
            result = verify_active_report_storage(publish_readiness=False)
            if result.get('verified') is not True or result.get('cleanup_confirmed') is not True:
                raise ValueError('Active verification incomplete')
        else:
            resolve_runtime_credentials()
    except Exception:
        raise click.ClickException('Report credential runtime verification failed; check scoped access and exact version.') from None
    click.echo(f'Report credential store {action}: PASS (version {version}; material not displayed).')
