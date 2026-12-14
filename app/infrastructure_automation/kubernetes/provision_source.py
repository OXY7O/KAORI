"""Read-only Kubespray provisioning source identity; no execution authority."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from hashlib import sha1, sha256
from pathlib import Path
from typing import Literal

from app.platform_operations.jobs.fingerprint import payload_fingerprint

_OPERATIONS_REVISION = '1c851dea7bc18ebe87598b8838f0a8ea522f79be'
_PROFILE_BLOB = '1137b46ad1bfcdfce206cb5905202a6e8438ae5b'
_PROFILE_SHA256 = '2308143461748a9f0fab7f8e1d0bb91d7146c2441e2a3f58fd000426320dc398'
_UPSTREAM_COMMIT = '9751ea6f63244e433a7a6263d9ecf381e57bb8e9'
_UPSTREAM_TREE = 'b9569034f0bd7b044bc508d8b1cbfc5ef29b2c61'
_MAX_SOURCE_BYTES = 12 * 1024 * 1024
_MAX_ENTRIES = 2500
_MAX_DEPTH = 32


@dataclass(frozen=True, slots=True)
class ProvisionSourceCandidate:
    operations_revision: str
    profile_sha256: str
    upstream_commit: str
    upstream_tree: str
    entrypoint: Literal['cluster.yml'] = 'cluster.yml'
    execution_authorized: Literal[False] = False


@dataclass(slots=True)
class _Budget:
    device: int
    entries: int = 0
    size: int = 0


def _object_id(kind: bytes, data: bytes) -> bytes:
    return sha1(kind + b' ' + str(len(data)).encode('ascii') + b'\0' + data, usedforsecurity=False).digest()


def _read_regular(path: Path, expected: os.stat_result, budget: _Budget) -> bytes:
    budget.size += expected.st_size
    if budget.size > _MAX_SOURCE_BYTES:
        raise ValueError('Source budget exceeded')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        observed = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(observed.st_mode)
            or observed.st_ino != expected.st_ino
            or observed.st_dev != expected.st_dev
            or observed.st_size != expected.st_size
        ):
            raise ValueError('Source entry changed')
        raw = stream.read(expected.st_size + 1)
    if len(raw) != expected.st_size:
        raise ValueError('Source entry changed')
    return raw


def _tree_id(directory: Path, *, root: Path, budget: _Budget, depth: int = 0) -> bytes:
    if (
        depth > _MAX_DEPTH
        or directory.resolve(strict=True) != directory
        or not os.statvfs(directory).f_flag & os.ST_RDONLY
    ):
        raise ValueError('Unsafe source directory')
    entries = []
    with os.scandir(directory) as listing:
        for entry in listing:
            budget.entries += 1
            if budget.entries > _MAX_ENTRIES or entry.name.casefold() == '.git':
                raise ValueError('Unqualified source entry')
            name = os.fsencode(entry.name)
            path = Path(entry.path)
            mode = entry.stat(follow_symlinks=False)
            if mode.st_dev != budget.device:
                raise ValueError('Unexpected device in source tree')
            if not stat.S_ISLNK(mode.st_mode) and not os.statvfs(path).f_flag & os.ST_RDONLY:
                raise ValueError('Unexpected mutable mount in source tree')
            if stat.S_ISREG(mode.st_mode):
                git_mode = b'100755' if mode.st_mode & stat.S_IXUSR else b'100644'
                digest = _object_id(b'blob', _read_regular(path, mode, budget))
            elif stat.S_ISDIR(mode.st_mode):
                git_mode = b'40000'
                digest = _tree_id(path, root=root, budget=budget, depth=depth + 1)
            elif stat.S_ISLNK(mode.st_mode):
                git_mode = b'120000'
                destination = os.readlink(path)
                if os.path.isabs(destination) or not path.resolve(strict=True).is_relative_to(root):
                    raise ValueError('Unqualified source symlink')
                digest = _object_id(b'blob', os.fsencode(destination))
            else:
                raise ValueError('Unsupported source entry')
            sort_key = name + (b'/' if git_mode == b'40000' else b'')
            entries.append((sort_key, git_mode + b' ' + name + b'\0' + digest))
    return _object_id(b'tree', b''.join(content for _, content in sorted(entries)))


def review_provision_source(
    *, profile: bytes, snapshot: Path, operations_revision: str
) -> ProvisionSourceCandidate | None:
    """Qualify exact candidate bytes from an already mounted read-only checkout.

    Does not admit the candidate, authenticate the worker, start Ansible, or
    modify a checkout. The following execution stage must use this same mount.
    """
    if (
        operations_revision != _OPERATIONS_REVISION
        or type(profile) is not bytes
        or not 0 < len(profile) <= 16_384
        or _object_id(b'blob', profile).hex() != _PROFILE_BLOB
        or sha256(profile).hexdigest() != _PROFILE_SHA256
        or not snapshot.is_absolute()
    ):
        return None
    try:
        if not os.statvfs(snapshot).f_flag & os.ST_RDONLY:
            return None
        if _tree_id(snapshot, root=snapshot, budget=_Budget(snapshot.stat().st_dev)).hex() != _UPSTREAM_TREE:
            return None
        return ProvisionSourceCandidate(
            operations_revision, sha256(profile).hexdigest(), _UPSTREAM_COMMIT, _UPSTREAM_TREE
        )
    except (OSError, RuntimeError, ValueError):
        return None


def provision_source_fingerprint(candidate: object) -> str | None:
    """Bind the exact apply bundle independently from the Plan review source."""
    if (
        type(candidate) is not ProvisionSourceCandidate
        or candidate.operations_revision != _OPERATIONS_REVISION
        or candidate.profile_sha256 != _PROFILE_SHA256
        or candidate.upstream_commit != _UPSTREAM_COMMIT
        or candidate.upstream_tree != _UPSTREAM_TREE
        or candidate.entrypoint != 'cluster.yml'
        or candidate.execution_authorized is not False
    ):
        return None
    return payload_fingerprint(
        {
            'schema': 'kaori.kubespray.provision_source.v1',
            'operations_revision': candidate.operations_revision,
            'profile_sha256': candidate.profile_sha256,
            'upstream_commit': candidate.upstream_commit,
            'upstream_tree': candidate.upstream_tree,
            'entrypoint': candidate.entrypoint,
        }
    )
