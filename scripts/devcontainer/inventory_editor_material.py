"""Prepare one atomic, private editor review bundle; never launch services."""

from __future__ import annotations

import fcntl
import json
import os
import re
import secrets
import shutil
import stat
from collections.abc import Callable, Mapping
from dataclasses import asdict
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, load_pem_private_key
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError

from app.infrastructure_automation.kubernetes.inventory_document import pilot_networks
from app.infrastructure_automation.kubernetes.inventory_publication_handoff import PublicationDispatch, PublisherScope
from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
from app.security.inventory_reviewer_locks import qualify_reviewer_database_material
from app.security.protected_startup_material import _unique_object
from app.security.runtime_connection_contract import qualify_database_payload
from scripts.devcontainer.inventory_editor_launch import (
    AUTHENTICATION_UID,
    REVIEWER_GID,
    REVIEWER_UID,
    _pending_authentication_startup,
    qualify_pending_authentication_database_material,
    qualify_receiver_database_material,
    receiver_request_scope,
    verify_receiver_privileges,
)
from scripts.devcontainer.inventory_editor_reviewer_confirmation import PendingReviewerRequest
from scripts.devcontainer.inventory_editor_reviewer_identity import ReviewerBinding
from scripts.devcontainer.inventory_editor_reviewer_tls import CANONICAL_REVIEWER_HOST, _check, prepare_reviewer_tls
from scripts.server_database_boundary import (
    provision_editor_inventory_receiver,
    provision_native_pending_inventory_roles,
)

_MAXIMUM = {'binding.json': 1024, 'root.pub': 128, 'root.key': 1024, 'reviewer-credential.json': 1024,
            'tls.crt': 8192, 'tls.key': 8192}


def _write(path: Path, raw: bytes, uid: int, gid: int, mode: int) -> None:
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_NOFOLLOW | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as stream:
        stream.write(raw)
        stream.flush()
        # Apply the exact mode before transferring custody; no CAP_FOWNER.
        os.fchmod(stream.fileno(), mode)
        os.fchown(stream.fileno(), uid, gid)
        os.fsync(stream.fileno())


def _directory(path: Path, uid: int, gid: int, mode: int) -> None:
    path.mkdir(mode=0o700)
    path.chmod(mode)
    os.chown(path, uid, gid)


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

def stage_pending_review_material(
    enrollment_root: Path,
    *,
    project: str,
    scope: PublisherScope,
    pending: PendingReviewerRequest,
    database_version: int,
    reviewer_db: bytes,
    authentication_db: bytes | None = None,
    authentication_startup: Mapping[str, bytes] | None = None,
    receiver_db: bytes | None = None,
    signer_custody: Mapping[str, bytes] | None = None,
) -> None:
    """Stage an independently resolved pending request without starting services.

    Only the protected installer may supply the verified enrollment, original
    request, and previously provisioned reviewer database envelope. This
    function does not authenticate a checker or grant publication authority.
    """
    intent = pending.intent
    if (
        os.geteuid() != 0
        or not enrollment_root.is_absolute()
        or enrollment_root.resolve(strict=True) != enrollment_root
        or not re.fullmatch(r'[a-f0-9]{64}', enrollment_root.name)
        or enrollment_root.parent.name != 'inventory-publisher'
        or enrollment_root.parent.parent.name != project
        or not re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', project)
        or (intent.connection_id, intent.provider_id, intent.cluster_id) != (scope.connection, scope.provider_id, scope.cluster)
        or intent.mount != 'kaori-automation'
        or {REVIEWER_UID, AUTHENTICATION_UID}.intersection((scope.web_uid, scope.writer_uid))
        or type(database_version) is not int or not 0 < database_version <= 2_147_483_647
        or type(reviewer_db) is not bytes or not 0 < len(reviewer_db) <= 32768
    ):
        raise ValueError('Pending reviewer installation material is not qualified.')
    try:
        envelope = json.loads(reviewer_db, object_pairs_hook=_unique_object)
        if (
            type(envelope) is not dict or set(envelope) != {'version', 'material'}
            or type(envelope['version']) is not int or envelope['version'] != database_version
        ):
            raise ValueError()
        qualify_reviewer_database_material(envelope['material'])
    except (ValueError, UnicodeError):
        raise ValueError('Pending reviewer database material is not qualified.') from None
    if authentication_db is not None:
        try:
            if type(authentication_db) is not bytes or not 0 < len(authentication_db) <= 32768:
                raise ValueError()
            authentication_envelope = json.loads(authentication_db, object_pairs_hook=_unique_object)
            if (
                type(authentication_envelope) is not dict or set(authentication_envelope) != {'version', 'material'}
                or type(authentication_envelope['version']) is not int
                or authentication_envelope['version'] != database_version
            ):
                raise ValueError()
            qualify_pending_authentication_database_material(authentication_envelope['material'])
        except (ValueError, UnicodeError):
            raise ValueError('Pending Authentication database material is not qualified.') from None
    if authentication_startup is not None:
        try:
            limits = {'authentication.json': 4096, 'overlap-observation.json': 4096, 'tls.crt': 8192, 'tls.key': 8192}
            if authentication_db is None or set(authentication_startup) not in (set(limits), set(limits) - {'overlap-observation.json'}) or any(
                type(raw) is not bytes or not 0 < len(raw) <= limits[name]
                for name, raw in authentication_startup.items()
            ):
                raise ValueError()
            envelope = json.loads(authentication_startup['authentication.json'], object_pairs_hook=_unique_object)
            if (
                type(envelope) is not dict or set(envelope) != {'version', 'material'}
                or type(envelope['version']) is not int or envelope['version'] != database_version
            ):
                raise ValueError()
            if 'overlap-observation.json' in authentication_startup:
                _pending_authentication_startup(
                    material=envelope['material'],
                    observation=json.loads(
                        authentication_startup['overlap-observation.json'], object_pairs_hook=_unique_object,
                    ),
                    project=project, request_fingerprint=pending.request_fingerprint, now=int(time()),
                )
        except (TypeError, ValueError):
            raise ValueError('Pending Authentication startup custody is not qualified.') from None
    if (receiver_db is None) != (signer_custody is None):
        raise ValueError('Pending publication requires both receiver material and independent signer custody.')
    pin = None
    if receiver_db is not None and signer_custody is not None:
        try:
            if type(receiver_db) is not bytes or not 0 < len(receiver_db) <= 32768:
                raise ValueError()
            receiver_envelope = json.loads(receiver_db, object_pairs_hook=_unique_object)
            if (
                type(receiver_envelope) is not dict or set(receiver_envelope) != {'version', 'material'}
                or type(receiver_envelope['version']) is not int or receiver_envelope['version'] != database_version
            ):
                raise ValueError()
            qualify_receiver_database_material(receiver_envelope['material'])
            if set(signer_custody) != {'binding.json', 'root.key', 'root.pub'} or any(
                type(value) is not bytes or not 0 < len(value) <= 1024 for value in signer_custody.values()
            ):
                raise ValueError()
            expected_binding = {
                'schema': 'kaori.inventory.editor_reviewer_binding.v1', 'project': project,
                'cluster': scope.cluster, 'connection': scope.connection, 'reviewer_id': pending.checker_id,
            }
            binding = json.loads(signer_custody['binding.json'], object_pairs_hook=_unique_object)
            if type(binding) is not dict or binding.keys() != expected_binding.keys() or any(
                type(binding[k]) is not type(value) or binding[k] != value for k, value in expected_binding.items()
            ):
                raise ValueError()
            signer = load_pem_private_key(signer_custody['root.key'], password=None)
            pin = signer_custody['root.pub'].strip()
            if not isinstance(signer, Ed25519PrivateKey) or signer.public_key().public_bytes_raw().hex().encode() != pin:
                raise ValueError()
        except (TypeError, ValueError):
            raise ValueError('Pending publication receiver or signer custody is not qualified.') from None
    pod, service = pilot_networks(intent.pod_cidr, intent.service_cidr)
    config = json.dumps({
        'schema': 'kaori.inventory.pending_reviewer.v1', 'project': project, 'cluster': scope.cluster,
        'connection': scope.connection, 'provider_id': scope.provider_id, 'maker_id': pending.maker_id,
        'checker_id': pending.checker_id, 'request_event_id': pending.request_event_id,
        'request_fingerprint': pending.request_fingerprint, 'pod_cidr': str(pod), 'service_cidr': str(service),
    }, sort_keys=True).encode('ascii')
    fd = os.open(enrollment_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        meta = os.fstat(fd)
        if meta.st_uid != 0 or stat.S_IMODE(meta.st_mode) & 0o022:
            raise ValueError('Publisher enrollment is not protected.')
        fcntl.flock(fd, fcntl.LOCK_EX)
        destination = enrollment_root / 'editor-pending-review'
        if os.path.lexists(destination):
            raise ValueError('Preserve the existing pending reviewer installation.')
        with TemporaryDirectory(prefix='.editor-pending-stage-', dir=enrollment_root) as temp:
            stage = Path(temp) / 'editor-pending-review'
            _directory(stage, 0, 0, 0o711)
            _directory(stage / 'config', 0, 0, 0o755)
            _directory(stage / 'decision-channel', REVIEWER_UID, AUTHENTICATION_UID, 0o2710)
            _write(stage / 'config' / 'pending.json', config, 0, 0, 0o444)
            _write(stage / 'reviewer-postgresql-runtime.json', reviewer_db, REVIEWER_UID, REVIEWER_GID, 0o600)
            if authentication_db is not None:
                auth_file = stage / 'authentication-postgresql-runtime.json'
                _write(auth_file, authentication_db, AUTHENTICATION_UID, AUTHENTICATION_UID, 0o600)
                info = auth_file.lstat()
                if (
                    not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                    or (info.st_uid, info.st_gid) != (AUTHENTICATION_UID, AUTHENTICATION_UID)
                    or auth_file.read_bytes() != authentication_db
                ):
                    raise ValueError('Pending Authentication database staging did not qualify.')
            if authentication_startup is not None:
                startup = stage / 'authentication-startup'
                _directory(startup, 0, AUTHENTICATION_UID, 0o750)
                for name, raw in authentication_startup.items():
                    if name == 'overlap-observation.json':
                        _write(startup / name, raw, 0, AUTHENTICATION_UID, 0o440)
                    else:
                        _write(startup / name, raw, AUTHENTICATION_UID, AUTHENTICATION_UID, 0o600)
                _sync_directory(startup)
            if receiver_db is not None and signer_custody is not None and pin is not None:
                _directory(stage / 'grant-channel', 0, REVIEWER_GID, 0o710)
                _directory(stage / 'signer', REVIEWER_UID, REVIEWER_GID, 0o700)
                _directory(stage / 'publish-authority', 0, 0, 0o755)
                _write(stage / 'receiver-postgresql-runtime.json', receiver_db, 0, 0, 0o600)
                for name, raw in signer_custody.items():
                    _write(stage / 'signer' / name, raw, REVIEWER_UID, REVIEWER_GID, 0o600)
                _write(stage / 'publish-authority' / 'editor-publish-reviewer.pub', pin + b'\n', 0, 0, 0o444)
                for directory in ('grant-channel', 'signer', 'publish-authority'):
                    _sync_directory(stage / directory)
            for directory in ('config', 'decision-channel', '.'):
                _sync_directory(stage / directory)
            stage.rename(destination)
            os.fsync(fd)
    finally:
        os.close(fd)


def install_measured_pending_authentication_overlap(
    startup: Path, config: Path, *, project: str, cluster: str, version: int, observation: bytes,
    exclusive: bool = False, workspace_image: str | None = None,
) -> None:
    """Persist independently measured evidence; never overwrite or start Authentication."""
    from app.security.authority_files import read_authority_file

    if (
        os.geteuid() != 0 or startup != Path('/startup') or config != Path('/pending-config')
        or startup.resolve(strict=True) != startup or config.resolve(strict=True) != config
        or type(observation) is not bytes or not 0 < len(observation) <= 4096
    ):
        raise ValueError('Pending Authentication observation staging is not qualified.')
    fd = os.open(startup, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (0, AUTHENTICATION_UID, 0o750):
            raise ValueError('Pending Authentication startup directory is not protected.')
        fcntl.flock(fd, fcntl.LOCK_EX)
        raw = read_authority_file(config, 'pending.json', max_bytes=1024)
        pending = json.loads(raw, object_pairs_hook=_unique_object) if raw else {}
        if (
            pending.get('schema') != 'kaori.inventory.pending_reviewer.v1'
            or pending.get('project') != project or pending.get('cluster') != cluster
        ):
            raise ValueError('Pending Authentication request binding is not qualified.')
        material_fd = os.open(
            'authentication.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd,
        )
        with os.fdopen(material_fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= 4096
                or (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode))
                != (AUTHENTICATION_UID, AUTHENTICATION_UID, 0o600)
            ):
                raise ValueError('Pending Authentication startup material is not protected.')
            data = stream.read(4097)
        envelope = json.loads(data, object_pairs_hook=_unique_object)
        if (
            type(envelope) is not dict or set(envelope) != {'version', 'material'}
            or type(envelope['version']) is not int or envelope['version'] != version
        ):
            raise ValueError('Pending Authentication startup material version changed.')
        _pending_authentication_startup(
            material=envelope['material'], observation=json.loads(observation, object_pairs_hook=_unique_object),
            project=project, request_fingerprint=pending['request_fingerprint'], now=int(time()),
            exclusive=exclusive, workspace_image=workspace_image,
        )
        destination = startup / ('exclusive-observation.json' if exclusive else 'overlap-observation.json')
        if any(os.path.lexists(startup / name) for name in ('overlap-observation.json', 'exclusive-observation.json')):
            raise ValueError('Preserve the existing pending Authentication observation.')
        with TemporaryDirectory(prefix='.observation-', dir=startup) as temp:
            payload = Path(temp) / destination.name
            _write(payload, observation, 0, AUTHENTICATION_UID, 0o440)
            os.link(payload, destination, follow_symlinks=False)
            os.fsync(fd)
    finally:
        os.close(fd)


def _read_prepared_receiver(path: Path) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600 or not 0 < info.st_size <= 32768
        ):
            raise ValueError('Receiver credential custody is not qualified.')
        raw = stream.read(32769)
    if len(raw) != info.st_size:
        raise ValueError('Receiver credential custody changed during read.')
    return raw


def _verify_prepared_receiver(raw: bytes, *, version: int) -> None:
    envelope = json.loads(raw, object_pairs_hook=_unique_object)
    if (
        type(envelope) is not dict or set(envelope) != {'version', 'material'}
        or type(envelope['version']) is not int or envelope['version'] != version
    ):
        raise ValueError('Receiver credential custody does not match the database version.')
    url = qualify_receiver_database_material(envelope['material'])
    engine = create_engine(url, connect_args={'connect_timeout': 5, 'options': '-c default_transaction_read_only=on'})
    try:
        with engine.connect() as connection:
            verify_receiver_privileges(connection)
    except SQLAlchemyError:
        raise ValueError('Prepared receiver role is unavailable; preserve the installer credential.') from None
    finally:
        engine.dispose()


def prepare_editor_review_installation(
    enrollment_root: Path,
    *,
    owner,
    binding: ReviewerBinding,
    dispatch: PublicationDispatch,
    expected_request_event_id: int,
    database_version: int,
    reviewer_db: bytes,
    custody: Mapping[str, bytes],
) -> None:
    """Installer-only role-to-material handoff; never start or admit a service.

    The trusted caller owns the database connection, enrolled decision and reviewer
    custody. Persist the private envelope before the database commit. If that
    result is lost, reconcile using the same role and envelope; never rotate
    or regenerate credentials in an ambiguous attempt.
    """
    parent = enrollment_root.parent
    if (
        os.geteuid() != 0 or not enrollment_root.is_absolute()
        or enrollment_root.resolve(strict=True) != enrollment_root
        or not re.fullmatch(r'[a-f0-9]{64}', enrollment_root.name)
        or parent.name != 'inventory-publisher' or parent.parent.name != binding.project
        or not re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', binding.project)
        or (binding.cluster, binding.connection) != (dispatch.scope.cluster, dispatch.scope.connection)
        or binding.reviewer_id == dispatch.actor
        or type(expected_request_event_id) is not int or not 0 < expected_request_event_id < dispatch.review_event
        or type(database_version) is not int or not 0 < database_version < 2**31
    ):
        raise ValueError('Protected receiver enrollment is not qualified.')

    marker = parent / 'receiver-postgresql.pending.json'
    fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        for info in (os.fstat(fd), enrollment_root.stat()):
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                raise ValueError('Protected receiver enrollment is not qualified.')
        if os.path.lexists(enrollment_root / 'editor-review'):
            raise ValueError('Preserve the existing editor review installation.')
        try:
            raw = _read_prepared_receiver(marker)
        except FileNotFoundError:
            with owner, owner.cursor() as cursor:
                raw = provision_editor_inventory_receiver(cursor, database_version=database_version)
                with TemporaryDirectory(prefix='.receiver-db-', dir=parent) as temporary:
                    staged = Path(temporary) / marker.name
                    _write(staged, raw, 0, 0, 0o600)
                    os.link(staged, marker, follow_symlinks=False)
                os.fsync(fd)
        _verify_prepared_receiver(raw, version=database_version)
        stage_editor_review_material(
            enrollment_root, binding=binding, dispatch=dispatch, expected_request_event_id=expected_request_event_id,
            database_version=database_version, receiver_db=raw, reviewer_db=reviewer_db, custody=custody,
        )
    finally:
        os.close(fd)

def observe_native_pending_review(cursor, *, scope: PublisherScope) -> PendingReviewerRequest:
    """Load the exact pending intent from the bundled DB; never accept a browser actor.

    This observation is only a preparation gate. The independent reviewer still
    re-resolves the inventory fingerprint and authorization when it decides.
    """
    cursor.execute("""
        SELECT id, actor_user_id, action, metadata_json
          FROM public.audit_events
         WHERE target_type = 'automation_inventory_publication_review'
           AND target_id = %s
         ORDER BY id DESC LIMIT 1
    """, (str(scope.connection),))
    row = cursor.fetchone()
    if not row:
        raise ValueError('No current pending installer review.')
    event, maker, action, record = row
    if (
        type(record) is not dict or action != 'automation.inventory.publication_requested'
        or record.get('state') != 'pending' or record.get('requester_id') != maker
        or record.get('publication_authorized') is not False
        or record.get('execution_authorized') is not False
        or type(maker) is not int or type(record.get('assigned_reviewer_id')) is not int
        or maker == record['assigned_reviewer_id']
    ):
        raise ValueError('No current pending installer review.')
    checker = record['assigned_reviewer_id']
    try:
        requested = datetime.fromisoformat(record['requested_at'])
        expires = datetime.fromisoformat(record['expires_at'])
        if requested.utcoffset() != UTC.utcoffset(None) or expires.utcoffset() != UTC.utcoffset(None):
            raise ValueError()
        now = datetime.now(UTC)
        if expires <= now:
            raise ValueError('Pending installer review expired.')
        if not requested <= now < expires:
            raise ValueError()
        pod, service = pilot_networks(record['pod_cidr'], record['service_cidr'])
        pending = PendingReviewerRequest(
            LocalInventoryStoreIntent(scope.connection, scope.provider_id, scope.cluster,
                                      'kaori-automation', str(pod), str(service)),
            maker, checker, event, record['request_fingerprint'],
        )
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, ValueError) and str(exc) == 'Pending installer review expired.':
            raise ValueError('Pending installer review expired.') from None
        raise ValueError('No current pending installer review.') from exc
    cursor.execute("""
        SELECT id, role_id, auth_source, is_super_admin, is_active, deleted_at
          FROM public.users WHERE id = ANY(%s) ORDER BY id
    """, ([maker, checker],))
    actors = {item[0]: item[1:] for item in cursor.fetchall()}
    if set(actors) != {maker, checker} or any(not item[3] or item[4] is not None for item in actors.values()):
        raise ValueError('Pending installer actors are not current.')
    if (actors[checker][1:3] != ('database', True)
            or list(actors[maker][:3]) != record.get('requester_access')
            or list(actors[checker][:3]) != record.get('reviewer_access')):
        raise ValueError('Pending installer actors are not current.')
    return pending


def _require_no_usable_or_consumed_review_proof(cursor, *, checker_id: int, requested: datetime,
                                                now: datetime, denied: str) -> None:
    """Preserve expired, unused proof rows; any usable or consumed proof denies recovery."""
    cursor.execute("""
        SELECT issued_at, expires_at, consumed_at FROM public.authentication_action_proofs
         WHERE user_id = %s AND purpose = 'inventory_review_decision' AND issued_at >= %s
         ORDER BY issued_at LIMIT 17
    """, (checker_id, requested))
    rows = cursor.fetchall()
    if len(rows) > 16:
        raise ValueError(denied)
    for row in rows:
        if not isinstance(row, (tuple, list)) or len(row) != 3:
            raise ValueError(denied)
        issued, expires, consumed = row
        if (not isinstance(issued, datetime) or not isinstance(expires, datetime)
                or issued.utcoffset() != UTC.utcoffset(None) or expires.utcoffset() != UTC.utcoffset(None)
                or not requested <= issued < expires <= now or consumed is not None):
            raise ValueError(denied)


def verify_expired_pending_generation(
    cursor, *, scope: PublisherScope, previous: PendingReviewerRequest,
    pending: PendingReviewerRequest, now: datetime,
) -> None:
    """Require an expired undecided request and an independent, new pending request.

    This read-only gate never issues an approval or decides that material may
    be reused. The lifecycle caller must separately qualify custody, roles,
    channels and provider state before any generation is archived.
    """
    denied = 'Expired pending generation cannot be reconciled.'
    if (
        now.utcoffset() != UTC.utcoffset(None)
        or previous.intent != pending.intent
        or (pending.intent.connection_id, pending.intent.provider_id, pending.intent.cluster_id)
        != (scope.connection, scope.provider_id, scope.cluster)
        or (previous.maker_id, previous.checker_id) != (pending.maker_id, pending.checker_id)
        or pending.maker_id == pending.checker_id
        or not 0 < previous.request_event_id < pending.request_event_id
        or previous.request_fingerprint == pending.request_fingerprint
    ):
        raise ValueError(denied)
    cursor.execute("""
        SELECT id, actor_user_id, action, metadata_json
          FROM public.audit_events
         WHERE target_type = 'automation_inventory_publication_review'
           AND target_id = %s AND id >= %s
         ORDER BY id LIMIT 17
    """, (str(scope.connection), previous.request_event_id))
    rows = cursor.fetchall()
    if not 2 <= len(rows) <= 16:
        raise ValueError(denied)
    moments = []
    records = []
    seen = set()
    last_id = 0
    for index, (event, actor, action, record) in enumerate(rows):
        expected = previous if index == 0 else pending
        if (
            event <= last_id or actor != expected.maker_id
            or (index == 0 and event != previous.request_event_id)
            or (index == len(rows) - 1 and event != pending.request_event_id)
            or action != 'automation.inventory.publication_requested'
            or type(record) is not dict or record.get('state') != 'pending'
            or record.get('requester_id') != expected.maker_id
            or record.get('assigned_reviewer_id') != expected.checker_id
            or re.fullmatch(r'[a-f0-9]{64}', str(record.get('request_fingerprint'))) is None
            or record['request_fingerprint'] in seen
            or (index == 0 and record['request_fingerprint'] != previous.request_fingerprint)
            or (index == len(rows) - 1 and record['request_fingerprint'] != pending.request_fingerprint)
            or record.get('publication_authorized') is not False
            or record.get('execution_authorized') is not False
            or record.get('pod_cidr') != expected.intent.pod_cidr
            or record.get('service_cidr') != expected.intent.service_cidr
            or re.fullmatch(r'[a-f0-9]{64}', str(record.get('inventory_fingerprint'))) is None
        ):
            raise ValueError(denied)
        try:
            began = datetime.fromisoformat(record['requested_at'])
            ended = datetime.fromisoformat(record['expires_at'])
            if began.utcoffset() != UTC.utcoffset(None) or ended.utcoffset() != UTC.utcoffset(None):
                raise ValueError()
            if ended <= began:
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            raise ValueError(denied) from None
        moments.append((began, ended))
        records.append(record)
        seen.add(record['request_fingerprint'])
        last_id = event
    if (
        not moments[-1][0] <= now < moments[-1][1]
        or any(left[1] > right[0] for left, right in zip(moments, moments[1:], strict=False))
        or any(records[0].get(key) != record.get(key) for record in records[1:] for key in
               ('inventory_fingerprint', 'requester_access', 'reviewer_access'))
        or any(type(records[0].get(key)) is not list or len(records[0][key]) != 3
               for key in ('requester_access', 'reviewer_access'))
    ):
        raise ValueError(denied)
    _require_no_usable_or_consumed_review_proof(cursor, checker_id=pending.checker_id,
                                                requested=moments[0][0], now=now, denied=denied)
    cursor.execute("""
        SELECT NOT (COALESCE(metadata_json::jsonb, '{}'::jsonb) ? 'local_inventory_store_receipt')
          FROM public.integration_instances WHERE id = %s
    """, (scope.connection,))
    if cursor.fetchall() != [(True,)]:
        raise ValueError(denied)


def verify_failed_request_history(cursor, *, scope: PublisherScope, pending: PendingReviewerRequest, now: datetime) -> None:
    """Require expired, undecided original request; permit only qualified request-only successors."""
    denied = 'Failed launch request history is not qualified.'
    if (pending.intent.connection_id, pending.intent.provider_id, pending.intent.cluster_id) != (
        scope.connection, scope.provider_id, scope.cluster,
    ):
        raise ValueError(denied)
    cursor.execute("""
        SELECT id, actor_user_id, action, metadata_json
          FROM public.audit_events
         WHERE target_type = 'automation_inventory_publication_review' AND target_id = %s AND id >= %s
         ORDER BY id LIMIT 17
    """, (str(scope.connection), pending.request_event_id))
    rows = cursor.fetchall()
    if not 1 <= len(rows) <= 16:
        raise ValueError(denied)
    event, maker, action, record = rows[0]
    if (
        event != pending.request_event_id or maker != pending.maker_id
        or action != 'automation.inventory.publication_requested' or type(record) is not dict
        or record.get('state') != 'pending' or record.get('requester_id') != pending.maker_id
        or record.get('assigned_reviewer_id') != pending.checker_id
        or record.get('request_fingerprint') != pending.request_fingerprint
        or record.get('pod_cidr') != pending.intent.pod_cidr or record.get('service_cidr') != pending.intent.service_cidr
        or record.get('publication_authorized') is not False or record.get('execution_authorized') is not False
        or re.fullmatch(r'[a-f0-9]{64}', str(record.get('inventory_fingerprint'))) is None
    ):
        raise ValueError(denied)
    try:
        requested = datetime.fromisoformat(record['requested_at'])
        expires = datetime.fromisoformat(record['expires_at'])
        if not (requested.utcoffset() == expires.utcoffset() == now.utcoffset() == UTC.utcoffset(None)
                and requested < expires <= now):
            raise ValueError()
    except (KeyError, TypeError, ValueError):
        raise ValueError(denied) from None
    # A maker may request again after expiration while the old isolated
    # services remain stopped. Do not consume or alter that newer request.
    # Accept only a bounded, ordered request-only sequence with identical
    # actors/access and network scope; any decision or overlap still denies.
    previous_id, previous_expiry = event, expires
    fingerprints = {pending.request_fingerprint}
    for later_id, later_maker, later_action, later in rows[1:]:
        if (
            later_id <= previous_id or later_maker != pending.maker_id
            or later_action != 'automation.inventory.publication_requested' or type(later) is not dict
            or later.get('state') != 'pending' or later.get('requester_id') != pending.maker_id
            or later.get('assigned_reviewer_id') != pending.checker_id
            or later.get('requester_access') != record.get('requester_access')
            or later.get('reviewer_access') != record.get('reviewer_access')
            or later.get('pod_cidr') != pending.intent.pod_cidr
            or later.get('service_cidr') != pending.intent.service_cidr
            or later.get('publication_authorized') is not False or later.get('execution_authorized') is not False
            or re.fullmatch(r'[a-f0-9]{64}', str(later.get('inventory_fingerprint'))) is None
            or re.fullmatch(r'[a-f0-9]{64}', str(later.get('request_fingerprint'))) is None
            or later['request_fingerprint'] in fingerprints
        ):
            raise ValueError(denied)
        try:
            later_requested = datetime.fromisoformat(later['requested_at'])
            later_expires = datetime.fromisoformat(later['expires_at'])
            if not (later_requested.utcoffset() == later_expires.utcoffset() == UTC.utcoffset(None)
                    and previous_expiry <= later_requested <= now and later_requested < later_expires):
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            raise ValueError(denied) from None
        fingerprints.add(later['request_fingerprint'])
        previous_id, previous_expiry = later_id, later_expires
    cursor.execute("""
        SELECT id, role_id, auth_source, is_super_admin, is_active, deleted_at
          FROM public.users WHERE id = ANY(%s) ORDER BY id
    """, ([pending.maker_id, pending.checker_id],))
    actors = {row[0]: row[1:] for row in cursor.fetchall()}
    if (
        set(actors) != {pending.maker_id, pending.checker_id}
        or any(not row[3] or row[4] is not None for row in actors.values())
        or actors[pending.checker_id][1:3] != ('database', True)
        or list(actors[pending.maker_id][:3]) != record.get('requester_access')
        or list(actors[pending.checker_id][:3]) != record.get('reviewer_access')
    ):
        raise ValueError(denied)
    _require_no_usable_or_consumed_review_proof(cursor, checker_id=pending.checker_id,
                                                requested=requested, now=now, denied=denied)
    cursor.execute("""
        SELECT NOT (COALESCE(metadata_json::jsonb, '{}'::jsonb) ? 'local_inventory_store_receipt')
          FROM public.integration_instances WHERE id = %s
    """, (scope.connection,))
    if cursor.fetchall() != [(True,)]:
        raise ValueError(denied)


def observe_expired_publisher_socket(directory: Path, *, uid: int) -> tuple[int, int] | None:
    """Allow only the empty channel or its exact stale listener, never an attempt marker.

    Caller must independently prove the publisher and checker are stopped before
    inspecting this protected directory. This function never removes material.
    """
    denied = 'Expired publisher socket custody is not qualified.'
    if directory.resolve(strict=True) != directory:
        raise ValueError(denied)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (uid, uid, 0o750):
            raise ValueError(denied)
        names = os.listdir(fd)
        if not names:
            return None
        if names != ['publisher.sock']:
            raise ValueError(denied)
        info = os.stat('publisher.sock', dir_fd=fd, follow_symlinks=False)
        if (not stat.S_ISSOCK(info.st_mode) or
                (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (uid, uid, 0o660)):
            raise ValueError(denied)
        return info.st_dev, info.st_ino
    finally:
        os.close(fd)


def observe_completed_publisher_socket(directory: Path, *, uid: int, operation: str) -> tuple[int, int] | None:
    """Verify the exact one-shot attempt, retaining it and any qualified listener."""
    from uuid import UUID

    denied = 'Completed publisher socket custody is not qualified.'
    try:
        if str(UUID(operation)) != operation or directory.resolve(strict=True) != directory:
            raise ValueError(denied)
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (uid, uid, 0o750):
                raise ValueError(denied)
            marker = operation + '.attempted'
            names = set(os.listdir(fd))
            if names not in ({marker}, {marker, 'publisher.sock'}):
                raise ValueError(denied)
            claim = os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            with os.fdopen(claim, 'rb') as stream:
                info = os.fstat(stream.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_gid != uid
                        or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600
                        or info.st_size != 10 or stream.read(11) != b'attempted\n'):
                    raise ValueError(denied)
            if 'publisher.sock' not in names:
                return None
            info = os.stat('publisher.sock', dir_fd=fd, follow_symlinks=False)
            if (not stat.S_ISSOCK(info.st_mode) or
                    (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (uid, uid, 0o660)):
                raise ValueError(denied)
            return info.st_dev, info.st_ino
        finally:
            os.close(fd)
    except (OSError, TypeError, ValueError) as exc:
        raise ValueError(denied) from exc


def classify_terminal_publisher_socket(
    directory: Path, *, uid: int, operation: str,
) -> tuple[bool, tuple[int, int] | None]:
    """Select one terminal proof from exact custody, never by a failed probe."""
    from uuid import UUID

    if str(UUID(operation)) != operation or directory.resolve(strict=True) != directory:
        raise ValueError('Terminal publisher socket custody is not qualified.')
    marker = operation + '.attempted'
    if marker in set(os.listdir(directory)):
        return True, observe_completed_publisher_socket(directory, uid=uid, operation=operation)
    return False, observe_expired_publisher_socket(directory, uid=uid)


def verify_expired_committed_review(
    cursor, *, scope: PublisherScope, previous: PendingReviewerRequest, grant: bytes, pin: bytes,
    now: datetime, successor: PendingReviewerRequest | None = None,
) -> int:
    return _verify_committed_review_history(cursor, scope=scope, previous=previous, grant=grant, pin=pin,
                                            now=now, successor=successor, completed=False)


def verify_expired_no_grant_history(
    cursor, *, scope: PublisherScope, previous: PendingReviewerRequest, now: datetime,
    successor: PendingReviewerRequest | None = None,
) -> None:
    """Classify expired history when protected custody has no grant or attempt.

    A deferred signer can legitimately end after a committed review without
    signing. Never misclassify that committed decision as undecided. The
    caller must separately prove empty grant/attempt custody and stopped
    services; no publication or renewed authority is returned.
    """
    cursor.execute("""
        SELECT action FROM public.audit_events
         WHERE target_type = 'automation_inventory_publication_review'
           AND target_id = %s AND id >= %s ORDER BY id LIMIT 2
    """, (str(scope.connection), previous.request_event_id))
    actions = cursor.fetchall()
    if actions == [('automation.inventory.publication_requested',), ('automation.inventory.publication_reviewed',)]:
        _verify_committed_review_history(
            cursor, scope=scope, previous=previous, grant=None, pin=b'',
            now=now, successor=successor, completed=False, without_grant=True,
        )
    elif successor is None:
        verify_failed_request_history(cursor, scope=scope, pending=previous, now=now)
    else:
        verify_expired_pending_generation(
            cursor, scope=scope, previous=previous, pending=successor, now=now,
        )


def verify_completed_committed_publication(
    cursor, *, scope: PublisherScope, previous: PendingReviewerRequest, grant: bytes, pin: bytes,
    now: datetime,
) -> int:
    """Recognize the exact committed readback and independent parser, never live authority."""
    return _verify_committed_review_history(cursor, scope=scope, previous=previous, grant=grant, pin=pin,
                                            now=now, successor=None, completed=True)


def _verify_committed_review_history(
    cursor, *, scope: PublisherScope, previous: PendingReviewerRequest, grant: bytes | None, pin: bytes,
    now: datetime, successor: PendingReviewerRequest | None, completed: bool, without_grant: bool = False,
) -> int:
    """Recognize historical committed evidence, never return usable publication authority.

    The independent lifecycle caller must also prove exact custody, absence of
    attempted-marker files, and safe isolation before archiving any objects.
    """
    from datetime import timedelta
    from uuid import NAMESPACE_OID, uuid5

    from app.common.credential_version_proof import canonical_statement
    from app.infrastructure_automation.kubernetes.editor_inventory_publish_authority import (
        verify_editor_publication_grant,
    )
    from app.infrastructure_automation.kubernetes.inventory_kv import InventoryStoreReference
    from app.infrastructure_automation.kubernetes.inventory_publication_handoff import PublicationIntent
    from app.infrastructure_automation.kubernetes.inventory_publication_review import make_inventory_publication_request

    denied = ('Completed inventory publication is not qualified for retirement.' if completed else
              'Expired committed inventory review is not qualified for recovery.')
    intent = previous.intent
    issued = expired = None
    if (
        now.tzinfo != UTC or previous.maker_id == previous.checker_id
        or (without_grant and (completed or grant is not None))
        or (not without_grant and grant is None)
        or (intent.connection_id, intent.provider_id, intent.cluster_id, intent.mount)
        != (scope.connection, scope.provider_id, scope.cluster, 'kaori-automation')
        or (successor is not None and (
            successor.intent != intent or successor.maker_id != previous.maker_id
            or successor.checker_id != previous.checker_id
            or successor.request_event_id <= previous.request_event_id
            or successor.request_fingerprint == previous.request_fingerprint
        ))
    ):
        raise ValueError(denied)
    cursor.execute("""
        SELECT id, actor_user_id, action, metadata_json FROM public.audit_events
         WHERE target_type = 'automation_inventory_publication_review'
           AND target_id = %s AND id >= %s ORDER BY id LIMIT 4
    """, (str(scope.connection), previous.request_event_id))
    rows = cursor.fetchall()
    if len(rows) != (3 if successor is not None else 2):
        raise ValueError(denied)
    event, maker, action, record = rows[0]
    review_event, checker, decision, reviewed = rows[1]
    if (
        type(record) is not dict or type(reviewed) is not dict
        or event != previous.request_event_id or maker != previous.maker_id
        or checker != previous.checker_id or type(review_event) is not int or review_event <= event
        or action != 'automation.inventory.publication_requested'
        or decision != 'automation.inventory.publication_reviewed'
        or record.get('state') != 'pending' or record.get('requester_id') != maker
        or record.get('assigned_reviewer_id') != checker
        or record.get('request_fingerprint') != previous.request_fingerprint
        or record.get('pod_cidr') != intent.pod_cidr or record.get('service_cidr') != intent.service_cidr
        or record.get('publication_authorized') is not False or record.get('execution_authorized') is not False
        or re.fullmatch(r'[a-f0-9]{64}', str(record.get('inventory_fingerprint'))) is None
        or reviewed != {**record, 'state': 'reviewed', 'reviewer_id': checker, 'request_event_id': event,
                        'reviewed_at': reviewed.get('reviewed_at')}
    ):
        raise ValueError(denied)
    try:
        requested = datetime.fromisoformat(record['requested_at'])
        expires = datetime.fromisoformat(record['expires_at'])
        approved = datetime.fromisoformat(reviewed['reviewed_at'])
        if not (requested.tzinfo == expires.tzinfo == approved.tzinfo == UTC
                and requested < approved < expires and approved <= now and (completed or expires <= now)):
            raise ValueError()
        reference = InventoryStoreReference(scope.provider_id, 'openbao', scope.cluster, intent.mount,
                                            scope.connection, record['inventory_fingerprint'])
        request = make_inventory_publication_request(reference, requester_id=maker, now=requested)
        if request.fingerprint != previous.request_fingerprint or request.expires_at != expires:
            raise ValueError()
        if successor is not None:
            next_event, next_actor, next_action, next_record = rows[2]
            if (next_event != successor.request_event_id or next_event <= review_event or next_actor != maker
                    or next_action != action or type(next_record) is not dict):
                raise ValueError()
            next_requested = datetime.fromisoformat(next_record['requested_at'])
            next_expiry = datetime.fromisoformat(next_record['expires_at'])
            next_request = make_inventory_publication_request(reference, requester_id=maker, now=next_requested)
            if (not expires <= next_requested <= now < next_expiry
                    or next_request.fingerprint != successor.request_fingerprint
                    or next_request.expires_at != next_expiry
                    or next_record != {**record, 'request_fingerprint': successor.request_fingerprint,
                                       'requested_at': next_requested.isoformat(), 'expires_at': next_expiry.isoformat()}):
                raise ValueError()
        if not without_grant:
            if not isinstance(grant, bytes) or not grant or len(grant) > 4096:
                raise ValueError()
            payload = json.loads(grant)['payload']
            issued = datetime.fromisoformat(payload['issued_at'])
            expired = datetime.fromisoformat(payload['expires_at'])
            if not (issued.tzinfo == expired.tzinfo == UTC and approved <= issued < expired <= expires
                    and issued <= now and (completed or expired <= now) and expired - issued <= timedelta(minutes=2)):
                raise ValueError()
            operation = str(uuid5(NAMESPACE_OID, f'kaori:inventory:{scope.cluster}:{scope.connection}:{review_event}'))
            historical = PublicationIntent(operation, PublicationDispatch(scope, maker, review_event),
                                           reference.fingerprint, expires)
            # The original issue time verifies the signature as historical evidence.
            # It must never be used for live authority or returned as an intent.
            if verify_editor_publication_grant(historical, raw=grant, pin=pin, now=issued) != expired:
                raise ValueError()
    except (TypeError, ValueError, KeyError, AttributeError) as exc:
        raise ValueError(denied) from exc
    cursor.execute("""
        SELECT id, role_id, auth_source, is_super_admin, is_active, deleted_at
          FROM public.users WHERE id = ANY(%s) ORDER BY id
    """, ([maker, checker],))
    actors = {row[0]: row[1:] for row in cursor.fetchall()}
    if (set(actors) != {maker, checker}
            or any(not row[3] or row[4] is not None for row in actors.values())
            or actors[checker][1:3] != ('database', True)
            or list(actors[maker][:3]) != record.get('requester_access')
            or list(actors[checker][:3]) != record.get('reviewer_access')):
        raise ValueError(denied)
    proof_digest = sha256(canonical_statement({
        'purpose': 'kaori.inventory_review_decision.v1', 'action': 'approve',
        'connection': scope.connection, 'provider': scope.provider_id, 'provider_key': 'openbao',
        'cluster': scope.cluster, 'mount': intent.mount, 'request_event': event,
        'request_fingerprint': previous.request_fingerprint, 'snapshot_fingerprint': reference.fingerprint,
    })).hexdigest()
    cursor.execute("""
        SELECT intent_digest, issued_at, expires_at, consumed_at, cancelled_at
          FROM public.authentication_action_proofs
         WHERE user_id = %s AND purpose = 'inventory_review_decision' AND issued_at >= %s
         ORDER BY issued_at LIMIT 17
    """, (checker, requested))
    proofs = cursor.fetchall()
    if not 1 <= len(proofs) <= 16:
        raise ValueError(denied)
    matched = 0
    for proof in proofs:
        if not isinstance(proof, (tuple, list)) or len(proof) != 5:
            raise ValueError(denied)
        digest, began, ended, consumed, cancelled = proof
        if (not isinstance(began, datetime) or not isinstance(ended, datetime)
                or began.tzinfo != UTC or ended.tzinfo != UTC or not requested <= began < ended
                or began > now or (not completed and ended > now)):
            raise ValueError(denied)
        if consumed is None:
            continue
        if (digest != proof_digest or cancelled is not None or not isinstance(consumed, datetime)
                or consumed.tzinfo != UTC or not began <= consumed <= approved or consumed >= ended):
            raise ValueError(denied)
        matched += 1
    if matched != 1:
        raise ValueError(denied)
    if not completed:
        cursor.execute("""
            SELECT NOT (COALESCE(metadata_json::jsonb, '{}'::jsonb) ? 'local_inventory_store_receipt')
              FROM public.integration_instances WHERE id = %s
        """, (scope.connection,))
        if cursor.fetchall() != [(True,)]:
            raise ValueError(denied)
        return review_event

    assert issued is not None and expired is not None
    from app.infrastructure_automation.kubernetes.inventory_receipt import _qualified_receipt_shape
    from app.integrations.secrets_management.secrets_pki.providers.openbao.bootstrap import ENDPOINT

    cursor.execute("""
        SELECT metadata_json::jsonb -> 'local_inventory_store_receipt'
          FROM public.integration_instances WHERE id = %s
    """, (scope.connection,))
    saved = cursor.fetchall()
    if len(saved) != 1 or type(saved[0][0]) is not dict:
        raise ValueError(denied)
    publication = saved[0][0]
    if (
        not _qualified_receipt_shape(publication, scope.connection)
        or publication.get('ansible_inventory_parser') != 'verified'
        or publication.get('provider_id') != scope.provider_id or publication.get('provider_key') != 'openbao'
        or publication.get('cluster_id') != scope.cluster or publication.get('mount') != intent.mount
        or publication.get('fingerprint') != reference.fingerprint
        or publication.get('pod_cidr') != intent.pod_cidr or publication.get('service_cidr') != intent.service_cidr
        or publication.get('provider_origin_sha256') != sha256(ENDPOINT.encode('ascii')).hexdigest()
        or not publication.get('source_repository')
        or re.fullmatch(r'[a-f0-9]{40}', str(publication.get('source_sha'))) is None
        or re.fullmatch(r'[a-f0-9]{64}', str(publication.get('host_registry_fingerprint'))) is None
    ):
        raise ValueError(denied)
    try:
        observed = datetime.fromisoformat(publication['observed_at'])
        if not (observed.tzinfo == UTC and issued <= observed < expired and observed <= now):
            raise ValueError(denied)
    except (TypeError, KeyError, ValueError) as exc:
        raise ValueError(denied) from exc
    # Both writes are committed by the canonical publisher/parser transactions.
    # An unmatched receipt or duplicate evidence remains ambiguous and no
    # provider operation is attempted by this protected read-only verifier.
    cursor.execute("""
        SELECT count(*) FILTER (WHERE event_type = 'automation_local_inventory_store_observed'
                   AND created_at < %s AND metadata_json::jsonb @> %s::jsonb),
               count(*) FILTER (WHERE event_type = 'automation_local_inventory_parser_verified'
                   AND created_at >= %s AND metadata_json::jsonb @> %s::jsonb)
          FROM public.notifications
         WHERE status = 'success' AND created_at >= %s AND created_at <= %s
           AND metadata_json::jsonb @> %s::jsonb
    """, (expired, json.dumps({'provider_id': scope.provider_id, 'version': 1, 'publish_requested': True}),
            observed, json.dumps({'execution_authorized': False}), issued, now,
            json.dumps({'integration_instance_id': scope.connection, 'fingerprint': reference.fingerprint})))
    if cursor.fetchall() != [(1, 1)]:
        raise ValueError(denied)
    return review_event


def archive_expired_generation(enrollment_root: Path, *, event_id: int, reservation: bytes) -> Path:
    """Preserve all original objects behind a durable fail-closed reservation.

    The protected lifecycle caller must hold the parent installer lock and
    already have qualified the request history, custody and absence of grants.
    An interruption leaves the reservation in place; never remove it on error
    or proceed through partially archived state.
    """
    denied = 'Preserve existing pending generation for independent reconciliation.'
    if (
        os.geteuid() != 0 or enrollment_root.resolve(strict=True) != enrollment_root
        or type(event_id) is not int or not 0 < event_id < 2**63
        or type(reservation) is not bytes or not 0 < len(reservation) <= 4096
    ):
        raise ValueError(denied)
    root_info = enrollment_root.lstat()
    if not stat.S_ISDIR(root_info.st_mode) or root_info.st_uid != 0 or root_info.st_mode & 0o022:
        raise ValueError(denied)
    archive = enrollment_root / f'expired-generation-{event_id}'
    journal = enrollment_root / 'editor-pending-install.pending'
    if os.path.lexists(archive) or os.path.lexists(journal):
        raise ValueError(denied)
    names = ('installer-review-custody', 'editor-pending-review', 'editor-pending-install.verified')
    for name in names[:2]:
        path = enrollment_root / name
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError(denied)
    _private_installer_payload(enrollment_root, names[2], limit=4096)
    # Persist the fail-closed marker before moving any active object.
    _write(journal, reservation, 0, 0, 0o600)
    _sync_directory(enrollment_root)
    _directory(archive, 0, 0, 0o700)
    _sync_directory(enrollment_root)
    for name in names:
        os.rename(enrollment_root / name, archive / name)
        _sync_directory(archive)
        _sync_directory(enrollment_root)
    return archive


def prepare_native_pending_review_installation(
    enrollment_root: Path, *, owner, project: str, scope: PublisherScope,
    pending: PendingReviewerRequest, database_version: int,
    authentication_startup: Mapping[str, bytes], signer_custody: Mapping[str, bytes],
    observe_pending: Callable | None = None,
) -> None:
    """Bind one protected role/material installation to one current review request.

    Persist a private reservation before creating roles, prepare all restricted
    envelopes inside the same transaction, and expose a committed marker only
    after its commit succeeds. An ambiguous result must never rotate/reissue.
    """
    if (
        os.geteuid() != 0 or not enrollment_root.is_absolute()
        or enrollment_root.resolve(strict=True) != enrollment_root
        or not re.fullmatch(r'[a-f0-9]{64}', enrollment_root.name)
        or enrollment_root.parent.name != 'inventory-publisher'
        or enrollment_root.parent.parent.name != project
        or not re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', project)
        or (pending.intent.connection_id, pending.intent.provider_id, pending.intent.cluster_id)
        != (scope.connection, scope.provider_id, scope.cluster)
        or type(database_version) is not int or not 0 < database_version < 2**31
    ):
        raise ValueError('Native pending review installation is not qualified.')
    resolve = observe_pending or (lambda cursor: observe_native_pending_review(cursor, scope=scope))
    reservation = enrollment_root / 'editor-pending-install.pending'
    committed = enrollment_root / 'editor-pending-install.verified'
    payload = json.dumps({
        'schema': 'kaori.inventory.editor_pending_install.v1', 'project': project,
        'enrollment_sha256': enrollment_root.name, 'request_event_id': pending.request_event_id,
        'request_fingerprint': pending.request_fingerprint, 'scope': asdict(scope),
        'database_version': database_version, 'publication_authorized': False,
        'execution_authorized': False,
    }, sort_keys=True).encode('ascii')
    # Parent lock serializes preparation without recursively taking the staging
    # function's enrollment-root directory lock.
    fd = os.open(enrollment_root.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        for info in (os.fstat(fd), enrollment_root.stat()):
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                raise ValueError('Native pending enrollment storage is not protected.')
        if any(os.path.lexists(path) for path in (reservation, committed, enrollment_root / 'editor-pending-review')):
            raise ValueError('Preserve existing pending installation for independent reconciliation.')
        with owner, owner.cursor() as cursor:
            if resolve(cursor) != pending:
                raise ValueError('Pending review changed before role installation.')
            _write(reservation, payload, 0, 0, 0o600)
            _sync_directory(enrollment_root)
            credentials = provision_native_pending_inventory_roles(
                cursor, database_version=database_version, connection_id=scope.connection,
                maker_id=pending.maker_id, checker_id=pending.checker_id,
            )
            stage_pending_review_material(
                enrollment_root, project=project, scope=scope, pending=pending,
                database_version=database_version, authentication_startup=authentication_startup,
                signer_custody=signer_custody, **credentials,
            )
            if resolve(cursor) != pending:
                raise ValueError('Pending review changed during role installation.')
        # The transaction context above returned normally. Preserve a pending
        # reservation if the final receipt cannot be committed or fsynced.
        os.link(reservation, committed, follow_symlinks=False)
        _sync_directory(enrollment_root)
        reservation.unlink()
        _sync_directory(enrollment_root)
    finally:
        os.close(fd)

def _private_installer_payload(directory: Path, name: str, *, limit: int = 8192) -> bytes:
    fd = os.open(directory / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode) or (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (0, 0, 0o600)
            or info.st_nlink != 1 or not 0 < info.st_size <= limit
        ):
            raise ValueError('Unqualified private installer custody.')
        return stream.read(limit + 1)


def prepare_installer_pending_custody(
    enrollment_root: Path, *, project: str, scope: PublisherScope, pending: PendingReviewerRequest,
    database_version: int, budget: dict,
) -> tuple[dict[str, bytes], dict[str, bytes]]:
    """Automatically prepare one root-owned reviewer signer and independent TLS.

    These are installer material only. No review approval or provider grant is
    produced, and mutable workspace code never receives these files.
    """
    if (
        os.geteuid() != 0 or enrollment_root.resolve(strict=True) != enrollment_root
        or enrollment_root.parent.parent.name != project or enrollment_root.parent.name != 'inventory-publisher'
        or not re.fullmatch(r'[a-f0-9]{64}', enrollment_root.name)
        or not re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', project)
        or (pending.intent.connection_id, pending.intent.provider_id, pending.intent.cluster_id)
        != (scope.connection, scope.provider_id, scope.cluster)
        or type(database_version) is not int or not 0 < database_version < 2**31
        or type(budget) is not dict or set(budget) != {'schema', 'budget_key', 'password'}
        or budget['schema'] != 'kaori.login_budget.redis_acl.v1'
        or any(type(budget[k]) is not str or re.fullmatch(r'[a-f0-9]{64}', budget[k]) is None
               for k in ('budget_key', 'password')) or budget['budget_key'] == budget['password']
    ):
        raise ValueError('Unqualified independent pending custody inputs.')
    binding = {'schema': 'kaori.inventory.editor_reviewer_binding.v1', 'project': project,
               'cluster': scope.cluster, 'connection': scope.connection, 'reviewer_id': pending.checker_id}
    expected = {
        'schema': 'kaori.inventory.editor_pending_custody.v1', 'binding': binding,
        'request_event_id': pending.request_event_id, 'request_fingerprint': pending.request_fingerprint,
        'database_version': database_version,
    }
    destination = enrollment_root / 'installer-review-custody'
    fd = os.open(enrollment_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        info = os.fstat(fd)
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError('Pending custody root is not protected.')
        if not os.path.lexists(destination):
            with TemporaryDirectory(prefix='.installer-custody-', dir=enrollment_root) as temporary:
                draft = Path(temporary) / 'custody'
                _directory(draft, 0, 0, 0o700)
                key = Ed25519PrivateKey.generate()
                _write(draft / 'root.key', key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()),
                       0, 0, 0o600)
                _write(draft / 'root.pub', key.public_key().public_bytes_raw().hex().encode('ascii') + b'\n',
                       0, 0, 0o600)
                _write(draft / 'binding.json', json.dumps(binding, sort_keys=True).encode('ascii'), 0, 0, 0o600)
                _write(draft / 'custody.json', json.dumps(expected, sort_keys=True).encode('ascii'), 0, 0, 0o600)
                material = {'schema': 'kaori.inventory.editor_authentication_startup.v1',
                            'session_key': secrets.token_hex(32), 'budget_key': budget['budget_key'],
                            'redis_uri': 'redis://kaori_inventory_authentication_budget:'
                                         + budget['password'] + '@redis:6379/2'}
                _write(draft / 'authentication.json', json.dumps(
                    {'version': database_version, 'material': material}, sort_keys=True,
                ).encode('ascii'), 0, 0, 0o600)
                prepare_reviewer_tls(draft, host=CANONICAL_REVIEWER_HOST)
                _sync_directory(draft)
                draft.rename(destination)
                os.fsync(fd)
        directory = destination.lstat()
        if (not stat.S_ISDIR(directory.st_mode) or destination.resolve(strict=True) != destination
                or (directory.st_uid, directory.st_gid, stat.S_IMODE(directory.st_mode)) != (0, 0, 0o700)):
            raise ValueError('Unqualified existing reviewer custody.')
        if json.loads(_private_installer_payload(destination, 'custody.json'), object_pairs_hook=_unique_object) != expected:
            raise ValueError('Preserve the original request-bound installer custody.')
        signer = {name: _private_installer_payload(destination, name) for name in
                  ('binding.json', 'root.key', 'root.pub')}
        if json.loads(signer['binding.json'], object_pairs_hook=_unique_object) != binding:
            raise ValueError('Existing independent signing binding differs.')
        key = load_pem_private_key(signer['root.key'], password=None)
        if not isinstance(key, Ed25519PrivateKey) or key.public_key().public_bytes_raw().hex().encode() != signer['root.pub'].strip():
            raise ValueError('Existing independent signing key differs.')
        auth = _private_installer_payload(destination, 'authentication.json')
        envelope = json.loads(auth, object_pairs_hook=_unique_object)
        value = envelope['material']
        if (set(envelope) != {'version', 'material'} or envelope['version'] != database_version
                or set(value) != {'schema', 'session_key', 'budget_key', 'redis_uri'}
                or value['schema'] != 'kaori.inventory.editor_authentication_startup.v1'
                or value['budget_key'] != budget['budget_key']
                or value['redis_uri'] != 'redis://kaori_inventory_authentication_budget:' + budget['password'] + '@redis:6379/2'
                or re.fullmatch(r'[a-f0-9]{64}', value['session_key']) is None
                or value['session_key'] in (budget['budget_key'], budget['password'])):
            raise ValueError('Existing independent Authentication startup differs.')
        tls = destination / 'reviewer-tls'
        openssl = shutil.which('openssl')
        if openssl is None:
            raise ValueError('Reviewer TLS readback unavailable.')
        # Historical custody must remain readable for the existing expiry/archive checks.
        # Only the new exclusive Authentication listener requires the canonical leaf.
        try:
            _check(openssl, tls / 'tls.crt', tls / 'tls.key', host=CANONICAL_REVIEWER_HOST)
        except ValueError:
            _check(openssl, tls / 'tls.crt', tls / 'tls.key')
        return signer, {'authentication.json': auth, 'tls.crt': _private_installer_payload(tls, 'tls.crt'),
                        'tls.key': _private_installer_payload(tls, 'tls.key')}
    finally:
        os.close(fd)

def _read_generation_material(path: Path, *, uid: int, gid: int, mode: int, limit: int = 32768) -> bytes:
    if path.resolve(strict=True) != path:
        raise ValueError('Unqualified existing generation path.')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (uid, gid, mode)
            or not 0 < info.st_size <= limit
        ):
            raise ValueError('Unqualified existing generation material.')
        raw = stream.read(limit + 1)
        if len(raw) != info.st_size:
            raise ValueError('Existing generation material changed.')
        return raw


def stage_canonical_review_session(
    enrollment_root: Path, *, project: str, scope: PublisherScope,
    pending: PendingReviewerRequest, database_version: int,
) -> None:
    """Stage the existing scoped session only for an immutable application window.

    Caller owns lifecycle exclusion, exact workload admission and channel
    shutdown checks. Never reissue credentials, change a role, or copy the
    integration keyring, signer, password or Redis URI to the application.
    """
    denied = 'Canonical review session material is not qualified.'
    if (
        os.geteuid() != 0 or enrollment_root.resolve(strict=True) != enrollment_root
        or enrollment_root.parent.parent.name != project or enrollment_root.parent.name != 'inventory-publisher'
        or re.fullmatch(r'[a-f0-9]{64}', enrollment_root.name) is None
        or re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', project) is None
        or scope.web_uid != 1000 or scope.web_uid in (scope.writer_uid, REVIEWER_UID, AUTHENTICATION_UID)
        or type(database_version) is not int or not 0 < database_version < 2**31
        or (pending.intent.connection_id, pending.intent.provider_id, pending.intent.cluster_id)
        != (scope.connection, scope.provider_id, scope.cluster)
    ):
        raise ValueError(denied)
    fd = os.open(enrollment_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        entry = os.fstat(fd)
        if (entry.st_uid, entry.st_gid, stat.S_IMODE(entry.st_mode)) != (0, 0, 0o700):
            raise ValueError(denied)
        root = enrollment_root / 'editor-pending-review'
        destination = root / 'canonical-authority'
        if os.path.lexists(destination) or os.path.lexists(enrollment_root / 'editor-pending-install.pending'):
            raise ValueError(denied)
        for relative, uid, gid, mode in (
            ('', 0, 0, 0o711), ('config', 0, 0, 0o755),
            ('authentication-startup', 0, AUTHENTICATION_UID, 0o750),
            ('decision-channel', REVIEWER_UID, AUTHENTICATION_UID, 0o2710),
            ('grant-channel', 0, REVIEWER_GID, 0o710),
        ):
            path = root / relative
            info = path.lstat()
            if (
                path.resolve(strict=True) != path or not stat.S_ISDIR(info.st_mode)
                or (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (uid, gid, mode)
            ):
                raise ValueError(denied)
        if any(list((root / channel).iterdir()) for channel in ('decision-channel', 'grant-channel')):
            raise ValueError(denied)
        config = json.loads(_read_generation_material(
            root / 'config/pending.json', uid=0, gid=0, mode=0o444,
        ), object_pairs_hook=_unique_object)
        receipt = json.loads(_read_generation_material(
            enrollment_root / 'editor-pending-install.verified', uid=0, gid=0, mode=0o600,
        ), object_pairs_hook=_unique_object)
        if config != {
            'schema': 'kaori.inventory.pending_reviewer.v1', 'project': project, 'cluster': scope.cluster,
            'connection': scope.connection, 'provider_id': scope.provider_id, 'maker_id': pending.maker_id,
            'checker_id': pending.checker_id, 'request_event_id': pending.request_event_id,
            'request_fingerprint': pending.request_fingerprint, 'pod_cidr': pending.intent.pod_cidr,
            'service_cidr': pending.intent.service_cidr,
        } or receipt != {
            'schema': 'kaori.inventory.editor_pending_install.v1', 'project': project,
            'enrollment_sha256': enrollment_root.name, 'request_event_id': pending.request_event_id,
            'request_fingerprint': pending.request_fingerprint, 'scope': asdict(scope),
            'database_version': database_version, 'publication_authorized': False, 'execution_authorized': False,
        }:
            raise ValueError(denied)
        envelope = json.loads(_read_generation_material(
            root / 'authentication-startup/authentication.json',
            uid=AUTHENTICATION_UID, gid=AUTHENTICATION_UID, mode=0o600,
        ), object_pairs_hook=_unique_object)
        if (
            type(envelope) is not dict or set(envelope) != {'version', 'material'}
            or type(envelope['version']) is not int or envelope['version'] != database_version
            or type(envelope['material']) is not dict
        ):
            raise ValueError(denied)
        material = envelope['material']
        if (
            set(material) != {'schema', 'session_key', 'budget_key', 'redis_uri'}
            or material['schema'] != 'kaori.inventory.editor_authentication_startup.v1'
            or type(material['session_key']) is not str or re.fullmatch(r'[a-f0-9]{64}', material['session_key']) is None
            or material['session_key'] == material['budget_key']
        ):
            raise ValueError(denied)
        from scripts.devcontainer.inventory_editor_launch import qualify_pending_authentication_database_material

        proof_db = _read_generation_material(
            root / 'authentication-postgresql-runtime.json', uid=AUTHENTICATION_UID, gid=AUTHENTICATION_UID, mode=0o600,
        )
        proof_envelope = json.loads(proof_db, object_pairs_hook=_unique_object)
        if (type(proof_envelope) is not dict or set(proof_envelope) != {'version', 'material'}
                or type(proof_envelope['version']) is not int or proof_envelope['version'] != database_version):
            raise ValueError(denied)
        qualify_pending_authentication_database_material(proof_envelope['material'])
        payload = json.dumps({'version': database_version, 'material': {
            'schema': 'kaori.inventory.canonical_review_session.v1', 'connection': scope.connection,
            'checker_id': pending.checker_id, 'request_event_id': pending.request_event_id,
            'request_fingerprint': pending.request_fingerprint, 'session_key': material['session_key'],
        }}, sort_keys=True).encode('ascii')
        with TemporaryDirectory(prefix='.canonical-review-stage-', dir=root) as temporary:
            stage = Path(temporary) / 'canonical-authority'
            _directory(stage, 0, 0, 0o711)
            _write(stage / 'canonical-session.json', payload, scope.web_uid, scope.web_uid, 0o600)
            _write(stage / 'canonical-proof-db.json', proof_db, scope.web_uid, scope.web_uid, 0o600)
            _directory(stage / 'decision-channel', REVIEWER_UID, scope.web_uid, 0o2710)
            _sync_directory(stage / 'decision-channel')
            _sync_directory(stage)
            os.rename(stage, destination)
            _sync_directory(root)
    finally:
        os.close(fd)


def reconcile_native_pending_review_installation(
    enrollment_root: Path, *, owner, project: str, scope: PublisherScope,
    pending: PendingReviewerRequest, database_version: int, budget: dict,
    qualify_existing_roles: Callable[[dict[str, bytes]], None],
) -> None:
    """Retain the original protected identities; replace only request-bound material.

    The caller owns global/target lifecycle exclusion and independent proof
    that no publisher/checker process or publication side effect exists.
    The role callback must verify effective privileges and credential readback,
    never provision or modify identities. No application or provider writes.
    """
    denied = 'Existing pending generation is not qualified for reconciliation.'
    if (
        os.geteuid() != 0 or enrollment_root.resolve(strict=True) != enrollment_root
        or enrollment_root.parent.parent.name != project or enrollment_root.parent.name != 'inventory-publisher'
        or not re.fullmatch(r'[a-f0-9]{64}', enrollment_root.name)
        or not re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', project)
        or type(database_version) is not int or not 0 < database_version < 2**31
    ):
        raise ValueError(denied)
    def directory(path, uid, gid, mode):
        info = path.lstat()
        if (path.resolve(strict=True) != path or not stat.S_ISDIR(info.st_mode)
                or (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (uid, gid, mode)):
            raise ValueError(denied)
    fd = os.open(enrollment_root.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        parent = os.fstat(fd)
        if parent.st_uid != 0 or parent.st_mode & 0o022:
            raise ValueError(denied)
        directory(enrollment_root, 0, 0, 0o700)
        journal = enrollment_root / 'editor-pending-install.pending'
        if os.path.lexists(journal):
            raise ValueError(denied)
        old = enrollment_root / 'editor-pending-review'
        custody = enrollment_root / 'installer-review-custody'
        directory(old, 0, 0, 0o711)
        directory(custody, 0, 0, 0o700)
        directory(old / 'config', 0, 0, 0o755)
        directory(old / 'authentication-startup', 0, AUTHENTICATION_UID, 0o750)
        directory(old / 'signer', REVIEWER_UID, REVIEWER_GID, 0o700)
        directory(old / 'publish-authority', 0, 0, 0o755)
        directory(old / 'grant-channel', 0, REVIEWER_GID, 0o710)
        directory(old / 'decision-channel', REVIEWER_UID, AUTHENTICATION_UID, 0o2710)
        if any(list((old / part).iterdir()) for part in ('grant-channel', 'decision-channel')):
            raise ValueError(denied)
        canonical = old / 'canonical-authority'
        if os.path.lexists(canonical):
            directory(canonical, 0, 0, 0o711)
            directory(canonical / 'decision-channel', REVIEWER_UID, scope.web_uid, 0o2710)
            if list((canonical / 'decision-channel').iterdir()):
                raise ValueError(denied)
        if {p.name for p in (old / 'authentication-startup').iterdir()} != {'authentication.json', 'tls.crt', 'tls.key'}:
            raise ValueError(denied)
        config = json.loads(_read_generation_material(old / 'config/pending.json', uid=0, gid=0, mode=0o444),
                            object_pairs_hook=_unique_object)
        previous = PendingReviewerRequest(
            LocalInventoryStoreIntent(scope.connection, scope.provider_id, scope.cluster, 'kaori-automation',
                                      config['pod_cidr'], config['service_cidr']),
            config['maker_id'], config['checker_id'], config['request_event_id'], config['request_fingerprint'],
        )
        if config != {
            'schema': 'kaori.inventory.pending_reviewer.v1', 'project': project, 'cluster': scope.cluster,
            'connection': scope.connection, 'provider_id': scope.provider_id, 'maker_id': previous.maker_id,
            'checker_id': previous.checker_id, 'request_event_id': previous.request_event_id,
            'request_fingerprint': previous.request_fingerprint, 'pod_cidr': previous.intent.pod_cidr,
            'service_cidr': previous.intent.service_cidr,
        }:
            raise ValueError(denied)
        receipt = json.loads(_private_installer_payload(enrollment_root, 'editor-pending-install.verified'),
                             object_pairs_hook=_unique_object)
        expected = {
            'schema': 'kaori.inventory.editor_pending_install.v1', 'project': project,
            'enrollment_sha256': enrollment_root.name, 'request_event_id': previous.request_event_id,
            'request_fingerprint': previous.request_fingerprint, 'scope': asdict(scope),
            'database_version': database_version, 'publication_authorized': False, 'execution_authorized': False,
        }
        if receipt != expected:
            raise ValueError(denied)
        # Existing directory was checked before this read; the custody helper
        # may only take its read-and-verify branch (no generation).
        signer, startup = prepare_installer_pending_custody(
            enrollment_root, project=project, scope=scope, pending=previous,
            database_version=database_version, budget=budget,
        )
        for name, raw in signer.items():
            if _read_generation_material(old / 'signer' / name, uid=REVIEWER_UID, gid=REVIEWER_GID, mode=0o600) != raw:
                raise ValueError(denied)
        for name, raw in startup.items():
            if _read_generation_material(old / 'authentication-startup' / name, uid=AUTHENTICATION_UID,
                                         gid=AUTHENTICATION_UID, mode=0o600) != raw:
                raise ValueError(denied)
        pin = _read_generation_material(old / 'publish-authority/editor-publish-reviewer.pub',
                                        uid=0, gid=0, mode=0o444)
        if pin != signer['root.pub'].strip() + b'\n':
            raise ValueError(denied)
        names = {entry.name for entry in (old / 'publish-authority').iterdir()}
        candidates = names - {'editor-publish-reviewer.pub'}
        grant_name = None
        historical_grant = None
        if candidates:
            if len(candidates) != 1:
                raise ValueError(denied)
            grant_name = next(iter(candidates))
            if re.fullmatch(r'editor-publish-[a-f0-9-]{36}\.json', grant_name) is None:
                raise ValueError(denied)
            directory(enrollment_root / 'socket', scope.writer_uid, scope.writer_uid, 0o750)
            if list((enrollment_root / 'socket').iterdir()):
                raise ValueError(denied)
            historical_grant = _read_generation_material(old / 'publish-authority' / grant_name,
                                                         uid=0, gid=0, mode=0o444, limit=4096)
        credentials = {
            role + '_db': _read_generation_material(old / (role + '-postgresql-runtime.json'), uid=uid, gid=gid,
                                                   mode=0o600)
            for role, uid, gid in (('receiver', 0, 0), ('reviewer', REVIEWER_UID, REVIEWER_GID),
                                   ('authentication', AUTHENTICATION_UID, AUTHENTICATION_UID))
        }
        payload = json.dumps({**expected, 'request_event_id': pending.request_event_id,
                              'request_fingerprint': pending.request_fingerprint}, sort_keys=True).encode('ascii')
        with TemporaryDirectory(prefix='.pending-recovery-', dir=enrollment_root) as temp:
            draft = Path(temp) / project / 'inventory-publisher' / enrollment_root.name
            draft.mkdir(parents=True, mode=0o700)
            with owner, owner.cursor() as cursor:
                def check_current():
                    if observe_native_pending_review(cursor, scope=scope) != pending:
                        raise ValueError(denied)
                    if historical_grant is None:
                        directory(enrollment_root / 'socket', scope.writer_uid, scope.writer_uid, 0o750)
                        if list((enrollment_root / 'socket').iterdir()):
                            raise ValueError(denied)
                        verify_expired_no_grant_history(cursor, scope=scope, previous=previous,
                                                        successor=pending, now=datetime.now(UTC))
                    else:
                        directory(enrollment_root / 'socket', scope.writer_uid, scope.writer_uid, 0o750)
                        if list((enrollment_root / 'socket').iterdir()) or grant_name is None:
                            raise ValueError(denied)
                        archive = enrollment_root / f'expired-generation-{previous.request_event_id}'
                        original = archive / 'editor-pending-review' if archive.is_dir() else old
                        if (set(entry.name for entry in (original / 'publish-authority').iterdir()) != names
                                or _read_generation_material(original / 'publish-authority' / grant_name,
                                                             uid=0, gid=0, mode=0o444, limit=4096) != historical_grant
                                or _read_generation_material(original / 'publish-authority/editor-publish-reviewer.pub',
                                                             uid=0, gid=0, mode=0o444) != pin):
                            raise ValueError(denied)
                        verify_expired_committed_review(cursor, scope=scope, previous=previous,
                                                        grant=historical_grant, pin=pin, now=datetime.now(UTC),
                                                        successor=pending)
                check_current()
                qualify_existing_roles(credentials)
                # Make a fresh Authentication session context but retain the
                # exact existing signer, Redis budget and restricted DBs. Retain a
                # canonical TLS leaf; migrate only an archived legacy hostname.
                envelope = json.loads(startup['authentication.json'], object_pairs_hook=_unique_object)
                envelope['material']['session_key'] = secrets.token_hex(32)
                startup = {**startup, 'authentication.json': json.dumps(envelope, sort_keys=True).encode('ascii')}
                new_custody = draft / 'installer-review-custody'
                _directory(new_custody, 0, 0, 0o700)
                for name, raw in signer.items():
                    _write(new_custody / name, raw, 0, 0, 0o600)
                old_custody = json.loads(_private_installer_payload(custody, 'custody.json'),
                                         object_pairs_hook=_unique_object)
                _write(new_custody / 'custody.json', json.dumps({
                    **old_custody, 'request_event_id': pending.request_event_id,
                    'request_fingerprint': pending.request_fingerprint,
                }, sort_keys=True).encode('ascii'), 0, 0, 0o600)
                _write(new_custody / 'authentication.json', startup['authentication.json'], 0, 0, 0o600)
                if x509.load_pem_x509_certificate(startup['tls.crt']).extensions.get_extension_for_class(
                    x509.SubjectAlternativeName
                ).value.get_values_for_type(x509.DNSName) == [CANONICAL_REVIEWER_HOST]:
                    _directory(new_custody / 'reviewer-tls', 0, 0, 0o700)
                    for name in ('tls.crt', 'tls.key'):
                        _write(new_custody / 'reviewer-tls' / name, startup[name], 0, 0, 0o600)
                else:
                    # Old TLS files remain in the existing immutable generation archive.
                    # A new leaf is created only in the isolated, uncommitted draft.
                    prepare_reviewer_tls(new_custody, host=CANONICAL_REVIEWER_HOST)
                    startup = {**startup, **{
                        name: _private_installer_payload(new_custody / 'reviewer-tls', name)
                        for name in ('tls.crt', 'tls.key')
                    }}
                _sync_directory(new_custody / 'reviewer-tls')
                _sync_directory(new_custody)
                stage_pending_review_material(
                    draft, project=project, scope=scope, pending=pending, database_version=database_version,
                    authentication_startup=startup, signer_custody=signer, **credentials,
                )
                check_current()
                archive_expired_generation(enrollment_root, event_id=previous.request_event_id, reservation=payload)
                for name in ('installer-review-custody', 'editor-pending-review'):
                    os.rename(draft / name, enrollment_root / name)
                    _sync_directory(enrollment_root)
                check_current()
            os.link(journal, enrollment_root / 'editor-pending-install.verified', follow_symlinks=False)
            _sync_directory(enrollment_root)
            journal.unlink()
            _sync_directory(enrollment_root)
    finally:
        os.close(fd)


def install_existing_authentication_budget(
    directory: Path, *, redis, default_password: str, existing_only: bool = False,
) -> dict:
    """Add only the previously reviewed finite Redis login-budget identity.

    The private installer owns the lifecycle locks. Preserve default ACL and
    existing users, keep a crash reservation, and never rotate an existing role.
    The running Redis ACL is verified; a changed bind inode is used on a future
    target-scoped recreation (an old-container restart will fail closed).
    """
    from redis.exceptions import ResponseError

    from scripts.devcontainer.inventory_editor_overlap_observation import (
        _REDIS_COMMANDS,
        _REDIS_ROLE,
        _budget_key_patterns,
        _verify_acl_readback,
    )

    if os.geteuid() != 0 or directory.resolve(strict=True) != directory:
        raise ValueError('Protected Redis budget installer required.')
    final = directory / 'inventory-authentication-budget.json'
    pending = directory / 'inventory-authentication-budget.pending'
    acl = directory / 'users.acl'
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (1000, 1000, 0o700):
            raise ValueError('Redis budget directory is not private.')
        fcntl.flock(fd, fcntl.LOCK_EX)
        if os.path.lexists(pending):
            raise ValueError('Preserve incomplete Redis budget installation for reconciliation.')
        with os.fdopen(os.open(acl, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
            before_acl = os.fstat(stream.fileno())
            if (not stat.S_ISREG(before_acl.st_mode) or before_acl.st_nlink != 1
                    or stat.S_IMODE(before_acl.st_mode) != 0o600 or not 0 < before_acl.st_size <= 32768):
                raise ValueError('Existing Redis ACL file is not qualified.')
            original = stream.read(32769)
        default_hash = sha256(default_password.encode('ascii')).hexdigest()
        default = redis.acl_getuser('default')
        if (not default or default['passwords'] != [default_hash] or not redis.ping()
                or b'user default on #' + default_hash.encode('ascii') not in original):
            raise ValueError('Existing native Redis identity differs.')

        def qualification(value):
            patterns, probes = _budget_key_patterns(bytes.fromhex(value['budget_key']))
            password_hash = sha256(value['password'].encode('ascii')).hexdigest()
            raw = redis.execute_command('ACL', 'GETUSER', _REDIS_ROLE)
            if type(raw) is not list or len(raw) != 12 or len(set(raw[::2])) != 6:
                raise ValueError('Restricted Authentication Redis identity unavailable.')
            normalized = dict(zip(raw[::2], raw[1::2], strict=True))
            checks = []
            for op in (('GET', probes[0]), ('GET', probes[1]), ('SELECT', 2), ('SELECT', 1),
                       ('GET', 'unrelated'), ('ACL', 'LIST')):
                try:
                    checks.append(redis.execute_command('ACL', 'DRYRUN', _REDIS_ROLE, *op))
                except ResponseError as exc:
                    checks.append(str(exc))
            _verify_acl_readback(json.dumps(normalized) + '\n' + '\n'.join(checks),
                                 patterns=patterns, password_sha256=password_hash)
            commands = sorted(_REDIS_COMMANDS, key=lambda item: (item != '-@all', item))
            return ('user ' + _REDIS_ROLE + ' on #' + password_hash + ' ' + ' '.join(sorted(patterns))
                    + ' ' + ' '.join(commands) + '\n').encode('ascii')

        if os.path.lexists(final):
            with os.fdopen(os.open(final, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
                info = os.fstat(stream.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (1000, 1000, 0o600)
                        or not 0 < info.st_size <= 4096):
                    raise ValueError('Existing Redis budget custody is not protected.')
                value = json.loads(stream.read(4097), object_pairs_hook=_unique_object)
            if (type(value) is not dict or set(value) != {'schema', 'budget_key', 'password'}
                    or value['schema'] != 'kaori.login_budget.redis_acl.v1'
                    or any(type(value[k]) is not str or re.fullmatch(r'[a-f0-9]{64}', value[k]) is None
                           for k in ('budget_key', 'password'))):
                raise ValueError('Existing Redis budget custody differs.')
            if qualification(value) not in original:
                raise ValueError('Existing Redis ACL file differs from protected budget.')
            return value
        if existing_only:
            raise ValueError('Existing restricted Redis budget custody required for recovery.')
        if _REDIS_ROLE in redis.acl_users() or b'user ' + _REDIS_ROLE.encode('ascii') + b' ' in original:
            raise ValueError('Preserve existing Redis role without qualified installer custody.')
        active = set(redis.acl_list())
        value = {'schema': 'kaori.login_budget.redis_acl.v1',
                 'budget_key': secrets.token_hex(32), 'password': secrets.token_hex(32)}
        _write(pending, json.dumps(value, sort_keys=True).encode('ascii'), 1000, 1000, 0o600)
        os.fsync(fd)
        patterns, _ = _budget_key_patterns(bytes.fromhex(value['budget_key']))
        password_hash = sha256(value['password'].encode('ascii')).hexdigest()
        commands = sorted(_REDIS_COMMANDS, key=lambda item: (item != '-@all', item))
        redis.execute_command('ACL', 'SETUSER', _REDIS_ROLE, 'reset', 'on', '#'+password_hash,
                              *sorted(patterns), *commands)
        line = qualification(value)
        if not active <= set(redis.acl_list()) or len(set(redis.acl_list()) - active) != 1:
            raise ValueError('Existing Redis ACL changed during additive installation.')
        def file_identity(info):
            return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
                    info.st_uid, info.st_gid, info.st_mode, info.st_nlink)
        if file_identity(acl.lstat()) != file_identity(before_acl) or acl.read_bytes() != original:
            raise ValueError('Existing Redis ACL file changed during installation.')
        with TemporaryDirectory(prefix='.budget-install-', dir=directory) as temp:
            candidate = Path(temp) / 'users.acl'
            _write(candidate, original.rstrip(b'\n') + b'\n' + line,
                   before_acl.st_uid, before_acl.st_gid, 0o600)
            candidate.replace(acl)
            os.fsync(fd)
        if line not in acl.read_bytes():
            raise ValueError('Restricted Redis ACL file readback failed.')
        os.link(pending, final, follow_symlinks=False)
        os.fsync(fd)
        pending.unlink()
        os.fsync(fd)
        return value
    finally:
        os.close(fd)
