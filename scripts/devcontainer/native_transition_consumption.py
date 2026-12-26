"""Persist one-use transition operation IDs before touching services."""

import hashlib
import os
import re
import stat
from pathlib import Path
from uuid import UUID

AUTHORITY_FORMATS = {
    'signed': 'native-transition-v1',
    'local-dev': 'native-transition-local-dev-v1',
}


def consumed_record(kind: str, digest: str) -> bytes:
    if kind not in AUTHORITY_FORMATS or not re.fullmatch(r'[a-f0-9]{64}', digest):
        raise ValueError('invalid transition authority kind or pin')
    return f'{AUTHORITY_FORMATS[kind]} {digest}\n'.encode('ascii')


class ConsumptionRefused(ValueError):
    """The operation was used already or durable consumption was not proven."""


def consume_approval(state: Path, operation: str, digest: str, *, authority_kind: str = 'signed') -> None:
    """Claim an already verified operation under the installer's lifecycle lock.

    A partial record is intentionally retained and also blocks reuse. This
    component never clears records or releases a recovery fence.
    """
    try:
        identity = UUID(operation)
        marker = consumed_record(authority_kind, digest)
        if (
            str(identity) != operation or identity.int == 0
            or not re.fullmatch(r"[a-f0-9]{64}", digest)
            or not state.is_absolute() or state.resolve(strict=True) != state
        ):
            raise ConsumptionRefused
        directory = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(directory)
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise ConsumptionRefused
            if authority_kind == 'local-dev':
                receipt = os.open(
                    f'native-transition-{operation}.local-confirmed.json',
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory,
                )
                with os.fdopen(receipt, 'rb') as source:
                    info = os.fstat(source.fileno())
                    if (
                        not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                        or info.st_uid != os.getuid() or info.st_nlink != 1
                        or not 0 < info.st_size <= 4096
                        or hashlib.sha256(source.read(4097)).hexdigest() != digest
                    ):
                        raise ConsumptionRefused
            fd = os.open(
                f"native-transition-{operation}.spent",
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=directory,
            )
            with os.fdopen(fd, "wb") as record:
                os.fchmod(record.fileno(), 0o600)
                record.write(marker)
                record.flush()
                os.fsync(record.fileno())
            os.fsync(directory)
        finally:
            os.close(directory)
    except (AttributeError, OSError, TypeError, ValueError):
        raise ConsumptionRefused("operation already used or durable consumption unconfirmed") from None


def record_local_confirmation(state: Path, operation: str, payload: bytes) -> None:
    """Durably retain the non-secret exact operator confirmation before consumption."""
    try:
        identity = UUID(operation)
        if (
            str(identity) != operation or not identity.int
            or type(payload) is not bytes or not 0 < len(payload) <= 4096 or not payload.isascii()
            or not state.is_absolute() or state.resolve(strict=True) != state
        ):
            raise ConsumptionRefused
        directory = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(directory)
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise ConsumptionRefused
            fd = os.open(
                f'native-transition-{operation}.local-confirmed.json',
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory,
            )
            with os.fdopen(fd, 'wb') as receipt:
                receipt.write(payload)
                receipt.flush()
                os.fsync(receipt.fileno())
            os.fsync(directory)
        finally:
            os.close(directory)
        consume_approval(
            state, operation, hashlib.sha256(payload).hexdigest(), authority_kind='local-dev',
        )
    except (OSError, ValueError, TypeError):
        raise ConsumptionRefused('Local confirmation already recorded or durability unqualified.') from None
