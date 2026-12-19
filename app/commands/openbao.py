"""Deployment-owned internal OpenBao local registration."""

import os
import stat
import sys
from datetime import datetime

import click
from flask.cli import with_appcontext
from sqlalchemy.exc import SQLAlchemyError

from app.integrations.secrets_management.secrets_pki.providers.openbao.inventory import collect_local_inventory
from app.integrations.secrets_management.secrets_pki.providers.openbao.inventory_scope import (
    resolve_local_inventory_scope,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.ssh_inventory import (
    EnrolledSSHVersion,
    require_enrolled_scope,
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


def _read_deployment_metadata_token() -> str:
    stream = sys.stdin.buffer
    if not stat.S_ISFIFO(os.fstat(stream.fileno()).st_mode):
        raise ValueError('Deployment-owned metadata token pipe required.')
    raw = stream.readline(4098)
    if (
        not raw.endswith(b'\n')
        or not 2 <= len(raw) <= 4097
        or any(byte < 33 or byte > 126 for byte in raw[:-1])
        or stream.read(1)
    ):
        raise ValueError('Invalid metadata token input.')
    return raw[:-1].decode('ascii')


@click.command('collect-enrolled-openbao-ssh', short_help='Collect exact enrolled SSH metadata in local review.')
@click.option('--instance-id', type=click.IntRange(min=1), required=True)
@click.option('--cluster-id', required=True, help='Provider cluster from the verified installer receipt.')
@click.option('--record-id', required=True, help='Credential record from the verified installer receipt.')
@click.option('--created-at', required=True, help='Provider creation time from the verified version 1 receipt.')
@with_appcontext
def collect_enrolled_ssh_inventory(instance_id: int, cluster_id: str, record_id: str, created_at: str) -> None:
    try:
        scope = resolve_local_inventory_scope(instance_id, 'kaori-automation')
        expected = EnrolledSSHVersion(cluster_id, record_id, datetime.fromisoformat(created_at))
        require_enrolled_scope(scope, expected)
        token = _read_deployment_metadata_token()
        try:
            result = collect_local_inventory(scope, token=token, expected_ssh=expected)
        finally:
            del token
    except (ValueError, OSError, SQLAlchemyError, RuntimeError, AttributeError):
        raise click.ClickException('Exact enrolled SSH metadata could not be committed.') from None
    click.echo(f'Committed metadata: {result.observed_secret_count} records, including the verified enrolled version.')
    click.echo('Metadata only; access grants, trust, and execution unchanged.')
