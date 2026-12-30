"""Read bounded artifacts from an independently mounted authority directory.

Only internal callers supply fixed directories and allowlisted filenames.
No caller-controlled filesystem path, writable mount or symbolic link is accepted.
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path


def _safe_file(info: os.stat_result, *, directory: bool = False) -> bool:
    expected_type = stat.S_ISDIR if directory else stat.S_ISREG
    return expected_type(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022


def read_authority_file(directory: Path, name: str, *, max_bytes: int = 16384) -> bytes | None:
    """Read only a bounded, root-owned regular file on an actual read-only mount."""
    if (
        not isinstance(name, str)
        or re.fullmatch(r'[a-z0-9][a-z0-9._-]{0,127}', name) is None
        or type(max_bytes) is not int
        or not 1 <= max_bytes <= 16384
    ):
        return None
    directory_fd = None
    file_fd = None
    try:
        directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        if not _safe_file(os.fstat(directory_fd), directory=True):
            return None
        if not os.fstatvfs(directory_fd).f_flag & os.ST_RDONLY:
            return None
        file_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
        info = os.fstat(file_fd)
        if not _safe_file(info) or not 0 < info.st_size <= max_bytes:
            return None
        if not os.fstatvfs(file_fd).f_flag & os.ST_RDONLY:
            return None
        with os.fdopen(file_fd, 'rb') as stream:
            file_fd = None
            content = stream.read(max_bytes + 1)
        return content if 0 < len(content) <= max_bytes else None
    except (OSError, AttributeError, ValueError):
        return None
    finally:
        if file_fd is not None:
            os.close(file_fd)
        if directory_fd is not None:
            os.close(directory_fd)


def list_authority_files(directory: Path, prefix: str, *, max_matches: int) -> tuple[str, ...] | None:
    """Enumerate a bounded fixed family on the same protected read-only authority mount."""
    if (
        not isinstance(prefix, str)
        or re.fullmatch(r'[a-z0-9][a-z0-9-]{0,90}', prefix) is None
        or type(max_matches) is not int
        or not 1 <= max_matches <= 128
    ):
        return None
    fd = None
    try:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        if not _safe_file(os.fstat(fd), directory=True) or not os.fstatvfs(fd).f_flag & os.ST_RDONLY:
            return None
        names = []
        with os.scandir(fd) as entries:
            for index, entry in enumerate(entries):
                if index >= 8192:
                    return None
                if entry.name.startswith(prefix):
                    names.append(entry.name)
                    if len(names) > max_matches:
                        return None
        return tuple(sorted(names))
    except (OSError, AttributeError, ValueError):
        return None
    finally:
        if fd is not None:
            os.close(fd)


def read_expired_deployment_receipts(directory: Path, deployment_ref: str) -> tuple[tuple[str, bytes], ...] | None:
    """Read the exact public renewal archive family, never general dotfiles.

    The ordinary authority reader deliberately excludes historical receipts.
    This narrower reader returns historical bytes only; callers must verify
    signatures, identity, chronology and the corresponding live receipt.
    """
    if not isinstance(deployment_ref, str) or re.fullmatch(r'[a-f0-9]{64}', deployment_ref) is None:
        return None
    prefix = f'.expired-deployment-{deployment_ref}.json-'
    fd = None
    try:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        if not _safe_file(os.fstat(fd), directory=True) or not os.fstatvfs(fd).f_flag & os.ST_RDONLY:
            return None
        names = []
        with os.scandir(fd) as entries:
            for index, entry in enumerate(entries):
                if index >= 8192:
                    return None
                if not entry.name.startswith(prefix):
                    continue
                if re.fullmatch(r'[a-f0-9]{64}', entry.name[len(prefix) :]) is None or len(names) >= 128:
                    return None
                names.append(entry.name)
        result = []
        for name in sorted(names):
            handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            with os.fdopen(handle, 'rb') as stream:
                info = os.fstat(stream.fileno())
                if (
                    not _safe_file(info)
                    or not 0 < info.st_size <= 16384
                    or not os.fstatvfs(stream.fileno()).f_flag & os.ST_RDONLY
                ):
                    return None
                content = stream.read(16385)
                if not 0 < len(content) <= 16384:
                    return None
                result.append((name[len(prefix) :], content))
        return tuple(result)
    except (OSError, AttributeError, ValueError):
        return None
    finally:
        if fd is not None:
            os.close(fd)
