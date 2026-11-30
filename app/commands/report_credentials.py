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
@click.option('--action', type=click.Choice(['verify-runtime', 'verify-candidate']), default='verify-runtime')
@with_appcontext
def report_credentials_store(action: str) -> None:
    try:
        _, version = selector()
        resolve_runtime_credentials()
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
            result = verify_active_report_storage(publish_readiness=False)
            if result.get('verified') is not True or result.get('cleanup_confirmed') is not True:
                raise ValueError('Candidate verification incomplete')
    except Exception:
        raise click.ClickException('Report credential runtime verification failed; check scoped access and exact version.') from None
    click.echo(f'Report credential store {action}: PASS (version {version}; material not displayed).')
