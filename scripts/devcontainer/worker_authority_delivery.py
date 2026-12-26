"""Pure review of proposed independent worker authority mount metadata (#6460).

Metadata comparison is not trusted custody, proof authenticity, authority
delivery permission or runtime admission. The independent deployment writer
may publish only a current, signed controller result to the pre-provisioned
project volume; no key or volume creation, application writes or dispatch.
"""

from __future__ import annotations

import fcntl
import json
import os
import posixpath
import re
import secrets
import stat
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Literal

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement, verify_statement
from app.infrastructure_automation.remote_runtime_measurement import _time
from scripts.devcontainer.issuer_receipt import _read_public_install_file, _write_once_public_receipt
from scripts.devcontainer.portable_docker import PROJECT

_VOLUME_SUFFIX = '-automation-worker-authority'
_DESTINATION = '/run/kaori/automation-worker-authority'
_SERVICES = ('workspace', 'automation-worker')
_ID = re.compile(r'[a-f0-9]{64}')
_LABEL = 'org.kaori.automation-worker-authority'


@dataclass(frozen=True, slots=True)
class WorkerAuthorityDeliveryReview:
    """Non-authorizing observation of the two fixed candidate consumer mounts."""

    status: Literal['absent', 'mount_metadata_matched']
    volume_name: str
    services: tuple[str, ...] = _SERVICES
    delivery_authorized: bool = field(default=False, init=False)
    authority_verified: bool = field(default=False, init=False)
    execution_authorized: bool = field(default=False, init=False)


def _deny() -> ValueError:
    return ValueError('Independent worker authority mount metadata is unqualified.')


def _path(value: object) -> str:
    if type(value) is not str or not value.startswith('/') or '\x00' in value:
        raise _deny()
    return posixpath.normpath('/' + value.lstrip('/'))


def _overlap(left: str, right: str) -> bool:
    return left == right or left.startswith(right.rstrip('/') + '/') or right.startswith(left.rstrip('/') + '/')


def _source_alias(source: object, *, volume: str, mountpoint: str | None) -> bool:
    if type(source) is not str or not source or '\x00' in source:
        raise _deny()
    return source == volume or (
        mountpoint is not None and source.startswith('/') and _overlap(_path(source), mountpoint)
    )


def _matching_mounts(
    items: object, *, target_key: str, name_key: str, volume: str, mountpoint: str | None
) -> list[dict]:
    if type(items) is not list:
        raise _deny()
    matches = []
    actual = target_key == 'Destination'
    for item in items:
        if type(item) is not dict:
            raise _deny()
        kind = item.get('Type')
        if kind not in ('bind', 'volume', 'tmpfs'):
            raise _deny()
        normalized = _path(item.get(target_key))
        if actual and type(item.get('RW')) is not bool:
            raise _deny()
        if not actual and 'ReadOnly' in item and type(item['ReadOnly']) is not bool:
            raise _deny()
        source_alias = False
        if kind in ('bind', 'volume'):
            source_alias = _source_alias(item.get('Source'), volume=volume, mountpoint=mountpoint)
        if actual and kind == 'volume':
            if type(item.get('Name')) is not str or not item['Name'] or type(item.get('Driver')) is not str:
                raise _deny()
            source_alias = source_alias or item['Name'] == volume
        if item.get(name_key) == volume or source_alias or _overlap(normalized, _DESTINATION):
            matches.append(item)
    return matches


def _check_alternate_mounts(host: dict, *, volume: str, mountpoint: str | None) -> None:
    """Reject ambiguous legacy mount forms or overlap even if absent from Mounts."""
    if 'Binds' not in host or 'VolumesFrom' not in host:
        raise _deny()
    volumes_from = host['VolumesFrom']
    if volumes_from not in (None, []):
        raise _deny()
    binds = host['Binds']
    if binds is not None:
        if type(binds) is not list:
            raise _deny()
        for spec in binds:
            if type(spec) is not str:
                raise _deny()
            fields = spec.rsplit(':', 2)
            if len(fields) == 2:
                source, target = fields
            elif len(fields) == 3 and fields[2]:
                source, target, _ = fields
            else:
                raise _deny()
            if _source_alias(source, volume=volume, mountpoint=mountpoint) or _overlap(_path(target), _DESTINATION):
                # Never qualify authority via short bind syntax; it cannot
                # prove the exact named-volume/NoCopy long-form contract.
                raise _deny()
    # Docker omits this optional field when no tmpfs mounts are configured.
    tmpfs = host.get('Tmpfs')
    if tmpfs is not None:
        if type(tmpfs) is not dict:
            raise _deny()
        for target, options in tmpfs.items():
            if type(options) is not str or _overlap(_path(target), _DESTINATION):
                raise _deny()


def _volume_mountpoint(project: str, volume: str, inspected: object) -> str | None:
    if type(inspected) is not list or len(inspected) > 1:
        raise _deny()
    if not inspected:
        return None
    record = inspected[0]
    if type(record) is not dict:
        raise _deny()
    labels = record.get('Labels')
    mountpoint = _path(record.get('Mountpoint'))
    if (
        record.get('Name') != volume
        or record.get('Driver') != 'local'
        or record.get('Scope') != 'local'
        or record.get('Options') not in (None, {})
        or mountpoint == '/'
        or record['Mountpoint'] != mountpoint
        or type(labels) is not dict
        or labels.get(_LABEL + '.project') != project
        or labels.get(_LABEL + '.purpose') != 'independent-review'
    ):
        raise _deny()
    return mountpoint


def _service_mount(record: object, *, project: str, service: str, volume: str, mountpoint: str | None) -> str:
    if type(record) is not dict:
        raise _deny()
    state, config, host = (record.get(key) for key in ('State', 'Config', 'HostConfig'))
    cid = record.get('Id')
    if (
        type(state) is not dict
        or type(config) is not dict
        or type(host) is not dict
        or type(cid) is not str
        or _ID.fullmatch(cid) is None
    ):
        raise _deny()
    labels = config.get('Labels')
    if (
        type(labels) is not dict
        or labels.get('com.docker.compose.project') != project
        or labels.get('com.docker.compose.service') != service
        or state.get('Running') is not True
        or state.get('Paused') is not False
        or state.get('Restarting') is not False
        or host.get('Privileged') is not False
    ):
        raise _deny()
    _check_alternate_mounts(host, volume=volume, mountpoint=mountpoint)
    configured = host.get('Mounts')
    if configured is None:
        configured = []
    actual = _matching_mounts(
        record.get('Mounts'), target_key='Destination', name_key='Name', volume=volume, mountpoint=mountpoint
    )
    planned = _matching_mounts(configured, target_key='Target', name_key='Source', volume=volume, mountpoint=mountpoint)
    if mountpoint is None:
        if actual or planned:
            raise _deny()
        return cid
    if len(actual) != 1 or len(planned) != 1:
        raise _deny()
    mounted, wanted = actual[0], planned[0]
    options = wanted.get('VolumeOptions')
    if (
        mounted.get('Type') != 'volume'
        or mounted.get('Name') != volume
        or mounted.get('Destination') != _DESTINATION
        or mounted.get('Source') != mountpoint
        or mounted.get('Driver') != 'local'
        or mounted.get('RW') is not False
        or wanted.get('Type') != 'volume'
        or wanted.get('Source') != volume
        or wanted.get('Target') != _DESTINATION
        or wanted.get('ReadOnly') is not True
        or type(options) is not dict
        or set(options) != {'NoCopy'}
        or options.get('NoCopy') is not True
    ):
        raise _deny()
    return cid


def review_worker_authority_delivery(
    project: str, inspected_volume: object, consumer_records: object
) -> WorkerAuthorityDeliveryReview:
    """Compare caller-supplied, fixed-scope Docker observations; do not use as permission.

    Callers must independently establish the trusted observer, exact current
    deployment and external custodian. A label is not custody evidence. Existing
    app.security.authority_files still verifies actual root ownership, readonly
    filesystem and fixed filenames in the consumer. Nothing is mounted here.
    """
    if type(project) is not str or PROJECT.fullmatch(project) is None:
        raise _deny()
    if type(consumer_records) is not dict or set(consumer_records) != set(_SERVICES):
        raise _deny()
    volume = project + _VOLUME_SUFFIX
    mountpoint = _volume_mountpoint(project, volume, inspected_volume)
    identities = {
        _service_mount(
            consumer_records[service], project=project, service=service, volume=volume, mountpoint=mountpoint
        )
        for service in _SERVICES
    }
    if len(identities) != len(_SERVICES):
        raise _deny()
    return WorkerAuthorityDeliveryReview('mount_metadata_matched' if mountpoint is not None else 'absent', volume)


def _writer_mount(project: str) -> bool:
    if os.geteuid() != 0 or type(project) is not str or PROJECT.fullmatch(project) is None:
        return False
    # Docker's actual mount root carries the named local volume. A writable
    # ordinary directory or alternate project/bind cannot serve as the writer.
    suffix = '/volumes/' + project + _VOLUME_SUFFIX + '/_data'
    records = [
        fields
        for line in Path('/proc/self/mountinfo').read_text(encoding='ascii').splitlines()
        if len(fields := line.split()) > 8 and fields[4] == _DESTINATION
    ]
    if len(records) != 1:
        return False
    record = records[0]
    return (
        record[3].endswith(suffix)
        and posixpath.normpath(record[3]) == record[3]
        and 'rw' in record[5].split(',')
        and 'ro' not in record[5].split(',')
    )


def _open_writer(project: str) -> int:
    if not _writer_mount(project):
        raise _deny()
    fd = os.open(_DESTINATION, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != 0
            or info.st_mode & 0o022
            or os.fstatvfs(fd).f_flag & os.ST_RDONLY
        ):
            raise _deny()
        return fd
    except BaseException:
        os.close(fd)
        raise


def _pin_readback(fd: int, review_root: bytes, runtime_root: bytes) -> None:
    if (
        type(review_root) is not bytes
        or type(runtime_root) is not bytes
        or len(review_root) != 32
        or len(runtime_root) != 32
        or review_root == runtime_root
    ):
        raise _deny()
    for name, key in (('root.pub', review_root), ('runtime-root.pub', runtime_root)):
        raw = _read_public_install_file(fd, name, 65)
        expected = key.hex().encode('ascii')
        if raw not in (expected, expected + b'\n'):
            raise _deny()


def qualify_worker_authority_writer(project: str, review_root: bytes, runtime_root: bytes) -> bool:
    """No root/volume creation; compare pre-provisioned pins with authenticated policy."""
    try:
        fd = _open_writer(project)
        try:
            _pin_readback(fd, review_root, runtime_root)
            return True
        finally:
            os.close(fd)
    except (OSError, ValueError, UnicodeError):
        return False


def _candidate_payload(
    name: str, raw: bytes, *, pin: bytes, purpose: Literal['review', 'measurement'], now: datetime
) -> tuple[dict, datetime, datetime]:
    if type(raw) is not bytes or not 0 < len(raw) <= 16384:
        raise _deny()
    try:
        envelope = json.loads(raw)
        if (
            type(envelope) is not dict
            or set(envelope) != {'payload', 'signature'}
            or canonical_statement(envelope) != raw
        ):
            raise _deny()
        payload, signature = envelope['payload'], envelope['signature']
        if (
            type(payload) is not dict
            or type(signature) is not str
            or re.fullmatch(r'[a-f0-9]{128}', signature) is None
            or type(payload.get('selector')) is not dict
            or payload.get('state') != 'active'
        ):
            raise _deny()
        common = {
            'schema',
            'state',
            'selector',
            'target_authority_ref',
            'provenance_evidence_ref',
            'issued_at',
            'expires_at',
        }
        if purpose == 'review':
            prefix, schema, actor = 'worker-', 'kaori.automation.remote_worker_review.v1', 'reviewer_id'
            extra = {actor}
            maximum = timedelta(hours=1)
        elif purpose == 'measurement':
            prefix, schema, actor = 'measurement-', 'kaori.automation.remote_runtime_measurement.v1', 'measurer_id'
            extra = {actor, 'measured_at', 'measured_image_digest', 'measurement_evidence_ref'}
            maximum = timedelta(minutes=5)
        else:
            raise _deny()
        if (
            set(payload) != common | extra
            or payload['schema'] != schema
            or name != prefix + sha256(canonical_statement(payload['selector'])).hexdigest() + '.json'
            or type(payload[actor]) is not int
            or payload[actor] <= 0
            or any(
                type(payload[key]) is not str or _ID.fullmatch(payload[key]) is None
                for key in ('target_authority_ref', 'provenance_evidence_ref')
            )
        ):
            raise _deny()
        issued, expires = _time(payload['issued_at']), _time(payload['expires_at'])
        if (
            issued is None
            or expires is None
            or not issued <= now < expires
            or not timedelta(0) < expires - issued <= maximum
        ):
            raise _deny()
        if purpose == 'measurement':
            measured = _time(payload['measured_at'])
            if (
                measured is None
                or not measured <= issued <= now < min(expires, measured + timedelta(seconds=60))
                or expires > measured + timedelta(seconds=60)
                or payload['measured_image_digest'] != payload['selector'].get('execution_environment_digest')
                or type(payload['measurement_evidence_ref']) is not str
                or _ID.fullmatch(payload['measurement_evidence_ref']) is None
            ):
                raise _deny()
        if not verify_statement(
            canonical_statement(payload),
            issued_at=issued,
            expires_at=expires,
            signature=bytes.fromhex(signature),
            verification_key=Ed25519PublicKey.from_public_bytes(pin),
            now=now,
        ):
            raise _deny()
        return payload, issued, expires
    except (KeyError, TypeError, RecursionError, UnicodeError):
        raise _deny() from None


def install_worker_authority_candidate(
    *,
    project: str,
    purpose: Literal['review', 'measurement'],
    name: str,
    content: bytes,
    review_root: bytes,
    runtime_root: bytes,
    verify_current: Callable[[], datetime],
) -> bool:
    """Deploy one signed candidate from the independent, root-only controller.

    The controller's authenticated policy and currentness callback are mandatory.
    No arbitrary destination, signer, root installation or runtime activation.
    Preserve a prior authentic expired file; never overwrite live or invalid proof.
    """
    fd = _open_writer(project)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        pin = review_root if purpose == 'review' else runtime_root

        def context() -> datetime:
            if not _writer_mount(project):
                raise _deny()
            current = os.stat(_DESTINATION, follow_symlinks=False)
            opened = os.fstat(fd)
            if (current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino):
                raise _deny()
            _pin_readback(fd, review_root, runtime_root)
            return verify_current()

        now = context()
        payload, issued, _ = _candidate_payload(name, content, pin=pin, purpose=purpose, now=now)
        try:
            previous = _read_public_install_file(fd, name, 16384)
        except FileNotFoundError:
            previous = None
        if previous == content:
            _candidate_payload(name, content, pin=pin, purpose=purpose, now=context())
            return True

        def before_write() -> None:
            _candidate_payload(name, content, pin=pin, purpose=purpose, now=context())

        if previous is not None:
            old_issued = _time(json.loads(previous)['payload']['issued_at'])
            if old_issued is None or old_issued > now:
                raise _deny()
            old, _, old_expires = _candidate_payload(name, previous, pin=pin, purpose=purpose, now=old_issued)
            actor_field = 'reviewer_id' if purpose == 'review' else 'measurer_id'
            if (
                old_expires > now
                or issued < old_expires
                or old['selector'] != payload['selector']
                or old['target_authority_ref'] != payload['target_authority_ref']
                or old[actor_field] != payload[actor_field]
            ):
                raise _deny()

            def verify_previous() -> None:
                before_write()
                if _read_public_install_file(fd, name, 16384) != previous:
                    raise _deny()

            archive = '.expired-' + name + '-' + sha256(previous).hexdigest()
            if _write_once_public_receipt(fd, archive, previous, verify_previous) != previous:
                raise _deny()
            os.fsync(fd)

        staging = '.worker-authority-' + secrets.token_hex(16)
        output = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400, dir_fd=fd)
        installed = False
        try:
            with os.fdopen(output, 'wb') as stream:
                stream.write(content)
                stream.flush()
                os.fchmod(stream.fileno(), 0o444)
                os.fsync(stream.fileno())
            before_write()
            if previous is None:
                os.link(staging, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
            else:
                verify_previous()
                if _read_public_install_file(fd, archive, 16384) != previous:
                    raise _deny()
                os.replace(staging, name, src_dir_fd=fd, dst_dir_fd=fd)
            installed = True
            os.fsync(fd)
            if _read_public_install_file(fd, name, 16384) != content:
                raise _deny()
            before_write()
            return True
        except (OSError, ValueError, RuntimeError, TypeError, KeyError):
            # Revoke only this invocation's exact newly installed candidate if
            # final currentness failed, without touching other or expired evidence.
            if installed and _read_public_install_file(fd, name, 16384) == content:
                os.unlink(name, dir_fd=fd)
                os.fsync(fd)
            raise
        finally:
            try:
                os.unlink(staging, dir_fd=fd)
            except FileNotFoundError:
                pass
    finally:
        os.close(fd)
