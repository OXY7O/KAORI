"""Bounded local startup envelope reader; native provenance is deployment-owned."""

from __future__ import annotations

import json
import os
import stat

_MAX_DOCUMENT_BYTES = 32768


class ProtectedStartupMaterialError(ValueError):
    """Sanitized local delivery failure."""


def _deny() -> ProtectedStartupMaterialError:
    return ProtectedStartupMaterialError('Protected startup material is unavailable or unqualified.')


def parse_version(value: object) -> int:
    if (
        type(value) not in (str, int)
        or not str(value).isascii()
        or not str(value).isdigit()
        or len(str(value)) > 10
        or not 1 <= int(str(value)) <= 2_147_483_647
    ):
        raise _deny()
    return int(str(value))


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise _deny()
        result[key] = value
    return result


def read_protected_material(path: str, *, version: int) -> object:
    """Validate a protected envelope, not native authority or provenance."""
    try:
        if not os.path.isabs(path) or type(version) is not int or version <= 0:
            raise _deny()
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600
                or not 1 <= info.st_size <= _MAX_DOCUMENT_BYTES
            ):
                raise _deny()
            raw = stream.read(_MAX_DOCUMENT_BYTES + 1)
        if len(raw) > _MAX_DOCUMENT_BYTES:
            raise _deny()
        envelope = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_object)
        if (
            type(envelope) is not dict
            or set(envelope) != {'version', 'material'}
            or type(envelope['version']) is not int
            or envelope['version'] != version
        ):
            raise _deny()
        return envelope['material']
    except Exception:
        raise _deny() from None
