"""Prepare one atomic, private editor review bundle; never launch services."""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from app.infrastructure_automation.kubernetes.inventory_publication_handoff import PublicationDispatch
from app.security.protected_startup_material import _unique_object
from app.security.runtime_connection_contract import qualify_database_payload
from scripts.devcontainer.inventory_editor_launch import (
    REVIEWER_GID,
    REVIEWER_UID,
    qualify_receiver_database_material,
    receiver_request_scope,
)
from scripts.devcontainer.inventory_editor_reviewer_identity import ReviewerBinding

_MAXIMUM = {'binding.json': 1024, 'root.pub': 128, 'root.key': 1024, 'reviewer-credential.json': 1024,
            'tls.crt': 8192, 'tls.key': 8192}


def _write(path: Path, raw: bytes, uid: int, gid: int, mode: int) -> None:
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_NOFOLLOW | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as stream:
        os.fchown(stream.fileno(), uid, gid)
        stream.write(raw)
        stream.flush()
        os.fchmod(stream.fileno(), mode)
        os.fsync(stream.fileno())


def _directory(path: Path, uid: int, gid: int, mode: int) -> None:
    path.mkdir(mode=0o700)
    os.chown(path, uid, gid)
    path.chmod(mode)


def _sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def stage_editor_review_material(
    enrollment_root: Path,
    *,
    binding: ReviewerBinding,
    dispatch: PublicationDispatch,
    expected_request_event_id: int,
    database_version: int,
    receiver_db: bytes,
    reviewer_db: bytes,
    custody: Mapping[str, bytes],
) -> None:
    """Stage caller-qualified material beneath one already admitted enrollment.

    The installer owns validating the source of the custody and DB material.
    The caller supplies the original request ID from its verified committed
    decision, not operator input. The receiver re-resolves it before binding.
    Nothing here accepts paths or material from the application or browser.
    """
    if (
        os.geteuid() != 0
        or not enrollment_root.is_absolute()
        or enrollment_root.resolve(strict=True) != enrollment_root
        or not re.fullmatch(r'[a-f0-9]{64}', enrollment_root.name)
        or enrollment_root.parent.name != 'inventory-publisher'
        or enrollment_root.parent.parent.name != binding.project
        or not re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', binding.project)
        or (binding.cluster, binding.connection) != (dispatch.scope.cluster, dispatch.scope.connection)
        or any(type(n) is not int or not 0 < n < 2**63 for n in (
            binding.reviewer_id, dispatch.actor, dispatch.review_event, dispatch.scope.provider_id,
        ))
        or binding.reviewer_id == dispatch.actor
        or type(expected_request_event_id) is not int
        or not 0 < expected_request_event_id < dispatch.review_event
        or REVIEWER_UID in (dispatch.scope.web_uid, dispatch.scope.writer_uid)
        or type(database_version) is not int or not 0 < database_version <= 2_147_483_647
        or set(custody) != _MAXIMUM.keys()
        or any(type(custody[key]) is not bytes or not 0 < len(custody[key]) <= limit
               for key, limit in _MAXIMUM.items())
    ):
        raise ValueError('Editor review installation material is not qualified.')
    for raw, qualify in ((receiver_db, qualify_receiver_database_material), (reviewer_db, qualify_database_payload)):
        if type(raw) is not bytes or not 0 < len(raw) <= 32768:
            raise ValueError('Editor review DB material is not qualified.')
        envelope = json.loads(raw, object_pairs_hook=_unique_object)
        if (
            type(envelope) is not dict or set(envelope) != {'version', 'material'}
            or type(envelope['version']) is not int or envelope['version'] != database_version
        ):
            raise ValueError('Editor review DB envelope version changed.')
        qualify(envelope['material'])
    record = json.loads(custody['binding.json'], object_pairs_hook=_unique_object)
    expected = {'schema': 'kaori.inventory.editor_reviewer_binding.v1', **asdict(binding)}
    if type(record) is not dict or record.keys() != expected.keys() or any(
        type(record[k]) is not type(v) or record[k] != v for k, v in expected.items()
    ):
        raise ValueError('Reviewer custody does not match the installed review.')
    key = load_pem_private_key(custody['root.key'], password=None)
    pin = custody['root.pub'].strip()
    if not isinstance(key, Ed25519PrivateKey) or key.public_key().public_bytes_raw().hex().encode() != pin:
        raise ValueError('Reviewer signing pin does not match the protected custody.')
    tls_pin = x509.load_pem_x509_certificate(custody['tls.crt']).fingerprint(hashes.SHA256()).hex()
    config = json.dumps({
        'schema': 'kaori.inventory.editor_runtime.v1', **asdict(binding), 'actor': dispatch.actor,
        'review_event': dispatch.review_event, 'provider_id': dispatch.scope.provider_id, 'tls_sha256': tls_pin,
    }, sort_keys=True).encode('ascii')
    fd = os.open(enrollment_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        meta = os.fstat(fd)
        if meta.st_uid != 0 or stat.S_IMODE(meta.st_mode) & 0o022:
            raise ValueError('Publisher enrollment is not protected.')
        fcntl.flock(fd, fcntl.LOCK_EX)
        destination = enrollment_root / 'editor-review'
        if os.path.lexists(destination):
            raise ValueError('Preserve the existing editor review installation.')
        with TemporaryDirectory(prefix='.editor-stage-', dir=enrollment_root) as temp:
            stage = Path(temp) / 'editor-review'
            _directory(stage, 0, 0, 0o711)
            _directory(stage / 'config', 0, 0, 0o755)
            _directory(stage / 'channel', 0, REVIEWER_GID, 0o710)
            _directory(stage / 'authority', 0, 0, 0o755)
            _directory(stage / 'custody', REVIEWER_UID, REVIEWER_GID, 0o700)
            _directory(stage / 'custody' / 'reviewer-tls', REVIEWER_UID, REVIEWER_GID, 0o700)
            _write(stage / 'config' / 'review.json', config, 0, 0, 0o444)
            receiver_request = json.dumps({
                **receiver_request_scope(binding, dispatch), 'request_event': expected_request_event_id,
            }, sort_keys=True).encode('ascii')
            _write(stage / 'config' / 'receiver.json', receiver_request, 0, 0, 0o444)
            _write(stage / 'authority' / 'editor-publish-reviewer.pub', pin + b'\n', 0, 0, 0o444)
            _write(stage / 'receiver-postgresql-runtime.json', receiver_db, 0, 0, 0o600)
            _write(stage / 'reviewer-postgresql-runtime.json', reviewer_db, REVIEWER_UID, REVIEWER_GID, 0o600)
            for name, raw in custody.items():
                directory = stage / 'custody'
                if name.startswith('tls.'):
                    directory /= 'reviewer-tls'
                _write(directory / name, raw, REVIEWER_UID, REVIEWER_GID, 0o600)
            for directory in ('custody/reviewer-tls', 'custody', 'channel', 'authority', 'config', '.'):
                _sync_directory(stage / directory)
            stage.rename(destination)
            os.fsync(fd)
    finally:
        os.close(fd)
