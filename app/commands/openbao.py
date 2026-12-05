"""Deployment-owned internal OpenBao local registration."""

import click
from flask.cli import with_appcontext
from sqlalchemy.exc import SQLAlchemyError

from app.integrations.secrets_management.secrets_pki.providers.openbao.inventory import collect_local_inventory
from app.integrations.secrets_management.secrets_pki.providers.openbao.inventory_scope import (
    resolve_local_inventory_scope,
)


@click.command('collect-openbao-inventory', short_help='Collect approved local OpenBao KV v2 metadata only.')
@click.option('--instance-id', type=click.IntRange(min=1), required=True, help='Canonical integration ID.')
@click.option('--mount', required=True, help='Independently approved disposable KV v2 mount.')
@with_appcontext
def collect_openbao_inventory(instance_id: int, mount: str) -> None:
    try:
        scope = resolve_local_inventory_scope(instance_id, mount)
    except (ValueError, SQLAlchemyError) as exc:
        raise click.ClickException('The exact local OpenBao inventory scope is unavailable.') from exc
    token = click.prompt('Scoped non-root metadata inspection token', hide_input=True)
    try:
        result = collect_local_inventory(scope, token=token)
    except (ValueError, SQLAlchemyError, RuntimeError) as exc:
        raise click.ClickException('OpenBao metadata collection failed; review approved scope and provider.') from exc
    finally:
        del token
    click.echo(f'Committed metadata: {result.observed_secret_count} secrets, {result.observed_version_count} versions.')
    click.echo('No secret value, credential authority or host execution admitted.')
