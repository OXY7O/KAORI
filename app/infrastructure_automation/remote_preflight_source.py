"""Exact disabled remote preflight source candidate (#5186).

Review-only. The accepted Kubespray profile and localhost pilot pins remain
unchanged. A clean candidate checkout does not admit remote execution.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from app.infrastructure_automation.source import AutomationPilotDenied, _git

REMOTE_CANDIDATE_SHA = '9e2ca3e636a0d088eddc195fefe8733f5eee979a'
REMOTE_OPERATION = 'linux.remote_preflight.v1'
REMOTE_PLAYBOOK = 'ansible/playbooks/linux_remote_preflight.yml'
REMOTE_MANIFEST = 'automation/remote_preflight_candidate.json'
REMOTE_GROUP = 'kaori_remote_pilot'

_ALLOWED_ORIGINS = frozenset(
    {
        'https://github.com/OXY7O/kaori-operations.git',
        'https://github.com/OXY7O/kaori-operations',
        'git@github.com:OXY7O/kaori-operations.git',
    }
)
_EXPECTED_BLOBS = {
    REMOTE_PLAYBOOK: '0a7882fa033c92cc87dcffbbd45f0beb15fc396a',
    REMOTE_MANIFEST: '103972e2bc91d6aff70f154f29c3f532bb1e26d1',
    'ansible/ansible.cfg': '8373b2c91bc416cfd46c10069d12780d78e48f91',
    'execution-environments/requirements.txt': '1765812c981fc4bca9acd782a4f6584c7ce0e8bb',
}
_EXPECTED_MANIFEST = {
    'schema_version': 1,
    'kind': 'remote_read_only_source_candidate',
    'operation': REMOTE_OPERATION,
    'playbook': REMOTE_PLAYBOOK,
    'mode': 'read_only',
    'become': False,
    'execution_enabled': False,
    'mutation_authorized': False,
    'inventory': 'canonical_kaori_worker_generated',
    'limit': REMOTE_GROUP,
    'target': {
        'environment': 'nonproduction',
        'allocation': 'existing_linux_hosts',
        'control_plane_count': 1,
        'worker_count': 2,
    },
    'facts_contract': 'linux.remote_preflight.facts.v1',
}


@dataclass(frozen=True, slots=True)
class RemoteSourceReview:
    revision: str
    fingerprint: str
    execution_authorized: bool = False


def _raw_blob(content: bytes) -> str:
    # Git SHA-1 blob identity, not an independent signature or trust authority.
    return hashlib.sha1(f'blob {len(content)}\0'.encode('ascii') + content, usedforsecurity=False).hexdigest()


def _read_pinned_blob(root: Path, filename: str, expected: str) -> bytes:
    """Read bounded regular-file bytes with no Git checkout filters."""
    path = root / filename
    if path.resolve(strict=True) != path:
        raise AutomationPilotDenied('Remote review source file is unqualified')
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 65536:
            raise AutomationPilotDenied('Remote review source file is unqualified')
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            content = stream.read(65537)
        if len(content) != info.st_size or _raw_blob(content) != expected:
            raise AutomationPilotDenied('Remote review source blob is unqualified')
        return content
    finally:
        os.close(fd)


def _review_source_bytes(source_path: str) -> tuple[RemoteSourceReview, dict[str, bytes]]:
    """Check exact Git identity and actual reviewed bytes; no Ansible invocation."""
    try:
        root = Path(source_path).resolve(strict=True)
        if not root.is_dir() or _git(root, 'rev-parse', '--show-toplevel') != str(root):
            raise AutomationPilotDenied('Remote review source is not an exact Git root')
        if _git(root, 'remote', 'get-url', 'origin') not in _ALLOWED_ORIGINS:
            raise AutomationPilotDenied('Remote review source origin is unqualified')
        if _git(root, 'rev-parse', 'HEAD') != REMOTE_CANDIDATE_SHA:
            raise AutomationPilotDenied('Remote review source revision is unqualified')
        if _git(root, 'status', '--porcelain', '--untracked-files=all'):
            raise AutomationPilotDenied('Remote review source contains uncommitted changes')
        contents = {
            filename: _read_pinned_blob(root, filename, expected_blob)
            for filename, expected_blob in _EXPECTED_BLOBS.items()
        }
        manifest = json.loads(contents[REMOTE_MANIFEST].decode('utf-8'))
        # Compare canonical wire shape, not Python equality (True == 1).
        if json.dumps(manifest, sort_keys=True) != json.dumps(_EXPECTED_MANIFEST, sort_keys=True):
            raise AutomationPilotDenied('Remote review operation is unqualified')
    except (OSError, TypeError, ValueError, RuntimeError) as exc:
        raise AutomationPilotDenied('Remote preflight source review is unavailable') from exc
    material = {
        'schema': 'kaori.automation.remote_source_review.v1',
        'revision': REMOTE_CANDIDATE_SHA,
        'blobs': _EXPECTED_BLOBS,
    }
    digest = hashlib.sha256(json.dumps(material, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return RemoteSourceReview(REMOTE_CANDIDATE_SHA, digest), contents


def review_remote_source_candidate(source_path: str) -> RemoteSourceReview:
    """Review exact raw source bytes, not checkout filters or a runtime permit."""
    review, _ = _review_source_bytes(source_path)
    return review


@dataclass(frozen=True, slots=True, repr=False)
class RemoteSourceSnapshot:
    root: Path
    review: RemoteSourceReview
    execution_authorized: bool = False


@contextmanager
def prepare_remote_source_candidate(source_path: str) -> Iterator[RemoteSourceSnapshot]:
    """Stage only verified allowlisted source bytes, with ordinary-exit cleanup.

    Nonsecret review material only. No inventory, plugins, Git metadata,
    credential files, environment or Runner invocation. The future worker
    must separately admit source/runtime/target and isolate Runner.
    """
    review, contents = _review_source_bytes(source_path)
    with TemporaryDirectory(prefix='kaori-remote-source-') as directory:
        root = Path(directory)
        try:
            root.chmod(0o700)
            for filename, content in contents.items():
                path = root / filename
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                for parent in path.parents:
                    if parent == root:
                        break
                    parent.chmod(0o700)
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
                with os.fdopen(fd, 'wb') as stream:
                    os.fchmod(stream.fileno(), 0o600)
                    stream.write(content)
                if _read_pinned_blob(root, filename, _EXPECTED_BLOBS[filename]) != content:
                    raise AutomationPilotDenied('Remote review source snapshot is unqualified')
        except (OSError, ValueError, TypeError, RuntimeError):
            raise AutomationPilotDenied('Remote review source snapshot is unavailable') from None
        yield RemoteSourceSnapshot(root, review)
