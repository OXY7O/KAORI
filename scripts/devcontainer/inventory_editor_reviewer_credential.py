"""One-time local reviewer credential enrollment outside the editor runtime."""

from __future__ import annotations

import argparse
import getpass
import hashlib
import hmac
import json
import os
import re
import runpy
import secrets
import stat
import sys
import tempfile
from pathlib import Path

_NAME = 'reviewer-credential.json'
_SCHEMA = 'kaori.inventory.editor_reviewer_credential.v1'
_ROOT = Path(__file__).resolve().parents[2]


def _protected_directory(directory: Path) -> None:
    info = directory.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or directory.resolve(strict=True) != directory
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise ValueError('Reviewer custody is not protected.')


def _protected_bytes(directory: Path, name: str) -> bytes:
    _protected_directory(directory)
    fd = os.open(directory / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
            or not 0 < info.st_size <= 1024
        ):
            raise ValueError('Reviewer credential file is not protected.')
        return stream.read(1025)


def _record(directory: Path) -> tuple[bytes, bytes]:
    data = json.loads(_protected_bytes(directory, _NAME))
    if (
        type(data) is not dict
        or data.keys() != {'schema', 'salt', 'verifier'}
        or data['schema'] != _SCHEMA
        or not isinstance(data['salt'], str)
        or re.fullmatch(r'[a-f0-9]{32}', data['salt']) is None
        or not isinstance(data['verifier'], str)
        or re.fullmatch(r'[a-f0-9]{128}', data['verifier']) is None
    ):
        raise ValueError('Reviewer credential record invalid.')
    return bytes.fromhex(data['salt']), bytes.fromhex(data['verifier'])


def _derive(password: bytes, salt: bytes) -> bytes:
    return hashlib.scrypt(password, salt=salt, n=32768, r=8, p=3, maxmem=64 * 1024 * 1024, dklen=64)


def reviewer_credential_enrolled(directory: Path) -> bool:
    try:
        _record(directory)
    except (OSError, ValueError, TypeError):
        return False
    return True


def verify_reviewer_credential(directory: Path, password: bytes) -> bool:
    if type(password) is not bytes or not 16 <= len(password) <= 512:
        return False
    try:
        salt, verifier = _record(directory)
        return hmac.compare_digest(_derive(password, salt), verifier)
    except (OSError, ValueError, TypeError):
        return False


def enroll_reviewer_credential(directory: Path, password: bytes, confirmation: bytes) -> None:
    _protected_directory(directory)
    target = directory / _NAME
    if os.path.lexists(target):
        raise ValueError('Reviewer credential is already enrolled; use the approved rotation process.')
    if type(password) is not bytes or not 16 <= len(password) <= 512:
        raise ValueError('Choose a distinct reviewer passphrase between 16 and 512 UTF-8 bytes.')
    if type(confirmation) is not bytes or not hmac.compare_digest(password, confirmation):
        raise ValueError('Reviewer passphrases do not match.')
    salt = secrets.token_bytes(16)
    raw = json.dumps({'schema': _SCHEMA, 'salt': salt.hex(), 'verifier': _derive(password, salt).hex()}).encode()
    with tempfile.TemporaryDirectory(dir=directory, prefix='.reviewer-credential-') as temp:
        path = Path(temp) / 'verifier'
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(path, target, follow_symlinks=False)
        except FileExistsError:
            raise ValueError('Reviewer credential is already enrolled; preserve existing custody.') from None
    if not verify_reviewer_credential(directory, password):
        raise ValueError('Reviewer credential readback failed; preserve custody.')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', required=True)
    parser.add_argument('--status', action='store_true')
    args = parser.parse_args()
    installer = runpy.run_path(str(_ROOT / '.devcontainer/initialize-portable.py'))
    identity = installer['checkout_identity'](sys.platform, str(_ROOT), os.environ.get('WSL_DISTRO_NAME', ''))
    if args.project != 'kaori-dev-fresh-vscode-' + identity[:16]:
        raise ValueError('Reviewer setup requires the exact original local checkout.')
    custody = Path.home() / '.kaori-inventory-reviewers' / args.project
    binding = json.loads(_protected_bytes(custody, 'binding.json'))
    if binding.get('schema') != 'kaori.inventory.editor_reviewer_binding.v1' or binding.get('project') != args.project:
        raise ValueError('Reviewer custody is not bound to this target.')
    if args.status:
        print('REVIEWER_CREDENTIAL=' + ('ENROLLED' if reviewer_credential_enrolled(custody) else 'NOT_ENROLLED'))
        return 0
    if not all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)):
        raise ValueError('Enroll only in a private interactive installer terminal.')
    if reviewer_credential_enrolled(custody):
        print('Reviewer credential already enrolled. No replacement was made.')
        return 0
    print('KAORI X300: one-time reviewer credential enrollment for Publish Inventory.')
    print('Use a new passphrase, not your KAORI login or OpenBao credentials. No inventory will be published.')
    password = getpass.getpass('New reviewer passphrase (at least 16 characters): ').encode('utf-8')
    confirm = getpass.getpass('Confirm reviewer passphrase: ').encode('utf-8')
    enroll_reviewer_credential(custody, password, confirm)
    print('Reviewer credential enrolled. Publisher is still inactive.')
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (ValueError, OSError, KeyboardInterrupt, EOFError) as exc:
        detail = str(exc) if isinstance(exc, ValueError) else 'No enrollment was confirmed.'
        raise SystemExit(detail) from None
