"""Verify the deployment's assignment of two independent portable SSH signers."""

from __future__ import annotations

import base64
import hmac
import json
import os
import re
import stat
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement
from app.common.secret_provider_contracts import SecretProviderError
from scripts.ssh_enrollment_approval import ApprovalTrust
from scripts.ssh_native_enrollment import _unique, parse_dual_approval, read_private_file

SCHEMA = 'kaori.dev.portable_ssh_authority.v1'
PURPOSE = b'kaori.dev.portable_ssh_authority.v1\n'
_BASE = Path('/run/kaori/ssh-authority')


def _deny() -> SecretProviderError:
    return SecretProviderError('Portable SSH signer assignment is not qualified.')


def _raw_pem(pin: bytes) -> bytes:
    key = serialization.load_pem_public_key(pin)
    if not isinstance(key, Ed25519PublicKey):
        raise _deny()
    return key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def verify_authority(
    envelope: bytes, *, target: str, cluster: str, now: datetime,
    root_pin: bytes, custodian_pin: bytes, reviewer_pin: bytes,
) -> ApprovalTrust:
    """Verify assignment only; never approve, sign, or issue permissions."""
    try:
        if (
            not 0 < len(envelope) <= 8192
            or not re.fullmatch(rb'[a-f0-9]{64}\n?', root_pin)
            or not re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', target)
            or not re.fullmatch(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', cluster)
        ):
            raise _deny()
        root = bytes.fromhex(root_pin.decode('ascii').strip())
        packet = json.loads(envelope, object_pairs_hook=_unique)
        if not isinstance(packet, dict) or set(packet) != {'authority', 'signature'}:
            raise _deny()
        payload = base64.b64decode(packet['authority'], validate=True)
        signature = base64.b64decode(packet['signature'], validate=True)
        Ed25519PublicKey.from_public_bytes(root).verify(signature, PURPOSE + payload)
        entry = json.loads(payload, object_pairs_hook=_unique)
        if (
            not isinstance(entry, dict)
            or set(entry) != {'schema', 'target', 'cluster', 'requester', 'checker',
                              'custodian_pin', 'reviewer_pin', 'valid_until'}
            or not all(isinstance(value, str) for value in entry.values())
            or payload != canonical_statement(entry)
            or (entry['schema'], entry['target'], entry['cluster']) != (SCHEMA, target, cluster)
            or entry['checker'] != 'super' or entry['requester'] == entry['checker']
            or not re.fullmatch(r'[a-z0-9][a-z0-9_.-]{0,63}', entry['requester'])
        ):
            raise _deny()
        deadline = datetime.fromisoformat(entry['valid_until'])
        if now.utcoffset() != timedelta(0) or deadline.utcoffset() != timedelta(0) or now >= deadline:
            raise _deny()
        actual = _raw_pem(custodian_pin), _raw_pem(reviewer_pin)
        expected = _raw_pem(entry['custodian_pin'].encode()), _raw_pem(entry['reviewer_pin'].encode())
        if len({root, *actual}) != 3 or not all(
            hmac.compare_digest(a, b) for a, b in zip(actual, expected, strict=True)
        ):
            raise _deny()
        return ApprovalTrust(entry['requester'], entry['checker'], custodian_pin, reviewer_pin)
    except Exception:
        raise _deny() from None


def rebind_authority_payload(
    envelope: bytes, *, target: str, cluster: str, now: datetime,
    root_pin: bytes, custodian_pin: bytes, reviewer_pin: bytes,
) -> bytes:
    """Rebind only the old verified assignment to the same target's current native cluster."""
    try:
        packet = json.loads(envelope, object_pairs_hook=_unique)
        old = json.loads(base64.b64decode(packet['authority'], validate=True), object_pairs_hook=_unique)
        old_cluster = old['cluster']
        if not re.fullmatch(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', cluster) or old_cluster == cluster:
            raise _deny()
        verify_authority(
            envelope, target=target, cluster=old_cluster, now=now,
            root_pin=root_pin, custodian_pin=custodian_pin, reviewer_pin=reviewer_pin,
        )
        return canonical_statement({**old, 'cluster': cluster})
    except Exception:
        raise _deny() from None


def _read_public(name: str, limit: int) -> bytes:
    fd = os.open(_BASE / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= limit
            or not os.fstatvfs(stream.fileno()).f_flag & os.ST_RDONLY
        ):
            raise _deny()
        value = stream.read(limit + 1)
    if not 0 < len(value) <= limit:
        raise _deny()
    return value



def stage_public_files(envelope: bytes, owner: bytes, checker: bytes, directory: Path) -> None:
    """Idempotent public installation; never replace an assigned signer."""
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise _deny()
    for name, value in (('custodian.pub', owner), ('reviewer.pub', checker), ('authority.json', envelope)):
        destination = directory / ('local-ssh-enrollment-' + name)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
        try:
            fd = os.open(destination, flags, 0o600)
        except FileExistsError:
            with os.fdopen(os.open(destination, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
                current = os.fstat(stream.fileno())
                if (
                    not stat.S_ISREG(current.st_mode) or current.st_uid != os.geteuid() or current.st_nlink != 1
                    or stat.S_IMODE(current.st_mode) != 0o600 or stream.read(len(value) + 1) != value
                ):
                    raise _deny() from None
        else:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(value)
                stream.flush()
                os.fsync(stream.fileno())


def _public_packet() -> tuple[bytes, bytes, bytes]:
    raw = sys.stdin.buffer.read(12289)
    if not 0 < len(raw) <= 12288:
        raise _deny()
    data = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(data, dict) or set(data) != {'authority', 'custodian', 'reviewer'}:
        raise _deny()
    return (base64.b64decode(data['authority'], validate=True),
            base64.b64decode(data['custodian'], validate=True),
            base64.b64decode(data['reviewer'], validate=True))


def prepare_rebind(target: str, cluster: str) -> None:
    manifest, owner, checker = _public_packet()
    sys.stdout.buffer.write(rebind_authority_payload(
        manifest, target=target, cluster=cluster, now=datetime.now(UTC),
        root_pin=_read_public('root.pub', 65), custodian_pin=owner, reviewer_pin=checker,
    ))


def stage(target: str, cluster: str) -> None:
    manifest, owner, checker = _public_packet()
    verify_authority(manifest, target=target, cluster=cluster, now=datetime.now(UTC),
                     root_pin=_read_public('root.pub', 65), custodian_pin=owner, reviewer_pin=checker)
    stage_public_files(manifest, owner, checker, Path('/stage'))
    print('PORTABLE_SSH_PUBLIC_AUTHORITY=STAGED')


def stage_packet(target: str, source: str, image: str, cluster: str) -> None:
    packet = sys.stdin.buffer.read(16385)
    if not 0 < len(packet) <= 16384:
        raise _deny()
    directory = Path('/stage')
    prefix = directory / 'local-ssh-enrollment-'
    owner = read_private_file(prefix.with_name(prefix.name + 'custodian.pub'), 1024)
    checker = read_private_file(prefix.with_name(prefix.name + 'reviewer.pub'), 1024)
    authority = verify_authority(
        read_private_file(prefix.with_name(prefix.name + 'authority.json'), 8192),
        target=target, cluster=cluster, now=datetime.now(UTC),
        root_pin=_read_public('root.pub', 65), custodian_pin=owner, reviewer_pin=checker,
    )
    approved = parse_dual_approval(packet, owner, checker, target=target, source=source, image=image,
                                   cluster=cluster, now=datetime.now(UTC), local=True)
    statement = json.loads(base64.b64decode(json.loads(packet)['admission'], validate=True))
    if approved.mode != 'create' or (statement['requester'], statement['checker']) != (
        authority.requester, authority.checker
    ):
        raise _deny()
    path = directory / 'local-ssh-enrollment-admission.json'
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(packet)
        stream.flush()
        os.fsync(stream.fileno())
    print('PORTABLE_SSH_ADMISSION=STAGED')

def main() -> None:
    if len(sys.argv) not in (3, 4, 6) or os.geteuid() != 1000:
        raise SystemExit(str(_deny()))
    try:
        if len(sys.argv) == 6 and sys.argv[1] == 'stage-packet':
            stage_packet(*sys.argv[2:])
            return
        if len(sys.argv) == 4:
            if sys.argv[1] == 'prepare-rebind':
                prepare_rebind(*sys.argv[2:])
                return
            if sys.argv[1] != 'stage':
                raise _deny()
            stage(*sys.argv[2:])
            return
        verify_authority(
            _read_public('authority.json', 8192), target=sys.argv[1], cluster=sys.argv[2], now=datetime.now(UTC),
            root_pin=_read_public('root.pub', 65), custodian_pin=_read_public('custodian.pub', 1024),
            reviewer_pin=_read_public('reviewer.pub', 1024),
        )
    except (OSError, ValueError, TypeError, SecretProviderError):
        raise SystemExit(str(_deny())) from None
    print('PORTABLE_SSH_SIGNER_AUTHORITY=PASS')


if __name__ == '__main__':
    main()
