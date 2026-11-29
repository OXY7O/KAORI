"""Local operator workflow for the independent Archive OpenBao runtime consumer."""

import click
from flask.cli import with_appcontext

from app.artifact_storage.openbao_credentials import (
    COMPARE_POLICY,
    DATA_PATH,
    METADATA_PATH,
    PUBLISH_POLICY,
    RUNTIME_POLICY,
    publish_or_compare,
    resolve_runtime_credentials,
    selector,
)


@click.command('archive-credentials-store')
@click.option('--action', type=click.Choice(['plan', 'publish', 'compare', 'verify-runtime']), default='plan')
@with_appcontext
def archive_credentials_store(action: str) -> None:
    if action == 'plan':
        click.echo(f'Data ACL: {DATA_PATH}')
        click.echo(f'Metadata ACL: {METADATA_PATH}')
        click.echo(f'Runtime policy: {RUNTIME_POLICY} (read only; separate AppRole)')
        click.echo(f'Operator policies: {PUBLISH_POLICY} (create/read), {COMPARE_POLICY} (read only)')
        return
    try:
        _, version = selector()
        if action == 'verify-runtime':
            resolve_runtime_credentials()
        else:
            if action == 'publish':
                click.confirm('Publish existing local Archive credential pair using create-only CAS?', abort=True)
            token = click.prompt('Scoped short-lived operator token', hide_input=True)
            publish_or_compare(token, publish=action == 'publish')
    except click.Abort:
        raise
    except Exception:
        raise click.ClickException(
            'Archive credential store operation failed; check scoped access and exact version.'
        ) from None
    click.echo(f'Archive credential store {action}: PASS (version {version}; material not displayed).')
