"""Installation-only SSH credential core; no web, task, or live launcher."""

from __future__ import annotations

import hmac
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from app.common.secret_provider_contracts import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap as native
from app.integrations.secrets_management.secrets_pki.providers.ssh_credential_material import (
    qualify_ssh_credential_payload,
)

_MOUNT = 'kaori-automation'
_MAX_TTL = 300


@dataclass(frozen=True, slots=True)
class SSHEnrollmentScope:
    cluster_id: str
    record_id: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class SSHEnrollmentReceipt:
    record_id: str
    version: int
    created: bool
    created_at: datetime
    execution_authorized: bool = False


def _deny() -> SecretProviderError:
    return SecretProviderError('Native SSH credential enrollment is not qualified; review before repeating.')


def _paths(scope: SSHEnrollmentScope) -> tuple[str, str]:
    for identifier in (scope.cluster_id, scope.record_id):
        try:
            parsed = UUID(identifier)
        except (TypeError, ValueError, AttributeError):
            raise _deny() from None
        if str(parsed) != identifier or parsed.int == 0:
            raise _deny()
    return (
        f'{_MOUNT}/data/ssh-enrollment/{scope.record_id}',
        f'{_MOUNT}/metadata/ssh-enrollment/{scope.record_id}',
    )


def enrollment_policies(scope: SSHEnrollmentScope) -> dict[str, tuple[str, str]]:
    """Render exact policy contracts; do not provision or obtain identities."""
    data, metadata = _paths(scope)
    result = {}
    for privilege, rules in (
        ('writer', ((data, ('create',)),)),
        ('verifier', ((data, ('read',)), (metadata, ('read',)))),
    ):
        name = f'kaori-ssh-{scope.record_id}-{privilege}'
        result[privilege] = (
            name,
            native._policy(
                ('auth/token/lookup-self', ('read',)),
                ('auth/token/revoke-self', ('update',)),
                ('sys/policies/acl/' + name, ('read',)),
                ('sys/mounts', ('read',)),
                ('sys/audit', ('read', 'sudo')),
                *rules,
            ),
        )
    return result


def _token_format(token: str) -> bool:
    return isinstance(token, str) and 1 <= len(token) <= 4096 and all(33 <= ord(c) <= 126 for c in token)


def _qualify_token(transport: native.KV2HTTPTransport, token: str, policy: tuple[str, str]) -> None:
    name, expected = policy
    identity = native._data(transport, token, '/v1/auth/token/lookup-self')
    document = native._data(transport, token, '/v1/sys/policies/acl/' + name)
    if (
        identity is None
        or identity.get('policies') != [name]
        or identity.get('identity_policies') not in (None, [])
        or identity.get('renewable') is not False
        or type(identity.get('ttl')) is not int
        or not 0 < identity['ttl'] <= _MAX_TTL
        or document is None
        or not native._policy_matches(document, expected)
    ):
        raise _deny()


def _current(scope: SSHEnrollmentScope, authority_current: Callable[[], bool]) -> None:
    now = datetime.now(UTC)
    if (
        not isinstance(scope.expires_at, datetime)
        or scope.expires_at.utcoffset() is None
        or not now < scope.expires_at <= now + timedelta(seconds=_MAX_TTL)
        or authority_current() is not True
    ):
        raise _deny()


def _metadata(transport: native.KV2HTTPTransport, token: str, path: str) -> dict[str, Any] | None:
    status, response = transport._request('/v1/' + path, token=token)
    if status == 404 and not response.get('data'):
        return None
    body = response.get('data')
    if status != 200 or not isinstance(body, dict):
        raise _deny()
    versions = body.get('versions')
    if type(body.get('current_version')) is not int or body['current_version'] != 1:
        raise _deny()
    if not isinstance(versions, dict) or set(versions) != {'1'} or not isinstance(versions['1'], dict):
        raise _deny()
    first = versions['1']
    if first.get('destroyed') is not False or first.get('deletion_time') != '':
        raise _deny()
    started = first.get('created_time')
    if not isinstance(started, str):
        raise _deny()
    created = datetime.fromisoformat(started)
    if created.utcoffset() is None or created > datetime.now(UTC):
        raise _deny()
    return first


def _readback(
    transport: native.KV2HTTPTransport,
    token: str,
    data_path: str,
    metadata_path: str,
    expected: dict[str, str],
) -> datetime:
    before = _metadata(transport, token, metadata_path)
    if before is None:
        raise _deny()
    status, body = transport._request('/v1/' + data_path, token=token, kv2_version=1)
    envelope = body.get('data')
    if status != 200 or not isinstance(envelope, dict):
        raise _deny()
    contents, record = envelope.get('data'), envelope.get('metadata')
    if (
        not isinstance(record, dict)
        or type(record.get('version')) is not int
        or record['version'] != 1
        or record.get('destroyed') is not False
        or record.get('deletion_time') != ''
        or record.get('created_time') != before['created_time']
        or not isinstance(contents, dict)
        or set(contents) != set(expected)
        or not all(
            isinstance(contents[key], str) and contents[key].isascii() and hmac.compare_digest(contents[key], value)
            for key, value in expected.items()
        )
        or _metadata(transport, token, metadata_path) != before
    ):
        raise _deny()

    return datetime.fromisoformat(before['created_time']).astimezone(UTC)


def _retire(transport: native.KV2HTTPTransport, scope: SSHEnrollmentScope, tokens: list[str]) -> None:
    failed = False
    for token in tokens:
        try:
            native._require_current_cluster(transport, cluster_id=scope.cluster_id)
            native._write(transport, token, '/v1/auth/token/revoke-self', {})
            status, _ = transport._request('/v1/auth/token/lookup-self', token=token)
            if status != 403:
                failed = True
        except Exception:
            failed = True
    if failed:
        raise _deny()


def enroll_ssh_credential(
    scope: SSHEnrollmentScope,
    *,
    writer_token: str,
    verifier_token: str,
    load_payload: Callable[[], dict[str, str]],
    authority_current: Callable[[], bool],
    verify_existing: bool = False,
    transport: native.KV2HTTPTransport | None = None,
) -> SSHEnrollmentReceipt:
    """Use one qualified destination. The deployment caller owns lock and audit.

    The caller must validate signed local custody, hold the installation lock
    and protect the credential input. Do not use this as an application entry
    point. An explicitly selected verification never attempts a write.
    """
    try:
        data_path, metadata_path = _paths(scope)
        policies = enrollment_policies(scope)
        if (
            type(verify_existing) is not bool
            or not _token_format(writer_token)
            or not _token_format(verifier_token)
            or hmac.compare_digest(writer_token, verifier_token)
        ):
            raise _deny()
        if transport is None:
            transport = native._transport(scope.cluster_id)
        elif transport.endpoint != native.ENDPOINT or transport.namespace:
            raise _deny()
        native._require_current_cluster(transport, cluster_id=scope.cluster_id)
        qualified = []
        try:
            for token, privilege in ((writer_token, 'writer'), (verifier_token, 'verifier')):
                _qualify_token(transport, token, policies[privilege])
                qualified.append(token)
            _current(scope, authority_current)
            native._verify_internal_audit(native._read_metadata(transport, verifier_token, '/v1/sys/audit'))
            mount = native._read_metadata(transport, verifier_token, '/v1/sys/mounts').get(_MOUNT + '/')
            if not isinstance(mount, dict) or not native._mount_matches(mount, kv=True):
                raise _deny()
            prior = _metadata(transport, verifier_token, metadata_path)
            if (prior is not None) != verify_existing:
                raise _deny()
            _current(scope, authority_current)
            payload = load_payload()
            qualify_ssh_credential_payload(payload)
            native._require_current_cluster(transport, cluster_id=scope.cluster_id)
            _current(scope, authority_current)
            if not verify_existing:
                _qualify_token(transport, writer_token, policies['writer'])
                status, response = transport._request(
                    '/v1/' + data_path,
                    token=writer_token,
                    method='POST',
                    payload={'options': {'cas': 0}, 'data': payload},
                )
                written = response.get('data')
                if status != 200 or not isinstance(written, dict) or type(written.get('version')) is not int:
                    raise _deny()
                if written['version'] != 1:
                    raise _deny()
            _qualify_token(transport, verifier_token, policies['verifier'])
            created_at = _readback(transport, verifier_token, data_path, metadata_path, payload)
        finally:
            _retire(transport, scope, qualified)
        _current(scope, authority_current)
        return SSHEnrollmentReceipt(scope.record_id, 1, not verify_existing, created_at)
    except Exception:
        # Never expose provider responses, token, paths, or key/parser details.
        raise _deny() from None
