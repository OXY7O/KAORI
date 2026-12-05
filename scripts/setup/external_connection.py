"""Bridge guided external PostgreSQL setup to the existing DBA custody contract."""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import warnings
from getpass import GetPassWarning, getpass
from pathlib import Path
from urllib.parse import quote, urlencode

ROOT = Path(__file__).resolve().parents[2]
DEFAULTS = dict(
    db_host='',
    db_port='5432',
    app_database='kaori',
    runtime_user='kaori_runtime',
    migration_user='kaori_migrator',
    storage_database='kaori_secret_store',
    storage_user='kaori_secret_store',
    ca_path='',
)
CA = '/openbao/config/tls/postgres-ca.pem'
NAMES = ('app_database', 'runtime_user', 'migration_user', 'storage_database', 'storage_user')


def valid_application_hostname(value: str) -> bool:
    """An infrastructure-owned DNS name, never a URL, address or wildcard."""
    return (
        0 < len(value) <= 253
        and '.' in value
        and not re.fullmatch(r'[0-9.]+', value)
        and all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', part) for part in value.split('.'))
        and not any(item in value for item in ('example.com', 'change-me'))
        and not value.endswith('.invalid')
    )


def validate_connection(values: dict) -> dict:
    if (
        not isinstance(values, dict)
        or set(values) != set(DEFAULTS)
        or not all(isinstance(v, str) for v in values.values())
    ):
        raise ValueError('Incomplete database connection.')
    host = values['db_host']
    if len(host) > 253 or not re.fullmatch(r'[a-z0-9][a-z0-9.-]*', host):
        raise ValueError('Enter a lowercase DNS hostname or IPv4 address.')
    try:
        ipaddress.IPv4Address(host)
    except ValueError:
        if re.fullmatch(r'[0-9.]+', host) or any(
            not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', part) for part in host.split('.')
        ):
            raise ValueError('Invalid database hostname.') from None
    port = values['db_port']
    if not re.fullmatch(r'[1-9][0-9]{0,4}', port) or int(port) > 65535:
        raise ValueError('Invalid database port.')
    if any(
        not 0 < len(values[key].encode()) <= 63 or not values[key].isprintable() or values[key] != values[key].strip()
        for key in NAMES
    ):
        raise ValueError('Invalid database or role name.')
    if (
        values['app_database'] == values['storage_database']
        or len({values['runtime_user'], values['migration_user'], values['storage_user']}) != 3
    ):
        raise ValueError('Use two distinct databases and three distinct roles.')
    path = values['ca_path']
    if not path.startswith('/') or len(path) > 1024 or not path.isprintable() or '..' in Path(path).parts:
        raise ValueError('Use an absolute path to the DBA-approved CA certificate.')
    return dict(values)


def valid_system_id(value: str) -> bool:
    return bool(re.fullmatch(r'[1-9][0-9]{0,19}', value)) and int(value) <= 18446744073709551615


def custody_values(connection: dict, passwords: tuple[str, str, str], system_id: str) -> dict:
    c = validate_connection(connection)
    if not valid_system_id(system_id):
        raise ValueError('Invalid DBA cluster system identifier.')
    if len(passwords) != 3 or len(set(passwords)) != 3 or any(not p or '\x00' in p for p in passwords):
        raise ValueError('Three independent database passwords required.')
    query = urlencode({'sslmode': 'verify-full', 'sslrootcert': CA})
    result = {'external-postgres-system-id.input': system_id}
    for suffix, db, role, password in zip(
        ('runtime', 'migrate', 'storage'),
        (c['app_database'], c['app_database'], c['storage_database']),
        (c['runtime_user'], c['migration_user'], c['storage_user']),
        passwords,
        strict=True,
    ):
        uri = (
            f'postgresql://{quote(role, safe="")}:{quote(password, safe="")}@'
            f'{c["db_host"]}:{c["db_port"]}/{quote(db, safe="")}?{query}'
        )
        if len(uri) > 4096:
            raise ValueError('Database connection exceeds the supported size.')
        result[f'external-postgres-{suffix}.input'] = uri
    return result


def approved_ca(path: Path) -> bytes:
    if path.resolve(strict=True) != path:
        raise ValueError('Canonical CA certificate path required.')
    for parent in path.parents:
        info = parent.stat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError('CA certificate requires trusted parent directories.')
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != 0
        or info.st_nlink != 1
        or info.st_mode & 0o022
        or not 0 < info.st_size <= 16384
    ):
        raise ValueError('Unqualified DBA CA certificate.')
    ca = path.read_bytes()
    if b'-----BEGIN CERTIFICATE-----' not in ca or b'PRIVATE KEY-----' in ca:
        raise ValueError('A public CA certificate is required.')
    return ca


def main() -> int:
    parser = argparse.ArgumentParser()
    for name in (
        'target',
        'image',
        'source',
        'release',
        'redis-image',
        'provider-image',
        'hostname',
        'admin-email',
        'connection',
    ):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--install-confirmation')
    parser.add_argument('--local-port')
    args = parser.parse_args()
    if os.geteuid() != 0 or not all(s.isatty() for s in (sys.stdin, sys.stdout, sys.stderr)):
        raise ValueError('Private administrator terminal required.')
    if not re.fullmatch(r'kaori-app-uat-[a-z0-9]+(?:-[a-z0-9]+)*', args.target) or len(args.target) > 48:
        raise ValueError('Invalid isolated target.')
    if (
        args.hostname != args.target + '.invalid' and not valid_application_hostname(args.hostname)
    ) or not re.fullmatch(r'[0-9a-f]{40}', args.source):
        raise ValueError('Invalid installation identity.')
    if args.local_port is not None and (
        args.hostname != args.target + '.invalid'
        or not re.fullmatch(r'[1-9][0-9]{3,4}', args.local_port)
        or not 1024 <= int(args.local_port) <= 65535
    ):
        raise ValueError('Invalid local application port.')
    if any(
        os.path.lexists(Path(parent) / args.target)
        for parent in ('/etc/kaori/targets', '/var/lib/kaori/targets', '/opt/kaori/targets')
    ):
        raise ValueError('Existing target; no automatic replay.')
    if (ROOT / 'deployment-bundle.json').exists():
        pins = subprocess.check_output(
            [sys.executable, '-I', str(ROOT / 'scripts/setup/deployment_bundle.py'), 'plan'],
            text=True,
            stdin=subprocess.DEVNULL,
        ).splitlines()
        if len(pins) != 6 or [pins[i] for i in (0, 1, 2, 4, 5)] != [
            args.source,
            args.release,
            args.image,
            args.redis_image,
            args.provider_image,
        ]:
            raise ValueError('Installer identity mismatch.')
    if args.install_confirmation is not None and args.install_confirmation != 'INSTALL ' + args.target.removeprefix(
        'kaori-app-uat-'
    ):
        raise ValueError('Installation confirmation did not match.')
    connection = validate_connection(json.loads(args.connection))
    try:
        ca = approved_ca(Path(connection['ca_path']))
        subprocess.run(
            ['openssl', 'crl2pkcs7', '-nocrl', '-certfile', str(Path(connection['ca_path']))],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=10,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        raise SystemExit('Installation not started: DBA CA certificate is missing, untrusted or invalid.') from None
    print('External PostgreSQL — independent DBA credentials', flush=True)
    print('Supply the actual cluster system identifier from your DBA (pg_control_system).')
    while True:
        system_id = input('PostgreSQL system identifier: ').strip()
        if valid_system_id(system_id):
            break
        print('Enter the DBA-verified numeric system identifier.')
    passwords = []
    with warnings.catch_warnings():
        warnings.simplefilter('error', GetPassWarning)
        for role in ('Application runtime', 'Application migration', 'OpenBao storage'):
            while True:
                password = getpass(f'{role} password: ')
                confirmation = getpass('Confirm password: ')
                if (
                    password
                    and '\x00' not in password
                    and password == confirmation
                    and password not in passwords
                    and len(quote(password, safe='')) <= 3000
                ):
                    passwords.append(password)
                    break
                print('Enter a matching, distinct password within the supported size.')
    values = custody_values(connection, tuple(passwords), system_id)
    with tempfile.TemporaryDirectory(prefix='kaori-dba-', dir='/run') as directory:
        for name, content in {
            **{k: (v + '\n').encode('ascii') for k, v in values.items()},
            'postgres-ca.pem': ca,
        }.items():
            fd = os.open(Path(directory) / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(content)
        del values, passwords, password, confirmation
        command = [
            'bash',
            str(ROOT / 'kaori'),
            'install',
            '--qualification',
            '--target',
            args.target,
            '--image',
            args.image,
            '--source',
            args.source,
            '--release',
            args.release,
            '--external-postgres-input-dir',
            directory,
            '--redis-image',
            args.redis_image,
            '--provider-image',
            args.provider_image,
            '--tls-dir',
            'auto',
            '--hostname',
            args.hostname,
            '--admin-email',
            args.admin_email,
        ]
        if args.local_port is not None:
            command += ['--local-port', args.local_port]
        if args.install_confirmation is not None:
            command += ['--install-confirmation', args.install_confirmation]
        return subprocess.run(command, cwd=ROOT, check=False).returncode


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (ValueError, OSError, subprocess.SubprocessError, KeyboardInterrupt, EOFError, GetPassWarning):
        raise SystemExit(
            'Installation stopped: external database input or handoff incomplete. Preserve any target state; no automatic replay.'
        ) from None
