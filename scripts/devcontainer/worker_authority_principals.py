"""Protected deployment appointment and role-bound proof contract (#6460).

Only the installation operator may establish the create-only registration in
its private state. No app user, worker, self-asserted role ID or receipt can
appoint a deployment principal. These identities authenticate evidence, not
infrastructure execution or arbitrary signing. Native custody remains distinct.
"""

from __future__ import annotations

import json
import os
import re
import stat
from collections.abc import Callable
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Literal
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement, verify_statement
from scripts.devcontainer.portable_docker import PROJECT
from scripts.devcontainer.worker_authority_controller import AuthorityPolicy
from scripts.devcontainer.worker_authority_observation import (
    ObservedDeploymentWorker,
    ObservedWorkerAndEE,
    VerifiedRegistryWorker,
)

Role = Literal['reviewer', 'observer', 'provenance']
_OPERATIONS = {
    'reviewer': frozenset(
        {
            'read-ledger',
            'read-broker-install',
            'read-decisions',
            'read-combined-request',
            'authorize-combined-admission',
            'read-combined-attempt',
            'authorize-statement',
            'authorize-delivery',
            'read-result-key',
            'authorize-result-key',
            'authorize-combined-result-key',
            'confirm-combined-attempt-current',
            'confirm-combined-decision-current',
            'confirm-combined-publication-current',
            'authorize-combined-start-owner',
            'read-combined-start-owner',
            'review-combined-replacement',
            'authorize-combined-replacement-owner',
            'read-combined-replacement-owner',
            'authorize-combined-material-owner',
            'read-combined-material-owner',
            'authorize-combined-result-owner',
            'read-combined-result-owner',
            'deliver-result-key',
            'confirm-result-start',
            'confirm-result-context',
            'confirm-result-failure',
            'authorize-material-read',
            'authorize-result-transaction',
        }
    ),
    'observer': frozenset({'observe-worker', 'observe-worker-ee', 'observe-result-cessation', 'observe-result-launch'}),
    'provenance': frozenset({'verify-registry'}),
}
_HEX = re.compile(r'[0-9a-f]{64}')
_SHA = re.compile(r'[0-9a-f]{40}')
_MAX = 4096
_VALIDITY = timedelta(seconds=60)
_PRIVATE_REGISTRATION = Path('/run/kaori/worker-deployment-principals/appointment.json')


@dataclass(frozen=True, slots=True, repr=False)
class PrincipalAppointment:
    project: str
    cluster: str
    connection_id: int
    source_revision: str
    reviewer_key: bytes
    observer_key: bytes
    provenance_key: bytes
    review_identity_ref: str
    measurement_identity_ref: str
    review_root: bytes
    runtime_root: bytes


def _deny() -> ValueError:
    return ValueError('Independent deployment principal appointment is unqualified.')


def _utc(t: object) -> bool:
    return type(t) is datetime and t.utcoffset() == timedelta(0)


def _hex(x: object) -> bool:
    return type(x) is str and _HEX.fullmatch(x) is not None


def _validate(p: PrincipalAppointment) -> None:
    if (
        type(p) is not PrincipalAppointment
        or type(p.project) is not str
        or PROJECT.fullmatch(p.project) is None
        or type(p.cluster) is not str
        or str(UUID(p.cluster)) != p.cluster
        or type(p.connection_id) is not int
        or p.connection_id <= 0
        or type(p.source_revision) is not str
        or _SHA.fullmatch(p.source_revision) is None
        or not all(
            type(k) is bytes and len(k) == 32
            for k in (p.reviewer_key, p.observer_key, p.provenance_key, p.review_root, p.runtime_root)
        )
        or len({p.reviewer_key, p.observer_key, p.provenance_key, p.review_root, p.runtime_root}) != 5
        or not _hex(p.review_identity_ref)
        or not _hex(p.measurement_identity_ref)
        or p.review_identity_ref == p.measurement_identity_ref
    ):
        raise _deny()


def _encode(p: PrincipalAppointment) -> bytes:
    _validate(p)
    return canonical_statement(
        {
            'schema': 'kaori.automation.deployment_principals.v1',
            **{
                f.name: (v.hex() if type(v) is bytes else v) for f in fields(p) if (v := getattr(p, f.name)) is not None
            },
        }
    )


def appointment_fingerprint(p: PrincipalAppointment) -> str:
    return sha256(_encode(p)).hexdigest()


def parse_appointment(raw: bytes) -> PrincipalAppointment:
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= _MAX:
            raise _deny()
        obj = json.loads(raw)
        if type(obj) is not dict or obj.pop('schema', None) != 'kaori.automation.deployment_principals.v1':
            raise _deny()
        if set(obj) != {f.name for f in fields(PrincipalAppointment)}:
            raise _deny()
        for name in ('reviewer_key', 'observer_key', 'provenance_key', 'review_root', 'runtime_root'):
            if not _hex(obj[name]):
                raise _deny()
            obj[name] = bytes.fromhex(obj[name])
        p = PrincipalAppointment(**obj)
        if _encode(p) != raw:
            raise _deny()
        return p
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError, AttributeError):
        raise _deny() from None


def _principal_id(project: str, name: str, identity: bytes) -> int:
    # Stable, domain-separated external principal namespace, above the
    # application's signed-32-bit User PK domain; not an assigned User ID.
    raw = sha256(
        b'kaori.deployment.principal.v1\0' + project.encode('ascii') + b'\0' + name.encode('ascii') + b'\0' + identity
    ).digest()
    return (1 << 62) | (int.from_bytes(raw[:8], 'big') & ((1 << 62) - 1))


def authority_policy(p: PrincipalAppointment) -> AuthorityPolicy:
    _validate(p)
    custody = bytes.fromhex(p.review_identity_ref + p.measurement_identity_ref)
    ids = tuple(
        _principal_id(p.project, r, v)
        for r, v in (
            ('reviewer', p.reviewer_key),
            ('observer', p.observer_key),
            ('provenance', p.provenance_key),
            ('custodian', custody),
        )
    )
    if len(set(ids)) != 4:
        raise _deny()
    return AuthorityPolicy(p.project, ids[0], ids[1], ids[2], ids[3], p.review_root, p.runtime_root)


def _native(p: PrincipalAppointment) -> tuple[str, str, bytes, bytes]:
    return p.review_identity_ref, p.measurement_identity_ref, p.review_root, p.runtime_root


def register_appointment(
    path: Path, p: PrincipalAppointment, *, verified_native: tuple[str, str, bytes, bytes], approved_fingerprint: str
) -> None:
    """Create only after authenticated operator's exact deployment approval.

    The installer owns the exclusive lifecycle locks, actual verified native
    readback, protected directory, explicit approval and identity possession.
    This low-level writer does not obtain permission from a supplied hash.
    """
    body = _encode(p)
    if verified_native != _native(p) or approved_fingerprint != sha256(body).hexdigest():
        raise _deny()
    parent = path.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.geteuid() or parent.st_mode & 0o077:
        raise _deny()
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as f:
        f.write(body)
        f.flush()
        os.fsync(f.fileno())


def read_protected_appointment(
    *,
    project: str,
    cluster: str,
    connection_id: int,
    verified_native: tuple[str, str, bytes, bytes],
    writer: bool = False,
) -> PrincipalAppointment:
    """Read only the installer-mounted private registration, never a wire key."""
    if writer and os.geteuid() != 0:
        raise _deny()
    owner = 1000 if writer else os.geteuid()
    path = _PRIVATE_REGISTRATION
    parent = path.parent.lstat()
    if (
        not stat.S_ISDIR(parent.st_mode)
        or parent.st_uid != owner
        or parent.st_mode & 0o077
        or not os.statvfs(path.parent).f_flag & os.ST_RDONLY
    ):
        raise _deny()
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as f:
        original = os.fstat(f.fileno())
        if (
            not stat.S_ISREG(original.st_mode)
            or original.st_uid != owner
            or original.st_nlink != 1
            or not os.fstatvfs(f.fileno()).f_flag & os.ST_RDONLY
            or stat.S_IMODE(original.st_mode) != 0o600
            or not 0 < original.st_size <= _MAX
        ):
            raise _deny()
        raw = f.read(_MAX + 1)
        if len(raw) != original.st_size or os.fstat(f.fileno()) != original:
            raise _deny()
    p = parse_appointment(raw)
    if (p.project, p.cluster, p.connection_id) != (project, cluster, connection_id) or _native(p) != verified_native:
        raise _deny()
    return p


def role_statement(
    p: PrincipalAppointment,
    *,
    role: Role,
    operation: str,
    content_ref: str,
    nonce: str,
    issued_at: datetime,
    expires_at: datetime,
) -> bytes:
    if (
        role not in _OPERATIONS
        or operation not in _OPERATIONS[role]
        or not _hex(content_ref)
        or not _hex(nonce)
        or not _utc(issued_at)
        or not _utc(expires_at)
        or not issued_at < expires_at <= issued_at + _VALIDITY
    ):
        raise _deny()
    policy = authority_policy(p)
    principal = {
        'reviewer': policy.reviewer_id,
        'observer': policy.observer_id,
        'provenance': policy.provenance_verifier_id,
    }[role]
    return canonical_statement(
        {
            'schema': 'kaori.automation.deployment_role_proof.v1',
            'appointment_fingerprint': appointment_fingerprint(p),
            'project': p.project,
            'connection_id': p.connection_id,
            'principal_id': principal,
            'role': role,
            'operation': operation,
            'content_ref': content_ref,
            'nonce': nonce,
            'issued_at': issued_at.isoformat(),
            'expires_at': expires_at.isoformat(),
        }
    )


def verify_role_proof(
    p: PrincipalAppointment,
    statement: bytes,
    signature: bytes,
    *,
    role: Role,
    operation: str,
    content_ref: str,
    nonce: str,
    now: datetime,
) -> bool:
    try:
        if (
            type(statement) is not bytes
            or not 0 < len(statement) <= _MAX
            or type(signature) is not bytes
            or len(signature) != 64
            or not _utc(now)
        ):
            return False
        obj = json.loads(statement)
        issued = datetime.fromisoformat(obj['issued_at'])
        expiry = datetime.fromisoformat(obj['expires_at'])
        expected = role_statement(
            p, role=role, operation=operation, content_ref=content_ref, nonce=nonce, issued_at=issued, expires_at=expiry
        )
        keys = {'reviewer': p.reviewer_key, 'observer': p.observer_key, 'provenance': p.provenance_key}
        return (
            statement == expected
            and issued <= now < expiry
            and verify_statement(
                statement,
                issued_at=issued,
                expires_at=expiry,
                signature=signature,
                verification_key=Ed25519PublicKey.from_public_bytes(keys[role]),
                now=now,
            )
        )
    except (ValueError, TypeError, KeyError, AttributeError, UnicodeError, RecursionError):
        return False


@dataclass(frozen=True, slots=True, repr=False)
class RoleProof:
    statement: bytes
    signature: bytes
    nonce: str


def _evidence_json(value: object):
    if type(value) is datetime and _utc(value):
        return value.isoformat()
    raise TypeError('Noncanonical deployment evidence value.')


def _evidence_ref(value: dict) -> str:
    raw = json.dumps(
        value, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False, default=_evidence_json
    ).encode('ascii')
    if not 0 < len(raw) <= 262144:
        raise _deny()
    return sha256(raw).hexdigest()


def observer_content_ref(selector: dict[str, object], value: ObservedDeploymentWorker | ObservedWorkerAndEE) -> str:
    if type(value) not in (ObservedDeploymentWorker, ObservedWorkerAndEE) or type(selector) is not dict:
        raise _deny()
    return _evidence_ref(
        {
            'schema': 'kaori.automation.deployment_observer_content.v1',
            'selector': selector,
            'observation': asdict(value),
        }
    )


def registry_content_ref(value: VerifiedRegistryWorker) -> str:
    if type(value) is not VerifiedRegistryWorker:
        raise _deny()
    return _evidence_ref({'schema': 'kaori.automation.deployment_registry_content.v1', 'proof': asdict(value)})


@dataclass(frozen=True, slots=True, repr=False)
class AuthenticatedEvidencePorts:
    observer: Callable[[AuthorityPolicy, dict[str, object], ObservedDeploymentWorker | ObservedWorkerAndEE], bool]
    provenance: Callable[[AuthorityPolicy, VerifiedRegistryWorker], bool]


def authenticated_evidence_ports(
    p: PrincipalAppointment,
    *,
    observer_proof: RoleProof,
    observer_nonce: str,
    registry_proofs: tuple[RoleProof, ...],
    registry_nonces: tuple[str, ...],
    clock: Callable[[], datetime],
) -> AuthenticatedEvidencePorts:
    """Use independently issued controller challenges and appointed evidence keys.

    Registry proofs may cover the running worker and separately selected EE.
    No socket, key material, signer, runtime admission or arbitrary endpoint.
    """
    policy = authority_policy(p)
    if (
        type(observer_proof) is not RoleProof
        or type(registry_proofs) is not tuple
        or len(registry_proofs) not in (1, 2)
        or len(registry_proofs) != len(registry_nonces)
        or any(type(q) is not RoleProof for q in registry_proofs)
        or not all(_hex(n) for n in (observer_nonce, *registry_nonces))
        or len(set((observer_nonce, *registry_nonces))) != 1 + len(registry_nonces)
    ):
        raise _deny()

    def observer(current, selector, value):
        try:
            if current != policy or selector.get('connection_id') != p.connection_id:
                return False
            operation = 'observe-worker-ee' if type(value) is ObservedWorkerAndEE else 'observe-worker'
            return observer_proof.nonce == observer_nonce and verify_role_proof(
                p,
                observer_proof.statement,
                observer_proof.signature,
                role='observer',
                operation=operation,
                content_ref=observer_content_ref(selector, value),
                nonce=observer_nonce,
                now=clock(),
            )
        except (ValueError, TypeError, AttributeError, KeyError):
            return False

    def provenance(current, value):
        try:
            if current != policy:
                return False
            ref = registry_content_ref(value)
            return (
                sum(
                    q.nonce == n
                    and verify_role_proof(
                        p,
                        q.statement,
                        q.signature,
                        role='provenance',
                        operation='verify-registry',
                        content_ref=ref,
                        nonce=n,
                        now=clock(),
                    )
                    for q, n in zip(registry_proofs, registry_nonces, strict=True)
                )
                == 1
            )
        except (ValueError, TypeError, AttributeError, KeyError):
            return False

    return AuthenticatedEvidencePorts(observer, provenance)
