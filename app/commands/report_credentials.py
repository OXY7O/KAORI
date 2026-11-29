"""Local operator workflow for the first OpenBao runtime consumer."""

import click
from flask.cli import with_appcontext

from app.reports.storage.openbao_credentials import (
    DATA_PATH,
    METADATA_PATH,
    RUNTIME_POLICY,
    publish_or_compare,
    resolve_runtime_credentials,
    selector,
)


@click.command('report-credentials-store')
@click.option('--action', type=click.Choice(['plan', 'publish', 'compare', 'verify-runtime']), default='plan')
@with_appcontext
def report_credentials_store(action: str) -> None:
    if action == 'plan':
        click.echo(f'Data ACL: {DATA_PATH}')
        click.echo(f'Metadata ACL: {METADATA_PATH}')
        click.echo(f'Runtime policy: {RUNTIME_POLICY} (read only; separate AppRole)')
        return
    try:
        _, version = selector()
        if action == 'verify-runtime':
            resolve_runtime_credentials()
        else:
            if action == 'publish':
                click.confirm('Publish existing local Report credential pair using create-only CAS?', abort=True)
            token = click.prompt('Scoped short-lived operator token', hide_input=True)
            publish_or_compare(token, publish=action == 'publish')
    except click.Abort:
        raise
    except Exception:
        raise click.ClickException('Report credential store operation failed; check scoped access and exact version.') from None
    click.echo(f'Report credential store {action}: PASS (version {version}; material not displayed).')
