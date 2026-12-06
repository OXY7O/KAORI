"""Read-only qualification of independent runtime issuer candidates (#5605).

No issuance, retirement, token creation, deployment mutation or unattended
activation. Exact policy contents and independent identity custody must be
admitted separately by the operator before using this qualification.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import (
    KV2HTTPTransport,
    KV2TransportPolicy,
    SecretProviderError,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import OpenBaoClient
from app.integrations.secrets_management.secrets_pki.providers.openbao.policy_contract import (
    _policy,
    _role,
    _role_matches,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import (
    _REF,
    _ROLE_PATHS,
    _printable,
    expiry_state,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry_collector import (
    _DEVELOPMENT_SCOPES,
    ConsumerExpiry,
)

_RUNTIME_POLICIES = {
    'report': 'kaori-report-storage-read',
    'archive': 'kaori-archive-storage-read',
    'ldap-1': 'kaori-identity-ldap-1-read',
}
_ISSUER_POLICIES = {scope: f'kaori-runtime-{scope}-issuer-candidate' for scope in _ROLE_PATHS}
_MAX_TOKEN_TTL = 900
_OVERLAP = timedelta(hours=6)


@dataclass(frozen=True, slots=True)
class IssuerObservation:
    scope: str
    cluster_id: str
    observed_at: datetime
    valid_until: datetime


@dataclass(frozen=True, slots=True)
class RotationPlan:
    scope: str
    consumers: tuple[str, ...]
    mode: str


def _deny() -> SecretProviderError:
    return SecretProviderError('Independent runtime issuer authority is unqualified.')


def candidate_issuer_policy(scope: str) -> tuple[str, str]:
    """Generate a review candidate, never apply or attach it."""
    if scope not in _ROLE_PATHS:
        raise _deny()
    role = 'auth/' + _ROLE_PATHS[scope]
    return _ISSUER_POLICIES[scope], _policy(
        ('auth/token/lookup-self', ('read',)),
        ('auth/token/revoke-self', ('update',)),
        (role, ('read',)),
        (role + '/secret-id', ('update',)),
        (role + '/secret-id/lookup', ('update',)),
        (role + '/secret-id-accessor/lookup', ('update',)),
    )


def _authority(transport: KV2HTTPTransport, scope: str, token: str) -> int:
    code, response = transport._request('/v1/auth/token/lookup-self', token=token)
    data = response.get('data')
    if (
        code != 200
        or not isinstance(data, dict)
        or data.get('policies') != [_ISSUER_POLICIES[scope]]
        or data.get('identity_policies') not in (None, [])
        or data.get('renewable') is not False
        or type(data.get('ttl')) is not int
        or not 0 < data['ttl'] <= _MAX_TOKEN_TTL
    ):
        raise _deny()
    return data['ttl']


def inspect_issuer_candidate(*, scope: str, cluster_id: str, token: str) -> IssuerObservation:
    """Read-only identity/role check. Does not prove ACL contents or token custody."""
    try:
        if (
            scope not in _ROLE_PATHS
            or str(UUID(cluster_id)) != cluster_id
            or not _printable(token)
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
        started = datetime.now(UTC)
        ttl = _authority(transport, scope, token)
        code, response = transport._request('/v1/auth/' + _ROLE_PATHS[scope], token=token)
        data = response.get('data')
        desired = _role(_RUNTIME_POLICIES[scope], report=True)
        if code != 200 or not isinstance(data, dict) or not _role_matches(data, desired):
            raise _deny()
        _require_current_cluster(transport, cluster_id=cluster_id)
        checked = datetime.now(UTC)
        remaining = _authority(transport, scope, token)
        valid_until = min(started + timedelta(seconds=ttl), checked + timedelta(seconds=remaining))
        now = datetime.now(UTC)
        if not started <= checked <= now < valid_until or now - started > timedelta(seconds=60):
            raise _deny()
        return IssuerObservation(scope, cluster_id, started, valid_until)
    except Exception:
        raise _deny() from None


def plan_development_rotation(
    rows: tuple[ConsumerExpiry, ...],
    *,
    scope: str,
    cluster_id: str,
    expected: Mapping[str, str],
    now: datetime,
    execution_budget: timedelta,
) -> RotationPlan:
    """Plan only; never infer rollback validity from runtime readiness.

    A planned overlapping replacement is possible only while every prior
    reader has independently current evidence and at least six hours remain.
    Unknown/expired/insufficient-overlap cases require explicit recovery,
    not an automated destructive retry or an invalid-generation rollback.
    """
    consumers = _DEVELOPMENT_SCOPES.get(scope)
    if (
        consumers is None
        or str(UUID(cluster_id)) != cluster_id
        or now.utcoffset() != timedelta(0)
        or not timedelta(0) < execution_budget < timedelta(hours=18)
        or set(expected) != set(consumers)
        or any(not _REF.fullmatch(ref) for ref in expected.values())
        or len(rows) != len(consumers)
        or {row.consumer for row in rows} != set(consumers)
    ):
        raise _deny()
    states = []
    for row in rows:
        ref = expected[row.consumer]
        observation = row.observation
        if (
            row.scope != scope
            or row.cluster_id != cluster_id
            or row.delivery_ref != ref
            or observation is None
            or expiry_state(observation, scope=scope, cluster_id=cluster_id, delivery_ref=ref, now=now)
            in ('unknown', 'expired')
            or observation.expires_at - now < _OVERLAP
        ):
            return RotationPlan(scope, consumers, 'operator_recovery')
        states.append(observation.expires_at - now)
    # Trigger before the minimum overlap by the independently measured
    # execution/notification budget; planning is not execution authority.
    mode = 'overlap_candidate' if min(states) <= _OVERLAP + execution_budget else 'not_due'
    return RotationPlan(scope, consumers, mode)
