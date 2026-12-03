"""Bounded create-or-compare bootstrap for the bundled local OpenBao (#5576).

Native init/unseal, recovery custody and root retirement remain operator-owned.
Only explicitly approved names may be created; no update, delete or broad KV
material access. A conflicting existing resource blocks the whole plan.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import (
    OpenBaoClient,
    _read_metadata,
    _verify_internal_audit,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.native_registration import (
    REGISTRATION_AUTH_MOUNT,
    REGISTRATION_POLICY,
    REGISTRATION_ROLE as REGISTRATION_PROXY_ROLE,
    TOKEN_MAX_TTL,
    TOKEN_TTL,
    registration_leaf,
    same_registration_leaf,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.openbao.service import (
    REGISTRATION_JWT_MOUNT,
    REGISTRATION_JWT_ROLE,
    OpenBaoConnectionInput,
    authenticate_connection,
    connection_values,
    internal_provider_enabled,
    local_provider_enabled,
    register_connection,
    register_native_proxy,
    verify_connection,
    verify_native_registration_values,
    verify_health,
)
from app.models.openbao import OpenBaoInstance
from app.platform_operations.notifications.service import stage_operational_activity

ENDPOINT = 'https://secret-store:8200'
REGISTRATION_MOUNT = 'kaori-automation-approle'
REGISTRATION_ROLE = 'kaori-registration'
REPORT_MOUNT = 'kaori-report-approle'
REPORT_ROLE = 'kaori-report-runtime'
KV_MOUNTS = ('kaori-automation', 'kaori-config')
AUTH_MOUNTS = (REGISTRATION_MOUNT, REPORT_MOUNT)


def _policy(*rules: tuple[str, tuple[str, ...]]) -> str:
    return '\n\n'.join(
        f'path "{path}" {{\n  capabilities = [{", ".join(chr(34) + capability + chr(34) for capability in capabilities)}]\n}}'
        for path, capabilities in rules
    ) + '\n'


_LOOKUP = ('auth/token/lookup-self', ('read',))
_REPORT_METADATA = ('kaori-config/metadata/report-storage/s3', ('read',))
_REPORT_READ = ('kaori-config/data/report-storage/s3', ('read',))
POLICIES = {
    'kaori-registration': _policy(_LOOKUP),
    'kaori-inspection': _policy(
        _LOOKUP, ('sys/mounts', ('read',)), ('sys/auth', ('read',)), ('sys/audit', ('read', 'sudo')),
    ),
    'kaori-report-storage-read': _policy(_LOOKUP, _REPORT_METADATA, _REPORT_READ),
    'kaori-report-storage-publish': _policy(
        _LOOKUP, _REPORT_METADATA, ('kaori-config/data/report-storage/s3', ('create', 'read')),
    ),
}


def _role(policy: str, *, report: bool) -> dict[str, Any]:
    return {
        'bind_secret_id': True,
        'secret_id_ttl': 86400,
        'secret_id_num_uses': 0,
        'token_policies': [policy],
        'token_no_default_policy': True,
        'token_type': 'batch' if report else 'service',
        'token_ttl': 300,
        'token_max_ttl': 300 if report else 900,
        'token_explicit_max_ttl': 0,
        'token_period': 0,
        'token_num_uses': 0,
    }


ROLES = {
    (REGISTRATION_MOUNT, REGISTRATION_ROLE): _role('kaori-registration', report=False),
    (REPORT_MOUNT, REPORT_ROLE): _role('kaori-report-storage-read', report=True),
}


def _deny() -> SecretProviderError:
    return SecretProviderError('Bootstrap authority or exact existing configuration could not be qualified.')


def _transport(cluster_id: str) -> KV2HTTPTransport:
    if not internal_provider_enabled() or str(UUID(cluster_id)) != cluster_id:
        raise _deny()
    transport = KV2HTTPTransport(
        endpoint=ENDPOINT,
        provider_label=OpenBaoClient.provider_label,
        allowed_origins_env=OpenBaoClient.allowed_origins_env,
        ca_bundle_env=OpenBaoClient.ca_bundle_env,
    )
    _require_current_cluster(transport, cluster_id=cluster_id)
    return transport


def _data(transport: KV2HTTPTransport, token: str, path: str) -> dict[str, Any] | None:
    code, body = transport._request(path, token=token)
    if code == 404:
        return None
    data = body.get('data')
    if code != 200 or not isinstance(data, dict):
        raise _deny()
    return data


def _write(transport: KV2HTTPTransport, token: str, path: str, payload: dict[str, Any]) -> None:
    code, _ = transport._request(path, token=token, method='POST', payload=payload)
    if code not in (200, 204):
        raise _deny()


def _mount_matches(entry: dict[str, Any], *, kv: bool) -> bool:
    return (
        entry.get('type') == ('kv' if kv else 'approle')
        and (not kv or (isinstance(entry.get('options'), dict) and entry['options'].get('version') == '2'))
    )


def _policy_matches(data: dict[str, Any], policy: str) -> bool:
    # Accept only the exact reviewed rules, modulo surrounding whitespace.
    return isinstance(data.get('policy'), str) and data['policy'].strip() == policy.strip()


def _role_matches(data: dict[str, Any], desired: dict[str, Any]) -> bool:
    return all(data.get(key) == value for key, value in desired.items()) and all(
        data.get(key) in (None, [], '') for key in (
            'secret_id_bound_cidrs', 'token_bound_cidrs',
        )
    ) and data.get('local_secret_ids', False) is False


def _plan(transport: KV2HTTPTransport, token: str) -> list[tuple[str, dict[str, Any]]]:
    """Read all existing owned resources before returning create operations."""
    _verify_internal_audit(_read_metadata(transport, token, '/v1/sys/audit'))
    mounts = _read_metadata(transport, token, '/v1/sys/mounts')
    auth = _read_metadata(transport, token, '/v1/sys/auth')
    pending: list[tuple[str, dict[str, Any]]] = []
    for names, entries, prefix, kv in (
        (KV_MOUNTS, mounts, '/v1/sys/mounts/', True),
        (AUTH_MOUNTS, auth, '/v1/sys/auth/', False),
    ):
        for name in names:
            entry = entries.get(name + '/')
            if entry is None:
                payload: dict[str, Any] = {'type': 'kv', 'options': {'version': '2'}} if kv else {'type': 'approle'}
                pending.append((prefix + name, payload))
            elif not _mount_matches(entry, kv=kv):
                raise _deny()
    for name, policy in POLICIES.items():
        path = '/v1/sys/policies/acl/' + name
        data = _data(transport, token, path)
        if data is None:
            pending.append((path, {'policy': policy}))
        elif not _policy_matches(data, policy):
            raise _deny()
    for (mount, name), desired in ROLES.items():
        path = f'/v1/auth/{mount}/role/{name}'
        data = _data(transport, token, path) if mount + '/' in auth else None
        if data is None:
            pending.append((path, desired))
        elif not _role_matches(data, desired):
            raise _deny()
    return pending


def _registered(cluster_id: str, *, lock: bool = False) -> OpenBaoInstance | None:
    query = OpenBaoInstance.query.filter_by(internal_slot='bundled')
    if lock:
        query = query.with_for_update(of=OpenBaoInstance)
    row = query.one_or_none()
    if row is not None and (
        row.ownership != 'internal'
        or row.cluster_id != cluster_id
        or row.endpoint != ENDPOINT
        or row.auth_mount not in (REGISTRATION_MOUNT, REGISTRATION_JWT_MOUNT, REGISTRATION_AUTH_MOUNT)
        or not row.enabled
        or row.integration_instance.lifecycle_status != 'active'
        or row.provider_key != 'openbao'
        or row.adapter_key != 'openbao_http_v1'
    ):
        raise _deny()
    return row


def _verify_registration_policy(values: OpenBaoConnectionInput) -> None:
    if values.auth_mount == REGISTRATION_AUTH_MOUNT:
        verify_native_registration_values(values)
        return
    client, token = authenticate_connection(values)
    data = _data(client, token, '/v1/auth/token/lookup-self')
    if (
        data is None or data.get('policies') != ['kaori-registration']
        or data.get('identity_policies') not in (None, [])
        or type(data.get('ttl')) is not int
        or not 0 < data['ttl'] <= (300 if values.auth_mount == REGISTRATION_JWT_MOUNT else 900)
    ):
        raise _deny()


def verify_registered_internal(cluster_id: str) -> int:
    """Read-only restart/recovery qualification of canonical provider identity."""
    _transport(cluster_id)
    row = _registered(cluster_id)
    if row is None:
        raise _deny()
    verify_health(row)
    _verify_registration_policy(connection_values(row))
    return row.integration_instance_id


def _native_registration_role_payload(certificate: str) -> dict[str, Any]:
    return {
        'certificate': certificate, 'token_policies': [REGISTRATION_POLICY],
        'token_no_default_policy': True, 'token_type': 'service', 'token_ttl': TOKEN_TTL,
        'token_max_ttl': TOKEN_MAX_TTL, 'token_explicit_max_ttl': TOKEN_MAX_TTL,
        'token_period': 0, 'token_num_uses': 0,
    }


def enroll_native_registration_proxy(cluster_id: str, token: str) -> None:
    """Fresh, create-only exact public-leaf enrollment; no signer is generated."""
    certificate = registration_leaf()
    transport = _transport(cluster_id)
    authority = _data(transport, token, '/v1/auth/token/lookup-self')
    if authority is None or authority.get('policies') != ['root'] or _registered(cluster_id) is not None:
        raise _deny()
    auth = _read_metadata(transport, token, '/v1/sys/auth')
    policy_path = '/v1/sys/policies/acl/' + REGISTRATION_POLICY
    if (REGISTRATION_AUTH_MOUNT + '/' in auth or REGISTRATION_JWT_MOUNT + '/' in auth
            or _data(transport, token, policy_path) is not None):
        raise _deny()
    _require_current_cluster(transport, cluster_id=cluster_id)
    _write(transport, token, policy_path, {'policy': _policy(_LOOKUP, ('auth/token/renew-self', ('update',)))})
    _require_current_cluster(transport, cluster_id=cluster_id)
    _write(transport, token, '/v1/sys/auth/' + REGISTRATION_AUTH_MOUNT, {'type': 'cert'})
    _require_current_cluster(transport, cluster_id=cluster_id)
    _write(transport, token, f'/v1/auth/{REGISTRATION_AUTH_MOUNT}/certs/{REGISTRATION_PROXY_ROLE}',
           _native_registration_role_payload(certificate))
    _require_native_registration_role(transport, token)
    _require_current_cluster(transport, cluster_id=cluster_id)


def _require_native_registration_role(transport: KV2HTTPTransport, token: str) -> None:
    """Compare pre-enrolled native objects; never create or widen issuer authority."""
    auth = _read_metadata(transport, token, '/v1/sys/auth')
    mount = auth.get(REGISTRATION_AUTH_MOUNT + '/')
    if not isinstance(mount, dict) or mount.get('type') != 'cert':
        raise _deny()
    policy = _data(transport, token, '/v1/sys/policies/acl/' + REGISTRATION_POLICY)
    expected = _policy(_LOOKUP, ('auth/token/renew-self', ('update',)))
    if policy is None or not _policy_matches(policy, expected):
        raise _deny()
    role = _data(transport, token, f'/v1/auth/{REGISTRATION_AUTH_MOUNT}/certs/{REGISTRATION_PROXY_ROLE}')
    if (role is None or not _role_matches_native_registration(role)
            or not same_registration_leaf(role['certificate'], registration_leaf())):
        raise _deny()
    code, body = transport._request(f'/v1/auth/{REGISTRATION_AUTH_MOUNT}/certs', method='LIST', token=token)
    if code != 200 or body.get('data', {}).get('keys') != [REGISTRATION_PROXY_ROLE]:
        raise _deny()


def _role_matches_native_registration(role: dict[str, Any]) -> bool:
    required = {
        'token_policies': [REGISTRATION_POLICY], 'token_no_default_policy': True,
        'token_type': 'service', 'token_ttl': TOKEN_TTL,
        'token_max_ttl': TOKEN_MAX_TTL, 'token_explicit_max_ttl': TOKEN_MAX_TTL,
        'token_period': 0, 'token_num_uses': 0,
    }
    return (
        all(role.get(key) == value for key, value in required.items())
        and isinstance(role.get('certificate'), str) and bool(role['certificate'].strip())
        and role.get('token_bound_cidrs') in (None, [])
    )


def apply_bootstrap(
    cluster_id: str, token: str, *, native_workload: bool = False, native_proxy: bool = False,
) -> tuple[int, int]:
    """Explicit operator-only apply; returns canonical ID and created resource count."""
    if native_proxy and native_workload:
        raise _deny()
    transport = _transport(cluster_id)
    authority = _data(transport, token, '/v1/auth/token/lookup-self')
    if authority is None or authority.get('policies') != ['root']:
        raise _deny()
    row = _registered(cluster_id)
    if native_proxy:
        _require_native_registration_role(transport, token)
        values = OpenBaoConnectionInput(
            'KAORI Internal Secret Store', 'internal', ENDPOINT, cluster_id,
            REGISTRATION_AUTH_MOUNT, REGISTRATION_PROXY_ROLE, '',
        )
        verify_native_registration_values(values)
    pending = _plan(transport, token)
    if not local_provider_enabled() and pending:
        # Server provisioning must already have admitted the exact native objects.
        raise _deny()
    if row is not None:
        # A registration must not be silently recreated or repaired. Missing
        # provider objects on an existing registered cluster need review.
        if (pending or (native_workload and row.auth_mount != REGISTRATION_JWT_MOUNT)
                or (native_proxy and row.auth_mount != REGISTRATION_AUTH_MOUNT)):
            raise _deny()
        return verify_registered_internal(cluster_id), 0
    for path, payload in pending:
        _require_current_cluster(transport, cluster_id=cluster_id)
        _write(transport, token, path, payload)
    if _plan(transport, token):
        raise _deny()
    _require_current_cluster(transport, cluster_id=cluster_id)
    if native_proxy:
        _require_native_registration_role(transport, token)
        # Recheck the native identity immediately before canonical commit.
        row = register_native_proxy(OpenBaoConnectionInput(
            'KAORI Internal Secret Store', 'internal', ENDPOINT, cluster_id,
            REGISTRATION_AUTH_MOUNT, REGISTRATION_PROXY_ROLE, '',
        ))
        return row.integration_instance_id, len(pending)
    if native_workload:
        from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
            registration_workload_enrollment,
        )

        # Fresh installer only. A conflicting or partial mount is never overwritten.
        mounts = _read_metadata(transport, token, '/v1/sys/auth')
        if REGISTRATION_JWT_MOUNT + '/' in mounts:
            raise _deny()
        key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        enrollment = registration_workload_enrollment(cluster_id=cluster_id, key=key)
        mount = '/v1/auth/' + enrollment.mount
        if enrollment.mount != REGISTRATION_JWT_MOUNT or enrollment.role != REGISTRATION_JWT_ROLE:
            raise _deny()
        _write(transport, token, '/v1/sys/auth/' + enrollment.mount, {'type': 'jwt'})
        _write(transport, token, mount + '/config', enrollment.config)
        _write(transport, token, mount + '/role/' + enrollment.role, enrollment.role_config)
        for path, expected in (
            (mount + '/config', enrollment.config),
            (mount + '/role/' + enrollment.role, enrollment.role_config),
        ):
            actual = _data(transport, token, path)
            if actual is None or any(actual.get(name) != value for name, value in expected.items()):
                raise _deny()
        signer = key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode('ascii')
        values = OpenBaoConnectionInput(
            'KAORI Internal Secret Store', 'internal', ENDPOINT, cluster_id,
            REGISTRATION_JWT_MOUNT, REGISTRATION_JWT_ROLE, signer,
        )
        _verify_registration_policy(values)
        row = register_connection(values, actor_id=None)
        return row.integration_instance_id, len(pending) + 3
    role_path = f'/v1/auth/{REGISTRATION_MOUNT}/role/{REGISTRATION_ROLE}'
    data = _data(transport, token, role_path + '/role-id')
    role_id = data.get('role_id') if data is not None else None
    code, body = transport._request(role_path + '/secret-id', method='POST', token=token, payload={})
    result = body.get('data')
    secret_id = result.get('secret_id') if code == 200 and isinstance(result, dict) else None
    if not isinstance(role_id, str) or not role_id or not isinstance(secret_id, str) or not secret_id:
        raise _deny()
    values = OpenBaoConnectionInput(
        'KAORI Internal Secret Store', 'internal', ENDPOINT, cluster_id, REGISTRATION_MOUNT, role_id, secret_id,
    )
    _verify_registration_policy(values)
    # Reuse canonical registration/audit/encryption transaction.
    verify_connection(values)
    row = register_connection(values, actor_id=None)
    return row.integration_instance_id, len(pending)


def enroll_runtime_readers(cluster_id: str, token: str, declarations: object) -> int:
    """Enroll exact public reader identities with transient installer authority.

    Each consumer gets an independent verification mount derived from its own
    public key. Only create-or-compare is permitted; private keys never reach
    the provider enrollment job. The caller must separately qualify delivery.
    """
    from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
        publisher_policy, reader_contract, reader_workload_enrollment, storage_publisher_enrollment,
    )

    if not isinstance(declarations, list) or not 1 <= len(declarations) <= 32:
        raise _deny()
    transport = _transport(cluster_id)
    authority = _data(transport, token, '/v1/auth/token/lookup-self')
    if authority is None or authority.get('policies') != ['root']:
        raise _deny()
    mounts = _read_metadata(transport, token, '/v1/sys/auth')
    pending: list[tuple[str, dict[str, Any]]] = []
    policies: dict[str, str] = {}
    enrollments = []
    public_keys: set[bytes] = set()
    publishers_seen: set[str] = set()
    for item in declarations:
        if not isinstance(item, dict) or set(item) != {'scope', 'public_key'}:
            raise _deny()
        scope, pem = item['scope'], item['public_key']
        if not isinstance(scope, str) or not isinstance(pem, str) or not 1 <= len(pem) <= 8192:
            raise _deny()
        key = serialization.load_pem_public_key(pem.encode('ascii'))
        if not isinstance(key, rsa.RSAPublicKey) or key.key_size != 3072:
            raise _deny()
        public = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        if public in public_keys:
            raise _deny()
        public_keys.add(public)
        if scope.endswith('-publisher'):
            if scope in publishers_seen:
                raise _deny()
            publishers_seen.add(scope)
            domain = scope.removesuffix('-publisher')
            policy = publisher_policy(domain)
            _, data_path, metadata_path = reader_contract(domain)
            policies[policy] = _policy(
                _LOOKUP, (metadata_path, ('read',)), (data_path, ('create', 'read')),
                ('auth/token/revoke-self', ('update',)),
            )
            enrollment = storage_publisher_enrollment(scope=domain, cluster_id=cluster_id, public_key=key)
        else:
            policy, data_path, metadata_path = reader_contract(scope)
            policies[policy] = _policy(_LOOKUP, (metadata_path, ('read',)), (data_path, ('read',)))
            enrollment = reader_workload_enrollment(scope=scope, cluster_id=cluster_id, public_key=key)
        enrollments.append(enrollment)
    for name, policy in policies.items():
        path = '/v1/sys/policies/acl/' + name
        actual = _data(transport, token, path)
        if actual is None:
            pending.append((path, {'policy': policy}))
        elif not _policy_matches(actual, policy):
            raise _deny()
    for enrollment in enrollments:
        mount = '/v1/auth/' + enrollment.mount
        config_path = mount + '/config'
        role_path = mount + '/role/' + enrollment.role
        current = mounts.get(enrollment.mount + '/')
        if current is None:
            pending.extend([
                ('/v1/sys/auth/' + enrollment.mount, {'type': 'jwt'}),
                (config_path, enrollment.config),
                (role_path, enrollment.role_config),
            ])
        elif current.get('type') != 'jwt':
            raise _deny()
        else:
            for path, expected in ((config_path, enrollment.config), (role_path, enrollment.role_config)):
                actual = _data(transport, token, path)
                if actual is None or any(actual.get(k) != v for k, v in expected.items()):
                    raise _deny()
    for path, payload in pending:
        _require_current_cluster(transport, cluster_id=cluster_id)
        _write(transport, token, path, payload)
    for name, policy in policies.items():
        actual = _data(transport, token, '/v1/sys/policies/acl/' + name)
        if actual is None or not _policy_matches(actual, policy):
            raise _deny()
    for enrollment in enrollments:
        mount = '/v1/auth/' + enrollment.mount
        config = _data(transport, token, mount + '/config')
        role = _data(transport, token, mount + '/role/' + enrollment.role)
        if config is None or role is None:
            raise _deny()
        if any(config.get(k) != v for k, v in enrollment.config.items()) or any(
            role.get(k) != v for k, v in enrollment.role_config.items()
        ):
            raise _deny()
        if any(config.get(k) not in (None, '', [], {}) for k in (
            'oidc_discovery_url', 'jwks_url', 'jwks_pairs', 'default_role', 'provider_config',
        )) or any(role.get(k) not in (None, '', [], {}) for k in (
            'groups_claim', 'claim_mappings', 'cel_program', 'token_bound_cidrs',
        )):
            raise _deny()
        status, response = transport._request(mount + '/role', method='LIST', token=token)
        if status != 200 or response.get('data', {}).get('keys') != [enrollment.role]:
            raise _deny()
    _require_current_cluster(transport, cluster_id=cluster_id)
    return len(enrollments)


def retire_initial_root(cluster_id: str, token: str) -> None:
    """Retire installer authority only after committed native runtime login works."""
    transport = _transport(cluster_id)
    row = _registered(cluster_id)
    if row is None or row.auth_mount not in (REGISTRATION_JWT_MOUNT, REGISTRATION_AUTH_MOUNT):
        raise _deny()
    if row.auth_mount == REGISTRATION_AUTH_MOUNT:
        _require_native_registration_role(transport, token)
    verify_registered_internal(cluster_id)
    authority = _data(transport, token, '/v1/auth/token/lookup-self')
    if authority is None or authority.get('policies') != ['root']:
        raise _deny()
    _write(transport, token, '/v1/auth/token/revoke-self', {})
    code, _ = transport._request('/v1/auth/token/lookup-self', token=token)
    if code != 403:
        raise _deny()
    verify_registered_internal(cluster_id)


def _retire_registration_secret(
    transport: KV2HTTPTransport, token: str, role_path: str, secret_id: str, *, cluster_id: str
) -> bool:
    """Best-effort exact retirement; failure must not undo a committed identity."""
    try:
        _require_current_cluster(transport, cluster_id=cluster_id)
        code, _ = transport._request(
            role_path + '/secret-id/destroy', method='POST', token=token,
            payload={'secret_id': secret_id},
        )
        # An already-expired SecretID may be absent. Only a successful exact
        # destroy or authoritative exact absence is retirement evidence. Do not
        # interpret arbitrary error text or a failed lookup as expiry.
        if code in (200, 204):
            return True
        if code != 404:
            return False
        _require_current_cluster(transport, cluster_id=cluster_id)
        lookup_code, _ = transport._request(
            role_path + '/secret-id/lookup', method='POST', token=token,
            payload={'secret_id': secret_id},
        )
        return lookup_code == 404
    except Exception:
        return False


def rotate_registration(cluster_id: str, token: str, *, server_recovery: bool = False) -> tuple[int, bool]:
    """Replace the scoped registration SecretID without replacing canonical identity.

    This explicit operator recovery operation also works when the old SecretID has
    expired. The new credential is proved before its encrypted DB commit;
    retirement of the old native SecretID follows the commit.
    """
    if server_recovery:
        if local_provider_enabled() or not internal_provider_enabled():
            raise _deny()
    elif not local_provider_enabled():
        raise _deny()
    transport = _transport(cluster_id)
    authority = _data(transport, token, '/v1/auth/token/lookup-self')
    if authority is None or authority.get('policies') != ['root'] or _plan(transport, token):
        raise _deny()
    role_path = f'/v1/auth/{REGISTRATION_MOUNT}/role/{REGISTRATION_ROLE}'
    new_secret: str | None = None
    commit_attempted = False
    try:
        row = _registered(cluster_id, lock=True)
        if row is None or row.auth_mount != REGISTRATION_MOUNT:
            raise _deny()
        previous = connection_values(row)
        role = _data(transport, token, role_path + '/role-id')
        if role is None or role.get('role_id') != previous.role_id:
            raise _deny()
        _require_current_cluster(transport, cluster_id=cluster_id)
        code, body = transport._request(role_path + '/secret-id', method='POST', token=token, payload={})
        data = body.get('data')
        secret = data.get('secret_id') if code == 200 and isinstance(data, dict) else None
        if not isinstance(secret, str) or not secret or secret == previous.secret_id:
            raise _deny()
        new_secret = secret
        updated = replace(previous, secret_id=new_secret)
        _verify_registration_policy(updated)
        verify_connection(updated)
        identity = row.integration_instance_id
        row.secret_id = new_secret
        row.integration_instance.last_checked_at = datetime.now(UTC)
        stage_operational_activity(
            user_id=None,
            event_type='openbao_registration_secret_rotated',
            status='success',
            title='OpenBao registration credential replaced',
            message='Exact scoped registration verified; canonical identity retained.',
            metadata={'integration_instance_id': identity, 'provider': 'openbao', 'ownership': 'internal'},
            delivery_policy='audit_only',
        )
        commit_attempted = True
        db.session.commit()
    except Exception:
        # A failed commit acknowledgement may still have committed. Do not
        # revoke a possibly active replacement in that ambiguous state.
        db.session.rollback()
        if new_secret is not None and not commit_attempted:
            _retire_registration_secret(transport, token, role_path, new_secret, cluster_id=cluster_id)
        raise
    retired = _retire_registration_secret(
        transport, token, role_path, previous.secret_id, cluster_id=cluster_id,
    )
    return identity, retired
