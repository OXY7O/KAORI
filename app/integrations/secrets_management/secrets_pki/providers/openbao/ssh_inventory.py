"""Metadata-only proof connecting one native SSH enrollment to local discovery."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from app.common.secret_provider_contracts import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport
from app.integrations.secrets_management.secrets_pki.providers.kv2_metadata import KV2CollectionEvidence
from app.integrations.secrets_management.secrets_pki.providers.openbao.inventory_scope import LocalOpenBaoInventoryScope
from app.integrations.secrets_management.secrets_pki.providers.openbao.policy_contract import _policy

_MOUNT = 'kaori-automation'
_ENDPOINT = 'https://secret-store:8200'
_POLICY = 'kaori-ssh-uat-metadata'
_MAX_TTL = 300


@dataclass(frozen=True, slots=True)
class EnrolledSSHVersion:
    cluster_id: str
    record_id: str
    created_at: datetime


def _deny() -> SecretProviderError:
    return SecretProviderError('Exact enrolled SSH metadata or its scoped collection identity is not qualified.')


def enrolled_metadata_policy() -> tuple[str, str]:
    """Metadata-only, complete inventory scope; never template a KV data rule."""
    return _POLICY, _policy(
        ('auth/token/lookup-self', ('read',)),
        ('auth/token/revoke-self', ('update',)),
        ('sys/policies/acl/' + _POLICY, ('read',)),
        ('sys/mounts', ('read',)),
        (_MOUNT + '/metadata', ('list',)),
        (_MOUNT + '/metadata/*', ('read', 'list')),
    )


def qualify_enrolled_metadata_identity(transport: KV2HTTPTransport, token: str) -> None:
    policy_name, expected = enrolled_metadata_policy()
    status, identity_response = transport._request('/v1/auth/token/lookup-self', token=token)
    data = identity_response.get('data')
    if (
        status != 200
        or not isinstance(data, dict)
        or data.get('policies') != [policy_name]
        or data.get('identity_policies') not in (None, [])
        or data.get('renewable') is not False
        or type(data.get('ttl')) is not int
        or not 0 < data['ttl'] <= _MAX_TTL
    ):
        raise _deny()
    status, policy_response = transport._request('/v1/sys/policies/acl/' + policy_name, token=token)
    body = policy_response.get('data')
    if status != 200 or not isinstance(body, dict) or not isinstance(body.get('policy'), str):
        raise _deny()
    if body['policy'].strip() != expected.strip():
        raise _deny()


def retire_enrolled_metadata_identity(transport: KV2HTTPTransport, token: str) -> None:
    status, _ = transport._request('/v1/auth/token/revoke-self', method='POST', token=token, payload={})
    if status != 204 or transport._request('/v1/auth/token/lookup-self', token=token)[0] != 403:
        raise _deny()


def _require_id(raw: str) -> None:
    try:
        identifier = UUID(raw)
    except (ValueError, TypeError, AttributeError):
        raise _deny() from None
    if not identifier.int or str(identifier) != raw:
        raise _deny()


def require_enrolled_scope(scope: LocalOpenBaoInventoryScope, expected: EnrolledSSHVersion) -> None:
    if (
        not isinstance(expected, EnrolledSSHVersion)
        or scope.endpoint != _ENDPOINT
        or scope.ownership != 'internal'
        or scope.mount != _MOUNT
        or scope.cluster_id != expected.cluster_id
        or not isinstance(expected.created_at, datetime)
        or expected.created_at.utcoffset() is None
        or expected.created_at > datetime.now(UTC)
    ):
        raise _deny()
    _require_id(expected.cluster_id)
    _require_id(expected.record_id)


def require_enrolled_record(
    scope: LocalOpenBaoInventoryScope, evidence: KV2CollectionEvidence, expected: EnrolledSSHVersion
) -> None:
    require_enrolled_scope(scope, expected)
    if evidence.complete is not True or evidence.mount != scope.mount or evidence.observed_at < expected.created_at:
        raise _deny()
    rows = [row for row in evidence.records if row.path == 'ssh-enrollment/' + expected.record_id]
    if len(rows) != 1:
        raise _deny()
    row = rows[0]
    if row.mount != scope.mount or row.current_version != 1 or len(row.versions) != 1:
        raise _deny()
    version = row.versions[0]
    if (
        version.version != 1
        or version.created_time != expected.created_at.astimezone(UTC).isoformat()
        or version.deletion_time is not None
        or version.destroyed is not False
    ):
        raise _deny()
