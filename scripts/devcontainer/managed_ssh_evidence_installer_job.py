"""Networkless protected installer role-custody writer and health probe.

This job never contains a provider credential or deployment signing key.
Only the independent public plan, enrollment receipt and issuer trust mount
are inputs. Runtime health mounts exactly one private identity and returns
only its public pin.
"""

from __future__ import annotations

import os
import re
import stat
import sys
from datetime import UTC, datetime
from pathlib import Path

from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    _protected_runtime_key,
)
from scripts.devcontainer.managed_ssh_evidence_install import _public_pin
from scripts.devcontainer.managed_ssh_evidence_installer import installation_payload, prepare_installed_role_identities
from scripts.devcontainer.managed_ssh_evidence_installer_packet import qualify_installer_packet
from scripts.devcontainer.managed_ssh_evidence_protocol import frame, write

PROJECT_ROOT = Path('/run/kaori/managed-ssh-install')
ROLE_KEY = '/run/kaori/managed-ssh-role/identity.pem'


def _deny():
    return ValueError('Managed SSH installer job refused; preserve target.')


def prepare_role_root(directory):
    """Create only one private role subtree inside the exact installer volume."""
    try:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if (
                info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o700
                or os.fstatvfs(fd).f_flag & os.ST_RDONLY
            ):
                raise _deny()
            try:
                os.mkdir('managed-ssh-roles', mode=0o700, dir_fd=fd)
                os.fsync(fd)
            except FileExistsError:
                pass
            sub = os.open('managed-ssh-roles', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            try:
                info = os.fstat(sub)
                if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                    raise _deny()
            finally:
                os.close(sub)
        finally:
            os.close(fd)
    except Exception:
        raise _deny() from None


def prepare_job(message, *, now, allow_create=True):
    verified = qualify_installer_packet(message, now=now)
    if 'role_origin' in message and allow_create:
        raise _deny()
    # Must be the dedicated writable role subtree. Never mount the entire
    # project custody volume for role key creation.
    directory = PROJECT_ROOT / 'managed-ssh-roles'
    if (
        not directory.is_dir()
        or directory.is_symlink()
        or bool(os.statvfs(directory).f_flag & os.ST_RDONLY) == allow_create
    ):
        raise _deny()
    public = prepare_installed_role_identities(
        verified.selection, verified.issuer, PROJECT_ROOT, now=now, allow_create=allow_create
    )
    payload = installation_payload(verified.selection, verified.issuer, public, now=now)
    return {
        'schema': 'kaori.local.managed_ssh_installer_prepared.v1',
        'plan_ref': verified.plan.fingerprint,
        'issuer_install_ref': verified.issuer.evidence_ref,
        'public': public,
        'payload': payload,
    }


def health_job(message, purpose):
    if (
        type(message) is not dict
        or set(message) != {'schema', 'purpose', 'public_sha256'}
        or message['schema'] != 'kaori.local.managed_ssh_role.health.v1'
        or purpose not in ('sign', 'inspect')
        or message['purpose'] != purpose
        or type(message['public_sha256']) is not str
        or re.fullmatch(r'[a-f0-9]{64}', message['public_sha256']) is None
    ):
        raise _deny()
    key = _protected_runtime_key(ROLE_KEY)
    pin = _public_pin(key.public_key())
    if pin != message['public_sha256']:
        raise _deny()
    return {'schema': 'kaori.local.managed_ssh_role.healthy.v1', 'purpose': purpose, 'public_sha256': pin}


def main():
    try:
        args = sys.argv[1:]
        if (
            args not in (['root'], ['prepare'], ['prepare-reuse'], ['health', 'sign'], ['health', 'inspect'])
            or os.getenv('APP_ENV') != 'development'
            or os.getenv('KAORI_MANAGED_SSH_INSTALLER_JOB') != '1'
            or os.geteuid() != 1000
            or os.getpid() != 1
            or sys.stdin.isatty()
            or sys.stdout.isatty()
        ):
            raise _deny()
        if args == ['root']:
            if frame(sys.stdin.buffer) != {'schema': 'kaori.local.managed_ssh_role_root.prepare.v1'}:
                raise _deny()
            prepare_role_root(PROJECT_ROOT)
            result = {'schema': 'kaori.local.managed_ssh_role_root.prepared.v1'}
        elif args in (['prepare'], ['prepare-reuse']):
            result = prepare_job(frame(sys.stdin.buffer), now=datetime.now(UTC), allow_create=args == ['prepare'])
        else:
            result = health_job(frame(sys.stdin.buffer), args[1])
        write(sys.stdout.buffer, result)
        return 0
    except Exception:
        print('MANAGED_SSH_INSTALLER_JOB=REFUSED; preserve target.', file=sys.stderr, flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
