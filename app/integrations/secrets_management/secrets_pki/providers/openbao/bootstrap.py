"""Bounded create-or-compare bootstrap for the bundled local OpenBao (#5576).

Native init/unseal, recovery custody and root retirement remain operator-owned.
Only explicitly approved names may be created; no update, delete or broad KV
material access. A conflicting existing resource blocks the whole plan.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import (
    KV2HTTPTransport,
    KV2TransportPolicy,
    SecretProviderError,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import (
    OpenBaoClient,
    _read_metadata,
    _verify_internal_audit,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.native_registration import (
    REGISTRATION_AUTH_MOUNT,
    REGISTRATION_POLICY,
    TOKEN_MAX_TTL,
    TOKEN_TTL,
    registration_leaf,
    same_registration_leaf,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.native_registration import (
    REGISTRATION_ROLE as REGISTRATION_PROXY_ROLE,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.policy_contract import (
    _policy as _policy,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.policy_contract import (
    _role as _role,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.policy_contract import (
    _role_matches as _role_matches,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.openbao.service import (
    REGISTRATION_JWT_MOUNT,
    OpenBaoConnectionInput,
    connection_values,
    internal_provider_enabled,
    local_provider_enabled,
    register_native_proxy,
    verify_health,
    verify_native_registration_values,
)
from app.models.openbao import OpenBaoInstance

if TYPE_CHECKING:
    from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
        WorkloadEnrollment,
    )

ENDPOINT = 'https://secret-store:8200'
REPORT_MOUNT = 'kaori-report-approle'
REPORT_ROLE = 'kaori-report-runtime'
KV_MOUNTS = ('kaori-automation', 'kaori-config')
AUTH_MOUNTS = (REPORT_MOUNT,)


_LOOKUP = ('auth/token/lookup-self', ('read',))
_REPORT_METADATA = ('kaori-config/metadata/report-storage/s3', ('read',))
_REPORT_READ = ('kaori-config/data/report-storage/s3', ('read',))
POLICIES = {
    'kaori-inspection': _policy(
        _LOOKUP,
        ('sys/mounts', ('read',)),
        ('sys/auth', ('read',)),
        ('sys/audit', ('read', 'sudo')),
    ),
    'kaori-report-storage-read': _policy(_LOOKUP, _REPORT_METADATA, _REPORT_READ),
    'kaori-report-storage-publish': _policy(
        _LOOKUP,
        _REPORT_METADATA,
        ('kaori-config/data/report-storage/s3', ('create', 'read')),
    ),
}


ROLES = {
    (REPORT_MOUNT, REPORT_ROLE): _role('kaori-report-storage-read', report=True),
}


def _deny() -> SecretProviderError:
    return SecretProviderError('Bootstrap authority or exact existing configuration could not be qualified.')


def _transport(cluster_id: str) -> KV2HTTPTransport:
    if not internal_provider_enabled() or str(UUID(cluster_id)) != cluster_id:
        raise _deny()
    transport = KV2HTTPTransport(
        endpoint=ENDPOINT,
        policy=KV2TransportPolicy(
            provider_label=OpenBaoClient.provider_label,
            allowed_origins_env=OpenBaoClient.allowed_origins_env,
            ca_bundle_env=OpenBaoClient.ca_bundle_env,
        ),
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
    return entry.get('type') == ('kv' if kv else 'approle') and (
        not kv or (isinstance(entry.get('options'), dict) and entry['options'].get('version') == '2')
    )


def _policy_matches(data: dict[str, Any], policy: str) -> bool:
    # Accept only the exact reviewed rules, modulo surrounding whitespace.
    return isinstance(data.get('policy'), str) and data['policy'].strip() == policy.strip()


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
        or row.auth_mount != REGISTRATION_AUTH_MOUNT
        or not row.enabled
        or row.integration_instance.lifecycle_status != 'active'
        or row.provider_key != 'openbao'
        or row.adapter_key != 'openbao_http_v1'
    ):
        raise _deny()
    return row


def _verify_registration_policy(values: OpenBaoConnectionInput) -> None:
    verify_native_registration_values(values)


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
        'certificate': certificate,
        'token_policies': [REGISTRATION_POLICY],
        'token_no_default_policy': True,
        'token_type': 'service',
        'token_ttl': TOKEN_TTL,
        'token_max_ttl': TOKEN_MAX_TTL,
        'token_explicit_max_ttl': TOKEN_MAX_TTL,
        'token_period': 0,
        'token_num_uses': 0,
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
    if (
        REGISTRATION_AUTH_MOUNT + '/' in auth
        or REGISTRATION_JWT_MOUNT + '/' in auth
        or _data(transport, token, policy_path) is not None
    ):
        raise _deny()
    _require_current_cluster(transport, cluster_id=cluster_id)
    _write(transport, token, policy_path, {'policy': _policy(_LOOKUP, ('auth/token/renew-self', ('update',)))})
    _require_current_cluster(transport, cluster_id=cluster_id)
    _write(transport, token, '/v1/sys/auth/' + REGISTRATION_AUTH_MOUNT, {'type': 'cert'})
    _require_current_cluster(transport, cluster_id=cluster_id)
    _write(
        transport,
        token,
        f'/v1/auth/{REGISTRATION_AUTH_MOUNT}/certs/{REGISTRATION_PROXY_ROLE}',
        _native_registration_role_payload(certificate),
    )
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
    if (
        role is None
        or not _role_matches_native_registration(role)
        or not same_registration_leaf(role['certificate'], registration_leaf())
    ):
        raise _deny()
    code, body = transport._request(f'/v1/auth/{REGISTRATION_AUTH_MOUNT}/certs', method='LIST', token=token)
    if code != 200 or body.get('data', {}).get('keys') != [REGISTRATION_PROXY_ROLE]:
        raise _deny()


def _role_matches_native_registration(role: dict[str, Any]) -> bool:
    required = {
        'token_policies': [REGISTRATION_POLICY],
        'token_no_default_policy': True,
        'token_type': 'service',
        'token_ttl': TOKEN_TTL,
        'token_max_ttl': TOKEN_MAX_TTL,
        'token_explicit_max_ttl': TOKEN_MAX_TTL,
        'token_period': 0,
        'token_num_uses': 0,
    }
    return (
        all(role.get(key) == value for key, value in required.items())
        and isinstance(role.get('certificate'), str)
        and bool(role['certificate'].strip())
        and role.get('token_bound_cidrs') in (None, [])
    )


def apply_bootstrap(
    cluster_id: str,
    token: str,
    *,
    native_proxy: bool = False,
) -> tuple[int, int]:
    """Apply the qualified native Proxy bootstrap; never issue a registration credential."""
    if not native_proxy:
        raise _deny()
    transport = _transport(cluster_id)
    authority = _data(transport, token, '/v1/auth/token/lookup-self')
    if authority is None or authority.get('policies') != ['root']:
        raise _deny()
    row = _registered(cluster_id)
    _require_native_registration_role(transport, token)
    values = OpenBaoConnectionInput(
        'KAORI Internal Secret Store',
        'internal',
        ENDPOINT,
        cluster_id,
        REGISTRATION_AUTH_MOUNT,
        REGISTRATION_PROXY_ROLE,
        '',
    )
    verify_native_registration_values(values)
    pending = _plan(transport, token)
    if not local_provider_enabled() and pending:
        # Server provisioning must already have admitted the exact native objects.
        raise _deny()
    if row is not None:
        if pending or row.auth_mount != REGISTRATION_AUTH_MOUNT:
            raise _deny()
        return verify_registered_internal(cluster_id), 0
    for path, payload in pending:
        _require_current_cluster(transport, cluster_id=cluster_id)
        _write(transport, token, path, payload)
    if _plan(transport, token):
        raise _deny()
    _require_current_cluster(transport, cluster_id=cluster_id)
    _require_native_registration_role(transport, token)
    row = register_native_proxy(values)
    return row.integration_instance_id, len(pending)


def _jwt_config_readback_matches(actual: dict[str, Any], expected: dict[str, Any]) -> bool:
    """OpenBao 2.7 strips the terminal LF from PEM entries on readback."""
    for name, value in expected.items():
        stored = actual.get(name)
        if stored == value:
            continue
        if not (
            name == 'jwt_validation_pubkeys'
            and isinstance(stored, list)
            and isinstance(value, list)
            and len(stored) == len(value)
            and all(
                isinstance(written, str) and returned in (written, written.removesuffix('\n'))
                for returned, written in zip(stored, value, strict=True)
            )
        ):
            return False
    return True


def _plan_runtime_reader_enrollment(
    transport: KV2HTTPTransport,
    token: str,
    mounts: dict[str, Any],
    policies: dict[str, str],
    enrollments: list[WorkloadEnrollment],
    pending: list[tuple[str, dict[str, Any]]],
) -> None:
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
            pending.extend(
                [
                    ('/v1/sys/auth/' + enrollment.mount, {'type': 'jwt'}),
                    (config_path, enrollment.config),
                    (role_path, enrollment.role_config),
                ]
            )
        elif current.get('type') != 'jwt':
            raise _deny()
        else:
            config = _data(transport, token, config_path)
            role = _data(transport, token, role_path)
            if (
                config is None
                or role is None
                or not _jwt_config_readback_matches(config, enrollment.config)
                or any(role.get(k) != v for k, v in enrollment.role_config.items())
            ):
                raise _deny()


def _verify_runtime_reader_enrollment(
    transport: KV2HTTPTransport,
    token: str,
    policies: dict[str, str],
    enrollments: list[WorkloadEnrollment],
) -> None:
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
        if not _jwt_config_readback_matches(config, enrollment.config) or any(
            role.get(k) != v for k, v in enrollment.role_config.items()
        ):
            raise _deny()
        if any(
            config.get(k) not in (None, '', [], {})
            for k in (
                'oidc_discovery_url',
                'jwks_url',
                'jwks_pairs',
                'default_role',
                'provider_config',
            )
        ) or any(
            role.get(k) not in (None, '', [], {})
            for k in (
                'groups_claim',
                'claim_mappings',
                'cel_program',
                'token_bound_cidrs',
            )
        ):
            raise _deny()
        status, response = transport._request(mount + '/role', method='LIST', token=token)
        if status != 200 or response.get('data', {}).get('keys') != [enrollment.role]:
            raise _deny()


def enroll_runtime_readers(cluster_id: str, token: str, declarations: object) -> int:
    """Enroll exact public reader identities with transient installer authority.

    Each consumer gets an independent verification mount derived from its own
    public key. Only create-or-compare is permitted; private keys never reach
    the provider enrollment job. The caller must separately qualify delivery.
    """
    from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
        publisher_policy,
        reader_contract,
        reader_workload_enrollment,
        storage_publisher_enrollment,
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
                _LOOKUP,
                (metadata_path, ('read',)),
                (data_path, ('create', 'read')),
                ('auth/token/revoke-self', ('update',)),
            )
            enrollment = storage_publisher_enrollment(scope=domain, cluster_id=cluster_id, public_key=key)
        else:
            policy, data_path, metadata_path = reader_contract(scope)
            policies[policy] = _policy(_LOOKUP, (metadata_path, ('read',)), (data_path, ('read',)))
            enrollment = reader_workload_enrollment(scope=scope, cluster_id=cluster_id, public_key=key)
        enrollments.append(enrollment)
    _plan_runtime_reader_enrollment(transport, token, mounts, policies, enrollments, pending)
    for path, payload in pending:
        _require_current_cluster(transport, cluster_id=cluster_id)
        _write(transport, token, path, payload)
    _verify_runtime_reader_enrollment(transport, token, policies, enrollments)
    _require_current_cluster(transport, cluster_id=cluster_id)
    return len(enrollments)


def retire_initial_root(cluster_id: str, token: str) -> None:
    """Retire installer authority only after committed native runtime login works."""
    transport = _transport(cluster_id)
    row = _registered(cluster_id)
    if row is None or row.auth_mount != REGISTRATION_AUTH_MOUNT:
        raise _deny()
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
