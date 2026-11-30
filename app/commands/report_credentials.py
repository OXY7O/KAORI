"""Read-only operator verification of the Report native runtime consumer."""

import click
from flask.cli import with_appcontext

from app.reports.storage.openbao_credentials import (
    resolve_runtime_credentials,
    selector,
)


@click.command('report-credentials-store')
@click.option('--action', type=click.Choice(['verify-runtime']), default='verify-runtime')
@with_appcontext
def report_credentials_store(action: str) -> None:
    try:
        _, version = selector()
        resolve_runtime_credentials()
    except Exception:
        raise click.ClickException('Report credential runtime verification failed; check scoped access and exact version.') from None
    click.echo(f'Report credential store {action}: PASS (version {version}; material not displayed).')
