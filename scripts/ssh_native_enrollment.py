"""Signed exact-candidate SSH intake for the private native installer job."""

from __future__ import annotations

import base64
import hmac
import json
import os
import re
import stat
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from app.bootstrap import ssh_credential_enrollment as enrollment
from app.bootstrap import ssh_task_issuer as issuance
from app.common.credential_version_proof import canonical_statement
from app.common.secret_provider_contracts import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, KV2TransportPolicy
from app.integrations.secrets_management.secrets_pki.providers.ssh_credential_material import SCHEMA as KEY_SCHEMA

SCHEMA = 'kaori.ssh.native_enrollment.admission.v1'
LOCAL_SCHEMA = 'kaori.ssh.devcontainer_enrollment.admission.v1'
CUSTODY_PURPOSE = b'kaori.ssh.native_enrollment.custodian.v1\n'
_MAX_ADMISSION = 16384
_BASE = Path('/run/kaori/ssh-enrollment')


@dataclass(frozen=True, slots=True)
class Admission:
    scope: enrollment.SSHEnrollmentScope
    mode: str
    username: str
    fingerprint: str


def _deny() -> SecretProviderError:
    return SecretProviderError('Native SSH installer intake denied; reconcile pending evidence before retry.')


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for name, value in pairs:
        if name in result:
            raise _deny()
        result[name] = value
    return result


def public_key_sha256(key: Ed25519PublicKey) -> str:
    return sha256(key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).hexdigest()


def parse_admission(
    raw: bytes,
    public_key: bytes,
    *,
    target: str,
    source: str,
    image: str,
    cluster: str,
    now: datetime,
    local: bool = False,
) -> Admission:
    try:
        if not 0 < len(raw) <= _MAX_ADMISSION or not raw.isascii():
            raise _deny()
        packet = json.loads(raw, object_pairs_hook=_unique)
        if not isinstance(packet, dict) or set(packet) != {'admission', 'signature'}:
            raise _deny()
        payload = base64.b64decode(packet['admission'], validate=True)
        signature = base64.b64decode(packet['signature'], validate=True)
        key = serialization.load_pem_public_key(public_key)
        if not isinstance(key, Ed25519PublicKey):
            raise _deny()
        key.verify(signature, payload)
        return qualify_admission_statement(
            payload, target=target, source=source, image=image, cluster=cluster, now=now, local=local
        )
    except Exception:
        raise _deny() from None


def qualify_admission_statement(
    payload: bytes, *, target: str, source: str, image: str, cluster: str, now: datetime, local: bool = False
) -> Admission:
    """Validate statement fields only. This does NOT verify or grant approval."""
    target_pattern = r'kaori-dev-fresh-[a-z0-9][a-z0-9-]{0,23}' if local else r'kaori-app-uat-[a-z0-9]+(?:-[a-z0-9]+)*'
    image_pattern = r'sha256:[a-f0-9]{64}' if local else r'ghcr\.io/oxy7o/kaori@sha256:[a-f0-9]{64}'
    try:
        if not isinstance(payload, bytes) or not 0 < len(payload) <= _MAX_ADMISSION or not payload.isascii():
            raise _deny()
        values = json.loads(payload, object_pairs_hook=_unique)
        if (
            not isinstance(values, dict)
            or set(values)
            != {
                'schema',
                'target',
                'source',
                'image',
                'cluster',
                'record',
                'mode',
                'username',
                'public_key_sha256',
                'requester',
                'checker',
                'issued_at',
                'expires_at',
            }
            or not all(isinstance(value, str) for value in values.values())
            or values['schema'] != (LOCAL_SCHEMA if local else SCHEMA)
            or re.fullmatch(target_pattern, target) is None
            or re.fullmatch(r'[a-f0-9]{40}', source) is None
            or re.fullmatch(image_pattern, image) is None
            or tuple(values[field] for field in ('target', 'source', 'image', 'cluster'))
            != (target, source, image, cluster)
            or values['mode'] not in ('create', 'verify')
            or re.fullmatch(r'[a-z_][a-z0-9_-]{0,30}', values['username']) is None
            or values['username'] == 'root'
            or re.fullmatch(r'[a-f0-9]{64}', values['public_key_sha256']) is None
            or any(re.fullmatch(r'[a-z0-9][a-z0-9_.-]{0,63}', values[p]) is None for p in ('requester', 'checker'))
            or values['requester'] == values['checker']
        ):
            raise _deny()
        opened = datetime.fromisoformat(values['issued_at'])
        deadline = datetime.fromisoformat(values['expires_at'])
        if any(
            value.utcoffset() != timedelta(0) for value in (now, opened, deadline)
        ) or not opened <= now < deadline <= opened + timedelta(minutes=5):
            raise _deny()
        scope = enrollment.SSHEnrollmentScope(cluster, values['record'], deadline)
        enrollment.enrollment_policies(scope)
        return Admission(scope, values['mode'], values['username'], values['public_key_sha256'])
    except Exception:
        raise _deny() from None


def parse_dual_approval(
    raw: bytes,
    custodian_pin: bytes,
    reviewer_pin: bytes,
    *,
    target: str,
    source: str,
    image: str,
    cluster: str,
    now: datetime,
    local: bool = False,
) -> Admission:
    """The installer requires separate, pinned custody and review signatures."""
    try:
        if not 0 < len(raw) <= _MAX_ADMISSION or not raw.isascii():
            raise _deny()
        envelope = json.loads(raw, object_pairs_hook=_unique)
        if not isinstance(envelope, dict) or set(envelope) != {'admission', 'signature', 'custodian_signature'}:
            raise _deny()
        payload = base64.b64decode(envelope['admission'], validate=True)
        owner_signature = base64.b64decode(envelope.pop('custodian_signature'), validate=True)
        owner, reviewer = (serialization.load_pem_public_key(pin) for pin in (custodian_pin, reviewer_pin))
        if (
            not isinstance(owner, Ed25519PublicKey)
            or not isinstance(reviewer, Ed25519PublicKey)
            or hmac.compare_digest(public_key_sha256(owner), public_key_sha256(reviewer))
            or len(owner_signature) != 64
        ):
            raise _deny()
        owner.verify(owner_signature, CUSTODY_PURPOSE + payload)
        admitted = parse_admission(
            canonical_statement(envelope),
            reviewer_pin,
            target=target,
            source=source,
            image=image,
            cluster=cluster,
            now=now,
            local=local,
        )
        if any(hmac.compare_digest(admitted.fingerprint, public_key_sha256(key)) for key in (owner, reviewer)):
            raise _deny()
        return admitted
    except Exception:
        raise _deny() from None


def read_private_file(path: Path, max_size: int, *, read_only: bool = False) -> bytes:
    """Read one fixed installer bind, rejecting links, devices and foreign ownership."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            before = os.fstat(fd)
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_uid != os.geteuid()
                or before.st_nlink != 1
                or stat.S_IMODE(before.st_mode) != 0o600
                or (read_only and not os.fstatvfs(fd).f_flag & os.ST_RDONLY)
                or not 0 < before.st_size <= max_size
            ):
                raise _deny()
            raw = stream.read(max_size + 1)
            after = os.fstat(fd)
            if len(raw) != before.st_size or (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_size,
                after.st_mtime_ns,
                after.st_ctime_ns,
            ):
                raise _deny()
            return raw
    except (OSError, ValueError):
        raise _deny() from None


def matching_credential(admission: Admission, raw: bytes) -> dict[str, str]:
    try:
        private = serialization.load_ssh_private_key(raw, password=None)
        if not isinstance(private, Ed25519PrivateKey) or not hmac.compare_digest(
            public_key_sha256(private.public_key()), admission.fingerprint
        ):
            raise _deny()
        return {'schema': KEY_SCHEMA, 'username': admission.username, 'private_key': raw.decode('ascii')}
    except Exception:
        raise _deny() from None


@dataclass(frozen=True, slots=True)
class SSHRecoveryIntake:
    target: str
    source: str
    image: str
    cluster: str
    digest: str
    local: bool = False

    def validate(self) -> Admission:
        approval, actual = read_bound_intake(self.target, self.source, self.image, self.cluster, local=self.local)
        if re.fullmatch(r'[a-f0-9]{64}', self.digest) is None or not hmac.compare_digest(self.digest, actual):
            raise _deny()
        return approval

    def enroll(self, transport: KV2HTTPTransport, temporary_root: str) -> enrollment.SSHEnrollmentReceipt:
        approval = self.validate()
        return issuance.bootstrap_ssh_issuer(
            approval.scope,
            transport=transport,
            bootstrap_root=temporary_root,
            authority_current=lambda: self.validate() == approval,
            run=lambda writer, verifier: run_approved_enrollment(
                approval,
                transport=transport,
                writer=writer,
                verifier=verifier,
                current=lambda: self.validate() == approval,
                read_only=self.local,
            ),
        )

    def write_recovery_readback(self, receipt: enrollment.SSHEnrollmentReceipt) -> None:
        text = format_readback(self.validate(), receipt)
        fd = os.open(_BASE / 'recovery-readback', os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        with os.fdopen(fd, 'wb') as stream:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_size != 0
            ):
                raise _deny()
            stream.write((text + '\n').encode('ascii'))
            stream.flush()
            os.fsync(fd)


def format_readback(approval: Admission, result: enrollment.SSHEnrollmentReceipt) -> str:
    if result.record_id != approval.scope.record_id or result.version != 1 or result.execution_authorized:
        raise _deny()
    stamp = result.created_at.isoformat(timespec='microseconds').replace('+00:00', 'Z')
    return f'NATIVE_SSH_READBACK=PASS version=1 tokens=retired issuer=retired execution=denied created_at={stamp}'


def read_bound_intake(
    target: str, source: str, image: str, cluster: str, *, local: bool = False
) -> tuple[Admission, str]:
    packet = read_private_file(_BASE / 'admission.json', _MAX_ADMISSION, read_only=local)
    reviewer = read_private_file(_BASE / 'reviewer.pub', 4096, read_only=local)
    custodian = read_private_file(_BASE / 'custodian.pub', 4096, read_only=local)
    return (
        parse_dual_approval(
            packet,
            custodian,
            reviewer,
            target=target,
            source=source,
            image=image,
            cluster=cluster,
            now=datetime.now(UTC),
            local=local,
        ),
        sha256(packet).hexdigest(),
    )


def run_approved_enrollment(
    approval: Admission,
    *,
    transport: KV2HTTPTransport,
    writer: str,
    verifier: str,
    current: Callable[[], bool],
    read_only: bool = False,
) -> enrollment.SSHEnrollmentReceipt:
    return enrollment.enroll_ssh_credential(
        approval.scope,
        writer_token=writer,
        verifier_token=verifier,
        load_payload=lambda: matching_credential(
            approval, read_private_file(_BASE / 'credential', 16384, read_only=read_only)
        ),
        authority_current=current,
        verify_existing=approval.mode == 'verify',
        transport=transport,
    )


def _installer_operator() -> bool:
    return os.geteuid() == 0


def check_local(target: str, source: str, image: str, cluster: str) -> None:
    if (
        os.geteuid() != 1000
        or os.getenv('KAORI_LOCAL_SSH_APPROVAL_CHECK') != '1'
        or os.getenv('KAORI_LOCAL_RECOVERY_TARGET') != target
        or os.getenv('KAORI_SERVER_NATIVE_TARGET')
    ):
        raise _deny()
    approval, digest = read_bound_intake(target, source, image, cluster, local=True)
    print(f'{approval.scope.record_id} {digest} {approval.mode}')


def main() -> None:
    try:
        if len(sys.argv) == 6 and sys.argv[1] == 'check-local':
            check_local(*sys.argv[2:])
            return
        if len(sys.argv) not in (6, 7) or os.getenv('APP_ENV') != 'production':
            raise _deny()
        action, target, source, image, cluster = sys.argv[1:6]
        local = action == 'enroll-local'
        if local:
            # This is a dedicated installer job, not a web/application role.
            if (
                len(sys.argv) != 7
                or os.geteuid() != 1000
                or re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', target) is None
                or os.getenv('KAORI_LOCAL_SSH_ENROLLMENT') != '1'
                or os.getenv('KAORI_LOCAL_RECOVERY_TARGET') != target
                or os.getenv('KAORI_SERVER_NATIVE_TARGET')
                or os.getenv('KAORI_LOCAL_SSH_APPROVAL_CHECK')
            ):
                raise _deny()
        elif (
            (action, len(sys.argv)) not in (('check', 6), ('enroll', 7))
            or not _installer_operator()
            or os.getenv('KAORI_SERVER_NATIVE_TARGET') != target
        ):
            raise _deny()

        review, digest = read_bound_intake(target, source, image, cluster, local=local)
        if action == 'check':
            print(f'{review.scope.record_id} {digest} {review.mode}')
            return
        if not hmac.compare_digest(digest, sys.argv[6]):
            raise _deny()
        issuer_token = read_private_file(_BASE / 'issuer-token', 4097, read_only=local).decode('ascii').removesuffix('\n')
        transport = KV2HTTPTransport(
            endpoint=enrollment.native.ENDPOINT,
            policy=KV2TransportPolicy(
                provider_label='OpenBao',
                allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS',
                ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE',
            ),
        )

        def current() -> bool:
            return read_bound_intake(target, source, image, cluster, local=local) == (review, digest)

        def enroll(writer: str, verifier: str) -> enrollment.SSHEnrollmentReceipt:
            return run_approved_enrollment(
                review,
                transport=transport,
                writer=writer,
                verifier=verifier,
                current=current,
                read_only=local,
            )

        result = issuance.with_issued_task_tokens(
            review.scope,
            transport=transport,
            issuer_token=issuer_token,
            authority_current=current,
            run=enroll,
        )
        print(format_readback(review, result))
    except Exception:
        raise SystemExit(str(_deny())) from None


if __name__ == '__main__':
    main()
