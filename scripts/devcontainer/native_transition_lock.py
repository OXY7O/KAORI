"""Existing native installer lock protocol, shared by transition authority paths."""

import fcntl
import os
import stat
from pathlib import Path


def lock_file(directory: Path) -> int:
    if not directory.is_absolute() or directory.resolve(strict=True) != directory:
        raise ValueError("noncanonical lifecycle directory")
    owner = os.getuid()
    parent = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(parent)
        if info.st_uid != owner or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError("nonprivate lifecycle directory")
        lock = os.open("lifecycle.lock", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        try:
            info = os.fstat(lock)
            if (
                info.st_uid != owner or not stat.S_ISREG(info.st_mode)
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
            ):
                raise ValueError("lifecycle lock not qualified")
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException:
            os.close(lock)
            raise
        return lock
    finally:
        os.close(parent)
