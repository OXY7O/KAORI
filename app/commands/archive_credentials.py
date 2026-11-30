"""Read-only operator verification of the Archive native runtime consumer."""

import click
from flask.cli import with_appcontext

from app.artifact_storage.openbao_credentials import (
    resolve_runtime_credentials,
    selector,
)


@click.command('archive-credentials-store')
@click.option('--action', type=click.Choice(['verify-runtime']), default='verify-runtime')
@with_appcontext
def archive_credentials_store(action: str) -> None:
    try:
        _, version = selector()
        resolve_runtime_credentials()
    except Exception:
        raise click.ClickException('Archive credential runtime verification failed; check scoped access and exact version.') from None
    click.echo(f'Archive credential store {action}: PASS (version {version}; material not displayed).')
