"""Bounded operator CLI for startup credential migration (#5622)."""

import click
from flask.cli import with_appcontext

from app.security.startup_credential_delivery import SCOPES, operate, policy_name


@click.command('startup-credentials-store')
@click.option('--scope', required=True, type=click.Choice(list(SCOPES)))
@click.option('--action', type=click.Choice(['plan', 'publish', 'compare', 'stage']), default='plan')
@click.option('--provider-id', type=click.IntRange(1, 2147483647))
@click.option('--version', type=click.IntRange(1, 2147483647), default=1)
@with_appcontext
def startup_credentials_store(scope: str, action: str, provider_id: int | None, version: int) -> None:
    spec = SCOPES[scope]
    if action == 'plan':
        click.echo(f'Data ACL: {spec.data_path}')
        click.echo(f'Metadata ACL: {spec.metadata_path}')
        click.echo(f'Publish policy: {policy_name(scope, "publish")}')
        click.echo(f'Compare/stage policy: {policy_name(scope, "compare")}')
        click.echo(f'Delivery selectors: {spec.source_key}, {spec.version_key}, {spec.file_key}')
        return
    if provider_id is None:
        raise click.UsageError('--provider-id is required for native operations.')
    if action == 'publish':
        click.confirm('Publish existing effective material using create-only CAS?', abort=True)
    try:
        token = click.prompt('Scoped short-lived operator token', hide_input=True)
        path = operate(scope, action=action, provider_id=provider_id, version=version, token=token)
    except click.Abort:
        raise
    except Exception:
        raise click.ClickException('Startup credential operation failed; check scope, access and exact version.') from None
    click.echo(f'Startup credential {scope} {action}: PASS (version {version}; material not displayed).')
    if path is not None:
        click.echo(f'Protected staged envelope: {path}')
        click.echo('Not activated. Qualify independent custody and consumer delivery before changing selectors.')
