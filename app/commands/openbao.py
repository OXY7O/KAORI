"""Deployment-owned internal OpenBao local registration."""

import os
import re
import stat
import sys
from datetime import datetime
from pathlib import Path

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



_LOCAL_ENROLLMENT_RECEIPT = re.compile(
    r'[a-f0-9]{40} sha256:[a-f0-9]{64} (?P<cluster>[a-f0-9-]{36}) '
    r'(?P<record>[a-f0-9-]{36}) (?P<digest>[a-f0-9]{64}) create version=1 '
    r'created_at=(?P<stamp>[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z)\n'
)


def _read_local_enrollment_receipt(path: Path) -> EnrolledSSHVersion:
    """Read the sanitized installer selector; the provider is the authority for the version."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600 or not 0 < info.st_size <= 512
        ):
            raise ValueError('Invalid local enrollment receipt.')
        raw = stream.read(513)
    match = _LOCAL_ENROLLMENT_RECEIPT.fullmatch(raw.decode('ascii'))
    if match is None:
        raise ValueError('Invalid local enrollment receipt.')
    if path.name != f"local-ssh-enrollment-{match['record']}-{match['digest']}.verified":
        raise ValueError('Local enrollment receipt name does not match its record.')
    return EnrolledSSHVersion(match['cluster'], match['record'], datetime.fromisoformat(match['stamp']))

@click.command('collect-enrolled-openbao-ssh', short_help='Collect exact enrolled SSH metadata in local review.')
@click.option('--instance-id', type=click.IntRange(min=1), required=True)
@click.option('--cluster-id', help='Provider cluster from the verified installer receipt.')
@click.option('--record-id', help='Credential record from the verified installer receipt.')
@click.option('--created-at', help='Provider creation time from the verified version 1 receipt.')
@click.option('--installer-receipt', type=click.Path(path_type=Path, dir_okay=False),
              help='Exact local verified receipt; replaces the three manual selectors.')
@with_appcontext
def collect_enrolled_ssh_inventory(
    instance_id: int, cluster_id: str | None, record_id: str | None, created_at: str | None,
    installer_receipt: Path | None,
) -> None:
    try:
        if installer_receipt is not None:
            if any(value is not None for value in (cluster_id, record_id, created_at)):
                raise ValueError('Do not mix enrollment receipt and manual selectors.')
            expected = _read_local_enrollment_receipt(installer_receipt)
        else:
            if not cluster_id or not record_id or not created_at:
                raise ValueError('A receipt or exact enrollment selectors are required.')
            expected = EnrolledSSHVersion(cluster_id, record_id, datetime.fromisoformat(created_at))
        scope = resolve_local_inventory_scope(instance_id, 'kaori-automation')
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
