"""Metadata-only candidate admission helpers; never output credential material."""
from __future__ import annotations

import os
import stat
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path


def receipt_current(raw: str, expected: str, now: datetime) -> bool:
    binding, sep, timestamp = raw.removesuffix('\n').rpartition(' ')
    if not sep or binding != expected or '\n' in binding:
        return False
    try:
        observed = datetime.strptime(timestamp, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=UTC)
        return timedelta(0) <= now - observed <= timedelta(minutes=10)
    except ValueError:
        return False


def distinct_readers(paths: list[Path], *, jwt: bool = False) -> bool:
    if (jwt and not 4 <= len(paths) <= 16) or (not jwt and len(paths) != 4):
        return False
    values: list[bytes] = []
    identities: set[tuple[int, int]] = set()
    for path in paths:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1:
                return False
            identity = (info.st_dev, info.st_ino)
            value = handle.read(8193 if jwt else 4098).removesuffix(b'\n')
            if identity in identities:
                return False
            if jwt:
                if not 0 < len(value) <= 8192 or not value.startswith(b'-----BEGIN PRIVATE KEY-----'):
                    return False
                # DER public identity, not a raw PEM comparison (format changes cannot hide reuse).
                result = subprocess.run(
                    ['openssl', 'pkey', '-in', '/dev/stdin', '-passin', 'pass:', '-pubout', '-outform', 'DER'],
                    input=value + b'\n', stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    timeout=5, check=False,
                )
                if result.returncode != 0 or not result.stdout:
                    return False
                value = result.stdout
            elif not 1 <= len(value) <= 4096 or any(not 33 <= byte <= 126 for byte in value):
                return False
            if value in values:
                return False
            identities.add(identity)
            values.append(value)
    return True


def main() -> None:
    try:
        mode, *args = sys.argv[1:]
        if mode == 'receipt' and len(args) == 2:
            path, expected = args
            with Path(path).open('rb') as handle:
                raw = handle.read(8193)
            valid = len(raw) <= 8192 and receipt_current(raw.decode('ascii'), expected, datetime.now(UTC))
        elif mode in ('distinct', 'distinct-jwt'):
            valid = distinct_readers([Path(path) for path in args], jwt=mode == 'distinct-jwt')
        else:
            valid = False
        if not valid:
            raise ValueError('Admission denied')
    except (ValueError, OSError, subprocess.SubprocessError):
        raise SystemExit('ABORT: Report activation evidence or delivery unqualified') from None


if __name__ == '__main__':
    main()
