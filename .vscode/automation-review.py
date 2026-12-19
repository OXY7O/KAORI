"""Start the Dev Container's HTTPS review profile with optional local inventory scope."""

from __future__ import annotations

import fcntl
import os
import re
import ssl
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

_SCOPE_FILE = Path(__file__).with_name('automation-inventory-review.local.env')
_PROVIDER = 'KAORI_LOCAL_INVENTORY_PROVIDER_ID'
_MOUNT = 'KAORI_LOCAL_INVENTORY_KV_MOUNT'


def read_inventory_scope(path: Path) -> dict[str, str]:
    """Read only two nonsecret selectors, never other environment or credentials."""
    if path.is_symlink():
        raise ValueError('Inventory review scope must be a local file.')
    try:
        with path.open('rb') as source:
            data = source.read(1025)
    except FileNotFoundError:
        return {}
    if len(data) > 1024 or not data.isascii():
        raise ValueError('Inventory review scope must be a small ASCII file.')
    values = {}
    for line in data.decode('ascii').splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        key, sep, value = line.partition('=')
        if sep != '=' or key not in {_PROVIDER, _MOUNT} or key in values:
            raise ValueError('Inventory review scope only accepts provider ID and KV mount once each.')
        values[key] = value
    if not values:
        return {}
    if re.fullmatch(r'[1-9][0-9]{0,8}', values.get(_PROVIDER, '')) is None or values.get(_MOUNT) != 'kaori-automation':
        raise ValueError('Inventory review needs a valid local provider ID and the kaori-automation mount.')
    return values


def ensure_local_https_pair(home: Path) -> tuple[Path, Path]:
    """Recover a missing loopback-only dev certificate without touching OS trust."""
    directory = home
    for name in ('.config', 'kaori', 'dev-tls'):
        directory = directory / name
        directory.mkdir(mode=0o700, exist_ok=True)
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ValueError('Unsafe local HTTPS directory.')
    if directory.stat().st_mode & 0o077:
        raise ValueError('Local HTTPS directory must be private (0700).')

    cert = directory / 'localhost.crt'
    key = directory / 'localhost.key'
    lock_path = directory / '.lock'
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, 'rb') as lock:
        info = os.fstat(lock.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError('Unsafe local HTTPS lock.')
        fcntl.flock(lock, fcntl.LOCK_EX)
        entries = []
        for path in (cert, key):
            try:
                info = path.lstat()
            except FileNotFoundError:
                entries.append(False)
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise ValueError('Unsafe local HTTPS certificate or key file.')
            if path == key and info.st_mode & 0o077:
                raise ValueError('Local HTTPS key must be private (0600).')
            entries.append(True)
        if entries == [False, False]:
            with tempfile.TemporaryDirectory(prefix='.issue-', dir=directory) as staging:
                new_cert = Path(staging) / 'cert'
                new_key = Path(staging) / 'key'
                subprocess.run(
                    [
                        'openssl',
                        'req',
                        '-x509',
                        '-newkey',
                        'ec',
                        '-pkeyopt',
                        'ec_paramgen_curve:prime256v1',
                        '-nodes',
                        '-sha256',
                        '-days',
                        '30',
                        '-subj',
                        '/CN=localhost',
                        '-addext',
                        'subjectAltName=DNS:localhost,IP:127.0.0.1,IP:::1',
                        '-addext',
                        'basicConstraints=critical,CA:FALSE',
                        '-addext',
                        'extendedKeyUsage=serverAuth',
                        '-keyout',
                        str(new_key),
                        '-out',
                        str(new_cert),
                    ],
                    check=True,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=15,
                )
                new_key.chmod(0o600)
                new_cert.chmod(0o600)
                ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(new_cert, new_key)
                os.link(new_key, key)
                try:
                    os.link(new_cert, cert)
                except OSError:
                    key.unlink()
                    raise
        elif entries != [True, True]:
            raise ValueError('Local HTTPS pair is incomplete; refusing to replace either file.')
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert, key)
    return cert, key


def main() -> None:
    from flask.cli import main as flask_main

    if os.environ.get('APP_ENV') != 'development':
        raise SystemExit('The VS Code automation review launcher is local-development only.')
    try:
        os.environ.update(read_inventory_scope(_SCOPE_FILE))
    except (OSError, ValueError) as exc:
        raise SystemExit(f'Cannot load local inventory review configuration: {exc}') from None
    tls_args = [arg for arg in sys.argv[1:] if arg.startswith(('--cert=', '--key='))]
    if tls_args:
        home = Path.home()
        directory = home / '.config/kaori/dev-tls'
        if tls_args != [f'--cert={directory / "localhost.crt"}', f'--key={directory / "localhost.key"}']:
            raise SystemExit('The VS Code HTTPS profile requires the standard local certificate paths.')
        try:
            ensure_local_https_pair(home)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            if isinstance(exc, subprocess.SubprocessError):
                raise SystemExit('Cannot create local HTTPS certificate with OpenSSL.') from None
            raise SystemExit(f'Cannot prepare local HTTPS certificate: {exc}') from None
    if os.getenv('KAORI_LOCAL_DEV_RELOAD') == '1' and '--reload' in sys.argv:
        root = Path(__file__).resolve().parents[1]
        # Werkzeug already watches Python modules. Also watch existing app templates and frontend files.
        paths = [
            str(file)
            for directory, kinds in (('templates', {'.html'}), ('static/js', {'.js'}), ('static/css', {'.css'}))
            for file in (root / 'app' / directory).rglob('*')
            if file.is_file() and not file.is_symlink() and file.suffix in kinds
        ]
        if paths:
            sys.argv.extend(['--extra-files', os.pathsep.join(paths)])
    flask_main()


if __name__ == '__main__':
    main()
