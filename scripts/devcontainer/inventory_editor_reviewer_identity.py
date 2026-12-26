"""Prepare isolated local reviewer signing custody. Never activates Publish."""

from __future__ import annotations

import fcntl
import json
import os
import re
import runpy
import stat
from dataclasses import asdict, dataclass
from pathlib import Path
from uuid import UUID

_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True, slots=True)
class ReviewerBinding:
    project: str
    cluster: str
    connection: int
    reviewer_id: int


def prepare_reviewer_identity(home: Path, binding: ReviewerBinding) -> bytes:
    if (
        not home.is_absolute()
        or home.resolve(strict=True) != home
        or not re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', binding.project)
        or str(UUID(binding.cluster)) != binding.cluster
        or any(type(i) is not int or not 0 < i < 2**63 for i in (binding.connection, binding.reviewer_id))
        or not 0 < os.getuid() < 2**31
    ):
        raise ValueError('Invalid local reviewer target.')
    info = home.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError('Unsafe local reviewer home.')

    installer = runpy.run_path(str(_ROOT / '.devcontainer/initialize-portable.py'))
    custody = home / '.kaori-inventory-reviewers' / binding.project
    for directory in (custody.parent, custody):
        installer['_private_signer_directory'](directory)
    record = (
        json.dumps({'schema': 'kaori.inventory.editor_reviewer_binding.v1', **asdict(binding)}, sort_keys=True).encode(
            'ascii'
        )
        + b'\n'
    )
    path = custody / 'binding.json'
    fd = os.open(custody / '.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, 'rb') as lock:
        entry = os.fstat(lock.fileno())
        if (
            not stat.S_ISREG(entry.st_mode)
            or entry.st_uid != os.getuid()
            or entry.st_mode & 0o077
            or entry.st_nlink != 1
        ):
            raise ValueError('Unqualified reviewer custody lock.')
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not os.path.lexists(path):
            if any(os.path.lexists(custody / name) for name in ('root.key', 'root.pub')):
                raise ValueError('Existing reviewer key has no local binding.')
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), 'wb') as target:
                target.write(record)
                target.flush()
                os.fsync(target.fileno())
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as source:
            entry = os.fstat(source.fileno())
            if (
                not stat.S_ISREG(entry.st_mode)
                or entry.st_uid != os.getuid()
                or stat.S_IMODE(entry.st_mode) != 0o600
                or entry.st_nlink != 1
                or source.read(4097) != record
            ):
                raise ValueError('Existing reviewer binding differs; preserve original custody.')
        pin = installer['ensure_deployment_signer'](custody)
    if not isinstance(pin, bytes) or re.fullmatch(rb'[a-f0-9]{64}\n', pin) is None:
        raise ValueError('Reviewer pin was not qualified.')
    return pin
