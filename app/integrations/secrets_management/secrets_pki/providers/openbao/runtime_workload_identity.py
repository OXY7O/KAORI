"""Independently enrolled operator workload identity candidate (#5605).

Only a trusted isolated operator job may mount an operator signing identity.
OpenBao JWT auth remains authoritative for separately scoped reader and
operator candidates; no token files, ambient root or fallback to runtime
AppRole. Internal registration uses the native certificate Proxy instead.
"""

from __future__ import annotations

import base64
import json
import os
import re
import stat
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import (
    KV2HTTPTransport,
    KV2TransportPolicy,
    SecretProviderError,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import OpenBaoClient
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import (
    _POLICY as _INSPECTION_POLICY,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import (
    _authority as _inspect_token,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import (
    _printable,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_issuer_admission import (
    _ISSUER_POLICIES,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_issuer_admission import (
    _authority as _inspect_issuer_token,
)

_IDENTITY_DIR = Path('/run/kaori/runtime-issuer-identity')
_POLICIES = {
    **_ISSUER_POLICIES,
    'inspection': _INSPECTION_POLICY,
    **{f'{scope}-retirement': f'kaori-runtime-{scope}-retirement-candidate' for scope in _ISSUER_POLICIES},
}
CHECKPOINT_POLICY = 'kaori-startup-checkpoint-read'
CHECKPOINT_MOUNT = 'kaori-runtime-checkpoint-reader-jwt'
_CHECKPOINT_AUTHORITY = 'checkpoint-reader'
_REPORT_PUBLISHER_AUTHORITY = 'report-publisher'
_ARCHIVE_PUBLISHER_AUTHORITY = 'archive-publisher'
ARCHIVE_PUBLISHER_POLICY = 'kaori-archive-storage-publish-jwt'
ARCHIVE_PUBLISHER_FILE = '/run/kaori/archive-publication-identity/publisher.pem'
REPORT_PUBLISHER_POLICY = 'kaori-report-storage-publish-jwt'
REPORT_PUBLISHER_ROLE = 'publisher'
REPORT_PUBLISHER_FILE = '/run/kaori/report-publication-identity/publisher.pem'
_LDAP_PUBLISHER = re.compile(r'ldap-[1-9][0-9]{0,9}-publisher')
_READER_SCOPE = re.compile(r'(?:report|archive|ldap-[1-9][0-9]{0,9})')
_READER_AUTHORITY = re.compile(r'(?:report|archive|ldap-[1-9][0-9]{0,9})-reader-[a-f0-9]{32}')
TECHNICAL_WITNESS_CUSTODY_PURPOSES = (
    'technical-appointment',
    'technical-dns-policy',
    'technical-dns',
    'technical-network',
    'technical-privilege',
    'technical-clock',
)
_WORKER_CUSTODY_PURPOSES = ('review', 'measurement', 'admission', 'transition') + TECHNICAL_WITNESS_CUSTODY_PURPOSES
_WORKER_CUSTODY_AUTHORITY = re.compile(r'worker-[a-f0-9]{16}-(?:' + '|'.join(_WORKER_CUSTODY_PURPOSES) + r')-custodian')
_SSH_BROKER_AUTHORITY = re.compile(r'worker-[a-f0-9]{16}-ssh-broker-[a-f0-9]{32}')
_NATIVE_PROVIDER_METADATA_AUTHORITY = re.compile(
    r'native-provider-[a-f0-9]{16}-(?:dns|network|privilege|clock)-(?:metadata|signer)'
)
_MANAGED_SSH_AUTHORITY = re.compile(r'managed-ssh-(?:sign|inspect|metadata)-[a-f0-9]{64}')
_WORKER_CUSTODY_PROJECT = re.compile(r'kaori-dev-fresh-vscode-([a-f0-9]{16})')
_WORKER_CUSTODY_DIRECTORY = '/run/kaori/worker-authority-custody'
_TOKEN_TTL = 300
_ASSERTION_TTL = 60


@dataclass(frozen=True, slots=True)
class WorkloadEnrollment:
    mount: str
    role: str
    config: dict[str, object]
    role_config: dict[str, object]


def _deny() -> SecretProviderError:
    return SecretProviderError('Independent operator workload authentication is unqualified.')


def _identity(authority: str, cluster_id: str) -> tuple[str, str, str]:
    runtime = _READER_AUTHORITY.fullmatch(authority) is not None
    if (
        authority not in _POLICIES
        and authority not in (_CHECKPOINT_AUTHORITY, _REPORT_PUBLISHER_AUTHORITY, _ARCHIVE_PUBLISHER_AUTHORITY)
        and not runtime
        and _LDAP_PUBLISHER.fullmatch(authority) is None
        and _WORKER_CUSTODY_AUTHORITY.fullmatch(authority) is None
        and _SSH_BROKER_AUTHORITY.fullmatch(authority) is None
        and _MANAGED_SSH_AUTHORITY.fullmatch(authority) is None
        and _NATIVE_PROVIDER_METADATA_AUTHORITY.fullmatch(authority) is None
    ) or str(UUID(cluster_id)) != cluster_id:
        raise _deny()
    # Separate verification mount per authority. Multiple role keys under a
    # shared static-key mount could sign each other's subject claims.
    mount = f'kaori-runtime-{authority}-jwt'
    kind = 'runtime' if runtime else 'operator'
    issuer = f'urn:kaori:{kind}:{cluster_id}:{authority}'
    audience = f'urn:kaori:openbao:{cluster_id}:{authority}'
    return mount, issuer, audience


def _read_signing_key(authority: str) -> rsa.RSAPrivateKey:
    if authority not in _POLICIES:
        raise _deny()
    directory_fd = os.open(_IDENTITY_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory_fd)
        if (
            info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700
            or not os.fstatvfs(directory_fd).f_flag & os.ST_RDONLY
        ):
            raise _deny()
        fd = os.open(
            authority + '.pem',
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=directory_fd,
        )
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_nlink != 1
                or not 0 < info.st_size <= 8192
                or not os.fstatvfs(stream.fileno()).f_flag & os.ST_RDONLY
            ):
                raise _deny()
            raw = stream.read(8193)
        if len(raw) > 8192:
            raise _deny()
        key = serialization.load_pem_private_key(raw, password=None)
        if not isinstance(key, rsa.RSAPrivateKey) or key.key_size not in (3072, 4096):
            raise _deny()
        return key
    finally:
        os.close(directory_fd)


def _enrollment(
    *, authority: str, cluster_id: str, key: rsa.RSAPublicKey, role: str, policy: str
) -> WorkloadEnrollment:
    mount, issuer, audience = _identity(authority, cluster_id)
    public_pem = key.public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode('ascii')
    return WorkloadEnrollment(
        mount=mount,
        role=role,
        config={
            'jwt_validation_pubkeys': [public_pem],
            'jwt_supported_algs': ['RS256'],
            'bound_issuer': issuer,
        },
        role_config={
            'role_type': 'jwt',
            'user_claim': 'sub',
            'bound_subject': issuer,
            'bound_audiences': [audience],
            'bound_claims': {'kaori_cluster': cluster_id, 'kaori_authority': authority},
            'bound_claims_type': 'string',
            'expiration_leeway': -1,
            'not_before_leeway': -1,
            'clock_skew_leeway': -1,
            'token_policies': [policy],
            'token_no_default_policy': True,
            'token_type': 'batch',
            'token_ttl': _TOKEN_TTL,
            'token_max_ttl': _TOKEN_TTL,
            'token_period': 0,
            'token_num_uses': 0,
        },
    )


def candidate_workload_enrollment(*, authority: str, cluster_id: str) -> WorkloadEnrollment:
    """Return only the public operator contract; never install it."""
    try:
        return _enrollment(
            authority=authority,
            cluster_id=cluster_id,
            key=_read_signing_key(authority).public_key(),
            role='operator',
            policy=_POLICIES[authority],
        )
    except Exception:
        raise _deny() from None


def checkpoint_workload_enrollment(*, cluster_id: str, key: rsa.RSAPublicKey) -> WorkloadEnrollment:
    """Independent operator compare identity; not an issuer or application reader."""
    return _enrollment(
        authority=_CHECKPOINT_AUTHORITY, cluster_id=cluster_id, key=key, role='checkpoint', policy=CHECKPOINT_POLICY
    )


def acquire_checkpoint_token(transport: KV2HTTPTransport, *, cluster_id: str, key: rsa.RSAPrivateKey) -> str:
    try:
        return _runtime_login(
            transport,
            cluster_id=cluster_id,
            key=key,
            authority=_CHECKPOINT_AUTHORITY,
            role='checkpoint',
            policy=CHECKPOINT_POLICY,
        )
    except Exception:
        raise SecretProviderError('Native checkpoint workload authentication is unqualified.') from None


def reader_role(scope: str) -> str:
    if not _READER_SCOPE.fullmatch(scope):
        raise _deny()
    return f'kaori-{scope}-reader-jwt'


def reader_contract(scope: str) -> tuple[str, str, str]:
    """Only the existing optional credential scopes may be enrolled."""
    reader_role(scope)
    if scope in ('report', 'archive'):
        path = f'{scope}-storage/s3'
        policy = f'kaori-{scope}-storage-read'
    else:
        provider_id = scope.removeprefix('ldap-')
        if int(provider_id) > 2_147_483_647:
            raise _deny()
        path = f'identity-providers/ldap/{provider_id}'
        policy = f'kaori-identity-ldap-{provider_id}-read'
    return policy, 'kaori-config/data/' + path, 'kaori-config/metadata/' + path


def _reader_authority(scope: str, key: rsa.RSAPublicKey) -> str:
    reader_contract(scope)
    if key.key_size != 3072:
        raise _deny()
    public_der = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return f'{scope}-reader-{sha256(public_der).hexdigest()[:32]}'


def reader_workload_enrollment(*, scope: str, cluster_id: str, public_key: rsa.RSAPublicKey) -> WorkloadEnrollment:
    policy, _, _ = reader_contract(scope)
    return _enrollment(
        authority=_reader_authority(scope, public_key),
        cluster_id=cluster_id,
        key=public_key,
        role=reader_role(scope),
        policy=policy,
    )


def publisher_policy(scope: str) -> str:
    reader_contract(scope)
    if scope == 'report':
        return REPORT_PUBLISHER_POLICY
    if scope == 'archive':
        return ARCHIVE_PUBLISHER_POLICY
    return f'kaori-identity-{scope}-publish-jwt'


def storage_publisher_enrollment(*, scope: str, cluster_id: str, public_key: rsa.RSAPublicKey) -> WorkloadEnrollment:
    if public_key.key_size != 3072:
        raise _deny()
    policy = publisher_policy(scope)
    base = _enrollment(
        authority=f'{scope}-publisher', cluster_id=cluster_id, key=public_key, role=REPORT_PUBLISHER_ROLE, policy=policy
    )
    # Publication, unlike a reader, must confirm individual token revocation.
    return WorkloadEnrollment(
        base.mount,
        base.role,
        base.config,
        {
            **base.role_config,
            'token_type': 'service',
            'token_explicit_max_ttl': _TOKEN_TTL,
        },
    )


def report_publisher_enrollment(*, cluster_id: str, public_key: rsa.RSAPublicKey) -> WorkloadEnrollment:
    return storage_publisher_enrollment(scope='report', cluster_id=cluster_id, public_key=public_key)


def _protected_runtime_key(identity_file: str) -> rsa.RSAPrivateKey:
    if not os.path.isabs(identity_file):
        raise _deny()
    fd = os.open(identity_file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
            or not os.fstatvfs(stream.fileno()).f_flag & os.ST_RDONLY
            or not 0 < info.st_size <= 8192
        ):
            raise _deny()
        raw = stream.read(8193)
    if len(raw) > 8192:
        raise _deny()
    key = serialization.load_pem_private_key(raw, password=None)
    if not isinstance(key, rsa.RSAPrivateKey) or key.key_size != 3072:
        raise _deny()
    return key


def acquire_report_publisher_token(transport: KV2HTTPTransport, *, cluster_id: str) -> str:
    """Fixed operator-only protected identity; never a reader or root fallback."""
    try:
        return _runtime_login(
            transport,
            cluster_id=cluster_id,
            key=_protected_runtime_key(REPORT_PUBLISHER_FILE),
            authority=_REPORT_PUBLISHER_AUTHORITY,
            role=REPORT_PUBLISHER_ROLE,
            policy=REPORT_PUBLISHER_POLICY,
        )
    except Exception:
        raise SecretProviderError('Report publication workload authentication is unqualified.') from None


def acquire_archive_publisher_token(transport: KV2HTTPTransport, *, cluster_id: str) -> str:
    try:
        return _runtime_login(
            transport,
            cluster_id=cluster_id,
            key=_protected_runtime_key(ARCHIVE_PUBLISHER_FILE),
            authority=_ARCHIVE_PUBLISHER_AUTHORITY,
            role=REPORT_PUBLISHER_ROLE,
            policy=ARCHIVE_PUBLISHER_POLICY,
        )
    except Exception:
        raise SecretProviderError('Archive publication workload authentication is unqualified.') from None


def acquire_ldap_publisher_token(transport: KV2HTTPTransport, *, cluster_id: str, provider_id: int) -> str:
    """An explicitly enrolled provider-instance publisher, never an issuer."""
    try:
        if type(provider_id) is not int or not 1 <= provider_id <= 2_147_483_647:
            raise _deny()
        scope = f'ldap-{provider_id}'
        return _runtime_login(
            transport,
            cluster_id=cluster_id,
            key=_protected_runtime_key(f'/run/kaori/identity-publication/{provider_id}/publisher.pem'),
            authority=scope + '-publisher',
            role=REPORT_PUBLISHER_ROLE,
            policy=publisher_policy(scope),
        )
    except Exception:
        raise SecretProviderError('LDAP publication workload authentication is unqualified.') from None


def worker_custody_contract(project: str, purpose: str) -> tuple[str, str, str, str]:
    """Fixed project/purpose JWT authority and separate native Transit key."""
    match = _WORKER_CUSTODY_PROJECT.fullmatch(project) if type(project) is str else None
    if match is None or type(purpose) is not str or purpose not in _WORKER_CUSTODY_PURPOSES:
        raise ValueError('Invalid worker custody scope.')
    suffix = match.group(1)
    if purpose in TECHNICAL_WITNESS_CUSTODY_PURPOSES:
        key = {
            'technical-appointment': 'observer-appointment',
            'technical-dns-policy': 'provider-dns-policy',
            'technical-dns': 'dns-resolution-witness',
            'technical-network': 'network-policy-witness',
            'technical-privilege': 'privilege-eligibility-witness',
            'technical-clock': 'clock-reference-witness',
        }[purpose]
        return (
            f'worker-{suffix}-{purpose}-custodian',
            f'kaori-worker-{suffix}-{purpose}-custody',
            f'kaori-technical-witness-{suffix}',
            key,
        )
    return (
        f'worker-{suffix}-{purpose}-custodian',
        f'kaori-worker-{suffix}-{purpose}-custody',
        f'kaori-worker-authority-{suffix}'
        if purpose in ('review', 'measurement')
        else f'kaori-runtime-authority-{suffix}',
        {
            'review': 'worker-review',
            'measurement': 'runtime-measurement',
            'admission': 'runtime-admission',
            'transition': 'credential-transition',
        }[purpose],
    )


def worker_custody_policy(project: str, purpose: str) -> str:
    """Exact native ACL: no key lifecycle, provider data or cross-purpose sign."""
    _, _, mount, key = worker_custody_contract(project, purpose)
    return (
        '\n'.join(
            (
                'path "auth/token/lookup-self" { capabilities = ["read"] }',
                f'path "{mount}/keys/{key}" {{ capabilities = ["read"] }}',
                f'path "{mount}/sign/{key}" {{ capabilities = ["update"] }}',
            )
        )
        + '\n'
    )


def worker_custody_enrollment(
    *, project: str, purpose: str, cluster_id: str, public_key: rsa.RSAPublicKey
) -> WorkloadEnrollment:
    """Use existing native JWT operator contract; return public enrollment only."""
    authority, policy, _, _ = worker_custody_contract(project, purpose)
    if not isinstance(public_key, rsa.RSAPublicKey) or public_key.key_size != 3072:
        raise _deny()
    return _enrollment(authority=authority, cluster_id=cluster_id, key=public_key, role='custodian', policy=policy)


def acquire_worker_custody_token(
    *, project: str, purpose: str, cluster_id: str, expected_public_sha256: str
) -> tuple[KV2HTTPTransport, str]:
    """Fresh purpose-scoped native auth from protected operator-only identity.

    Keys and policy must be separately deployed by the independent authority.
    No ambient tokens, issuer keys, AppRole fallback, application identity or
    provider data access. The batch token stays in caller memory.
    """
    try:
        authority, policy, _, _ = worker_custody_contract(project, purpose)
        key = _protected_runtime_key(f'{_WORKER_CUSTODY_DIRECTORY}/{purpose}.pem')
        public = key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        if (
            type(expected_public_sha256) is not str
            or re.fullmatch(r'[a-f0-9]{64}', expected_public_sha256) is None
            or sha256(public).hexdigest() != expected_public_sha256
        ):
            raise _deny()
        transport = KV2HTTPTransport(
            endpoint='https://secret-store:8200',
            policy=KV2TransportPolicy(
                provider_label=OpenBaoClient.provider_label,
                allowed_origins_env=OpenBaoClient.allowed_origins_env,
                ca_bundle_env=OpenBaoClient.ca_bundle_env,
            ),
        )
        token = _runtime_login(
            transport, cluster_id=cluster_id, key=key, authority=authority, role='custodian', policy=policy
        )
        status, response = transport._request('/v1/auth/token/lookup-self', token=token)
        data = response.get('data')
        if (
            status != 200
            or not isinstance(data, dict)
            or data.get('policies') != [policy]
            or data.get('identity_policies') not in (None, [])
            or data.get('renewable') is not False
            or type(data.get('ttl')) is not int
            or not 0 < data['ttl'] <= _TOKEN_TTL
        ):
            raise _deny()
        return transport, token
    except Exception:
        raise SecretProviderError('Independent worker custody workload authentication is unqualified.') from None


def _runtime_login(
    transport: KV2HTTPTransport,
    *,
    cluster_id: str,
    key: rsa.RSAPrivateKey,
    authority: str,
    role: str,
    policy: str,
) -> str:
    if transport.endpoint != 'https://secret-store:8200' or not os.getenv(OpenBaoClient.ca_bundle_env, '').strip():
        raise _deny()
    if key.key_size != 3072:
        raise _deny()
    mount, _, _ = _identity(authority, cluster_id)
    _require_current_cluster(transport, cluster_id=cluster_id)
    assertion = _assertion(authority=authority, cluster_id=cluster_id, key=key)
    code, response = transport._request(
        f'/v1/auth/{mount}/login',
        method='POST',
        payload={'role': role, 'jwt': assertion},
    )
    auth = response.get('auth')
    publisher = authority.endswith('-publisher')
    service_issuer = _SSH_BROKER_AUTHORITY.fullmatch(authority) is not None
    if (
        code != 200
        or not isinstance(auth, dict)
        or auth.get('policies') != [policy]
        or (
            type(auth.get('renewable')) is not bool
            if publisher or service_issuer
            else auth.get('renewable') is not False
        )
        or type(auth.get('lease_duration')) is not int
        or not 0 < auth['lease_duration'] <= _TOKEN_TTL
        or not _printable(auth.get('client_token'))
    ):
        raise _deny()
    if publisher:
        from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_credentials import (
            publisher_token,
        )

        publisher_token(transport, auth['client_token'], policy=policy)
    _require_current_cluster(transport, cluster_id=cluster_id)
    return auth['client_token']


def acquire_reader_token(
    *, endpoint: str, cluster_id: str, scope: str, identity_file: str, expected_public_sha256: str | None = None
) -> tuple[KV2HTTPTransport, str]:
    """Use the existing isolated consumer delivery slot, never a stored provider token."""
    try:
        key = _protected_runtime_key(identity_file)
        if expected_public_sha256 is not None:
            public = key.public_key().public_bytes(
                serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
            )
            if sha256(public).hexdigest() != expected_public_sha256:
                raise _deny()
        policy, _, _ = reader_contract(scope)
        transport = KV2HTTPTransport(
            endpoint=endpoint,
            policy=KV2TransportPolicy(
                provider_label=OpenBaoClient.provider_label,
                allowed_origins_env=OpenBaoClient.allowed_origins_env,
                ca_bundle_env=OpenBaoClient.ca_bundle_env,
            ),
        )
        token = _runtime_login(
            transport,
            cluster_id=cluster_id,
            key=key,
            authority=_reader_authority(scope, key.public_key()),
            role=reader_role(scope),
            policy=policy,
        )
        return transport, token
    except Exception:
        raise SecretProviderError('Independent runtime reader authentication is unqualified.') from None


def _encode(raw: bytes) -> bytes:
    return base64.urlsafe_b64encode(raw).rstrip(b'=')


def _json(value: dict[str, object]) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode('ascii')


def _assertion(*, authority: str, cluster_id: str, key: rsa.RSAPrivateKey) -> str:
    _, issuer, audience = _identity(authority, cluster_id)
    issued = int(datetime.now(UTC).timestamp())
    header = _encode(_json({'alg': 'RS256', 'typ': 'JWT'}))
    claims = _encode(
        _json(
            {
                'iss': issuer,
                'sub': issuer,
                'aud': audience,
                'iat': issued,
                'nbf': issued,
                'exp': issued + _ASSERTION_TTL,
                'jti': str(uuid4()),
                'kaori_cluster': cluster_id,
                'kaori_authority': authority,
            }
        )
    )
    signing_input = header + b'.' + claims
    signature = key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return (signing_input + b'.' + _encode(signature)).decode('ascii')


def acquire_operator_token(*, authority: str, cluster_id: str) -> str:
    """Authenticate anew using protected enrolled identity; token stays in caller memory.

    The independently qualified operator must have admitted the exact native
    mount/config/role/policy and signing key custody before using this adapter.
    Each login is a bounded fresh JWT; neither prior token nor consumer
    SecretID is needed. Never expose this helper through a web or runtime API.
    """
    try:
        if authority not in _POLICIES:
            raise _deny()
        mount, _, _ = _identity(authority, cluster_id)
        if not os.getenv(OpenBaoClient.ca_bundle_env, '').strip():
            raise _deny()
        transport = KV2HTTPTransport(
            endpoint='https://secret-store:8200',
            policy=KV2TransportPolicy(
                provider_label=OpenBaoClient.provider_label,
                allowed_origins_env=OpenBaoClient.allowed_origins_env,
                ca_bundle_env=OpenBaoClient.ca_bundle_env,
            ),
        )
        _require_current_cluster(transport, cluster_id=cluster_id)
        assertion = _assertion(authority=authority, cluster_id=cluster_id, key=_read_signing_key(authority))
        code, response = transport._request(
            f'/v1/auth/{mount}/login',
            method='POST',
            payload={'role': 'operator', 'jwt': assertion},
        )
        auth = response.get('auth')
        if (
            code != 200
            or not isinstance(auth, dict)
            or auth.get('policies') != [_POLICIES[authority]]
            or auth.get('renewable') is not False
            or type(auth.get('lease_duration')) is not int
            or not 0 < auth['lease_duration'] <= _TOKEN_TTL
            or not _printable(auth.get('client_token'))
        ):
            raise _deny()
        token = auth['client_token']
        _require_current_cluster(transport, cluster_id=cluster_id)
        if authority == 'inspection':
            _inspect_token(transport, token)
        elif authority.endswith('-retirement'):
            from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_retirement import (
                verify_retirement_token,
            )

            verify_retirement_token(transport, token, scope=authority.removesuffix('-retirement'))
        else:
            _inspect_issuer_token(transport, authority, token)
        return token
    except Exception:
        raise _deny() from None
