"""Independently enrolled operator workload identity candidate (#5605).

Only a trusted isolated operator job may mount an operator signing identity.
The independent registration reader uses its own encrypted credential and
read-only role. OpenBao JWT auth remains authoritative; no token files,
ambient root or fallback to runtime AppRole.
"""

from __future__ import annotations

import base64
import json
import os
import stat
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import (
    KV2HTTPTransport,
    SecretProviderError,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import OpenBaoClient
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import (
    _POLICY as _INSPECTION_POLICY,
    _authority as _inspect_token,
    _printable,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_issuer_admission import (
    _ISSUER_POLICIES,
    _authority as _inspect_issuer_token,
)

_IDENTITY_DIR = Path('/run/kaori/runtime-issuer-identity')
_POLICIES = {
    **_ISSUER_POLICIES,
    'inspection': _INSPECTION_POLICY,
    **{f'{scope}-retirement': f'kaori-runtime-{scope}-retirement-candidate' for scope in _ISSUER_POLICIES},
}
_REGISTRATION_AUTHORITY = 'registration-reader'
_REGISTRATION_POLICY = 'kaori-registration'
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
    if authority not in (*_POLICIES, _REGISTRATION_AUTHORITY) or str(UUID(cluster_id)) != cluster_id:
        raise _deny()
    # Separate verification mount per authority. Multiple role keys under a
    # shared static-key mount could sign each other's subject claims.
    mount = f'kaori-runtime-{authority}-jwt'
    kind = 'runtime' if authority == _REGISTRATION_AUTHORITY else 'operator'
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
            authority + '.pem', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd,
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


def _enrollment(*, authority: str, cluster_id: str, key: rsa.RSAPrivateKey,
                role: str, policy: str) -> WorkloadEnrollment:
    mount, issuer, audience = _identity(authority, cluster_id)
    public_pem = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo,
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
        return _enrollment(authority=authority, cluster_id=cluster_id,
                           key=_read_signing_key(authority), role='operator',
                           policy=_POLICIES[authority])
    except Exception:
        raise _deny() from None


def registration_workload_enrollment(*, cluster_id: str, key: rsa.RSAPrivateKey) -> WorkloadEnrollment:
    """Separate runtime reader from all operator/issuer identities."""
    return _enrollment(authority=_REGISTRATION_AUTHORITY, cluster_id=cluster_id,
                       key=key, role='runtime', policy=_REGISTRATION_POLICY)


def acquire_registration_token(transport: KV2HTTPTransport, *, cluster_id: str, signing_key: str) -> str:
    """Fresh scoped native authentication using the encrypted registration identity."""
    try:
        if transport.endpoint != 'https://secret-store:8200' or not os.getenv(OpenBaoClient.ca_bundle_env, '').strip():
            raise _deny()
        key = serialization.load_pem_private_key(signing_key.encode('ascii'), password=None)
        if not isinstance(key, rsa.RSAPrivateKey) or key.key_size != 3072:
            raise _deny()
        mount, _, _ = _identity(_REGISTRATION_AUTHORITY, cluster_id)
        _require_current_cluster(transport, cluster_id=cluster_id)
        assertion = _assertion(authority=_REGISTRATION_AUTHORITY, cluster_id=cluster_id, key=key)
        code, response = transport._request(
            f'/v1/auth/{mount}/login', method='POST',
            payload={'role': 'runtime', 'jwt': assertion},
        )
        auth = response.get('auth')
        if (
            code != 200 or not isinstance(auth, dict)
            or auth.get('policies') != [_REGISTRATION_POLICY]
            or auth.get('renewable') is not False
            or type(auth.get('lease_duration')) is not int
            or not 0 < auth['lease_duration'] <= _TOKEN_TTL
            or not _printable(auth.get('client_token'))
        ):
            raise _deny()
        _require_current_cluster(transport, cluster_id=cluster_id)
        return auth['client_token']
    except Exception:
        raise SecretProviderError('Internal registration workload authentication is unqualified.') from None


def _encode(raw: bytes) -> bytes:
    return base64.urlsafe_b64encode(raw).rstrip(b'=')


def _json(value: dict[str, object]) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode('ascii')


def _assertion(*, authority: str, cluster_id: str, key: rsa.RSAPrivateKey) -> str:
    _, issuer, audience = _identity(authority, cluster_id)
    issued = int(datetime.now(UTC).timestamp())
    header = _encode(_json({'alg': 'RS256', 'typ': 'JWT'}))
    claims = _encode(_json({
        'iss': issuer, 'sub': issuer, 'aud': audience,
        'iat': issued, 'nbf': issued, 'exp': issued + _ASSERTION_TTL,
        'jti': str(uuid4()), 'kaori_cluster': cluster_id, 'kaori_authority': authority,
    }))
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
            provider_label=OpenBaoClient.provider_label,
            allowed_origins_env=OpenBaoClient.allowed_origins_env,
            ca_bundle_env=OpenBaoClient.ca_bundle_env,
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
            from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_registration_retirement import (
                verify_retirement_token,
            )

            verify_retirement_token(transport, token, scope=authority.removesuffix('-retirement'))
        else:
            _inspect_issuer_token(transport, authority, token)
        return token
    except Exception:
        raise _deny() from None
