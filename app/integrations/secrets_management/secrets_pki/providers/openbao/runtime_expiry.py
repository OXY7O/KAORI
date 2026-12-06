"""Operator-only native SecretID expiry observation (#5604, #5690).

Not a runtime resolver, issuer, scheduler or authorization decision. The caller
must be an independently admitted deployment operator with the exact current
consumer delivery and native cluster pin. No token or accessor is returned.
"""

from __future__ import annotations

import hmac
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import (
    KV2HTTPTransport,
    KV2TransportPolicy,
    SecretProviderError,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import OpenBaoClient
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster

_POLICY = 'kaori-runtime-expiry-check'
_ROLE_PATHS = {
    'report': 'kaori-report-approle/role/kaori-report-runtime',
    'archive': 'kaori-archive-approle/role/kaori-archive-runtime',
    'ldap-1': 'kaori-identity-approle/role/kaori-identity-ldap-1',
}
_REF = re.compile(r'[a-f0-9]{64}')
_TIMESTAMP = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|\+00:00)')
_TTL = timedelta(hours=24)
_WARNING = timedelta(hours=6)
_MAX_AGE = timedelta(seconds=60)

ExpiryState = Literal['unknown', 'expired', 'rotation_due', 'healthy']


@dataclass(frozen=True, slots=True, repr=False)
class RuntimeExpiryObservation:
    scope: str
    cluster_id: str
    delivery_ref: str
    observed_at: datetime
    expires_at: datetime


def _deny() -> SecretProviderError:
    return SecretProviderError('Native runtime credential expiry observation is unqualified.')


def _timestamp(value: object) -> datetime:
    if not isinstance(value, str) or not _TIMESTAMP.fullmatch(value):
        raise _deny()
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def _printable(value: object) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 4096 and all(33 <= ord(c) <= 126 for c in value)


def _authority(transport: KV2HTTPTransport, token: str) -> None:
    code, response = transport._request('/v1/auth/token/lookup-self', token=token)
    data = response.get('data')
    if (
        code != 200
        or not isinstance(data, dict)
        or data.get('policies') != [_POLICY]
        or data.get('identity_policies') not in (None, [])
        or data.get('renewable') is not False
        or type(data.get('ttl')) is not int
        or not 0 < data['ttl'] <= 900
    ):
        raise _deny()


def observe_runtime_expiry(
    *,
    scope: str,
    cluster_id: str,
    delivery_ref: str,
    secret_id: str,
    token: str,
    expected_accessor: str | None = None,
) -> RuntimeExpiryObservation:
    """Look up the actual delivered SecretID against its exact native role.

    delivery_ref is a non-secret deployment correlation reference, not a secret
    digest or proof of custody. The independent operator must bind it to the
    actual delivery and recheck that binding before using the observation.
    ACL definition and independent operator custody require separate admission.
    """
    try:
        if (
            scope not in _ROLE_PATHS
            or str(UUID(cluster_id)) != cluster_id
            or not _REF.fullmatch(delivery_ref)
            or not _printable(secret_id)
            or not _printable(token)
            or (expected_accessor is not None and not _printable(expected_accessor))
            or not os.getenv(OpenBaoClient.ca_bundle_env, '').strip()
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
        _require_current_cluster(transport, cluster_id=cluster_id)
        _authority(transport, token)
        started_at = datetime.now(UTC)
        code, response = transport._request(
            '/v1/auth/' + _ROLE_PATHS[scope] + '/secret-id/lookup',
            method='POST',
            token=token,
            payload={'secret_id': secret_id},
        )
        data = response.get('data')
        if (
            code != 200
            or not isinstance(data, dict)
            or type(data.get('secret_id_ttl')) is not int
            or data['secret_id_ttl'] != int(_TTL.total_seconds())
            or type(data.get('secret_id_num_uses')) is not int
            or data['secret_id_num_uses'] != 0
        ):
            raise _deny()
        if expected_accessor is not None:
            accessor = data.get('secret_id_accessor')
            if (
                not isinstance(accessor, str)
                or not accessor.isascii()
                or not hmac.compare_digest(accessor, expected_accessor)
            ):
                raise _deny()
        created = _timestamp(data.get('creation_time'))
        expires = _timestamp(data.get('expiration_time'))
        _require_current_cluster(transport, cluster_id=cluster_id)
        _authority(transport, token)
        now = datetime.now(UTC)
        if not (
            timedelta(0) <= now - started_at <= _MAX_AGE and created <= now and timedelta(0) < expires - created <= _TTL
        ):
            raise _deny()
        return RuntimeExpiryObservation(scope, cluster_id, delivery_ref, started_at, expires)
    except Exception:
        # Provider response bodies, credential values and accessors stay private.
        raise _deny() from None


def expiry_state(
    observation: RuntimeExpiryObservation | None,
    *,
    scope: str,
    cluster_id: str,
    delivery_ref: str,
    now: datetime,
) -> ExpiryState:
    """Classify only current, exactly bound evidence; never infer from readiness."""
    if (
        observation is None
        or scope not in _ROLE_PATHS
        or not _REF.fullmatch(delivery_ref)
        or observation.scope != scope
        or observation.cluster_id != cluster_id
        or observation.delivery_ref != delivery_ref
        or now.utcoffset() != timedelta(0)
        or observation.observed_at.utcoffset() != timedelta(0)
        or observation.expires_at.utcoffset() != timedelta(0)
        or not timedelta(0) <= now - observation.observed_at <= _MAX_AGE
        or observation.expires_at - observation.observed_at > _TTL
    ):
        return 'unknown'
    remaining = observation.expires_at - now
    if remaining <= timedelta(0):
        return 'expired'
    if remaining <= _WARNING:
        return 'rotation_due'
    return 'healthy'
