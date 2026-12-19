"""Persist one-use transition operation IDs before touching services."""

import os
from pathlib import Path
import re
import stat
from uuid import UUID


class ConsumptionRefused(ValueError):
    """The operation was used already or durable consumption was not proven."""


def consume_approval(state: Path, operation: str, digest: str) -> None:
    """Claim an already verified operation under the installer's lifecycle lock.

    A partial record is intentionally retained and also blocks reuse. This
    component never clears records or releases a recovery fence.
    """
    try:
        identity = UUID(operation)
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
            fd = os.open(
                f"native-transition-{operation}.spent",
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=directory,
            )
            with os.fdopen(fd, "wb") as record:
                os.fchmod(record.fileno(), 0o600)
                record.write(f"native-transition-v1 {digest}\n".encode("ascii"))
                record.flush()
                os.fsync(record.fileno())
            os.fsync(directory)
        finally:
            os.close(directory)
    except (AttributeError, OSError, TypeError, ValueError):
        raise ConsumptionRefused("operation already used or durable consumption unconfirmed") from None
