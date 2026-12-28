"""Separate exact-version native material broker (#5204/#5186).

Persistent installation plan is source only. A protected deployment authority
must approve and install the exact public workload identity and ACL/role; a
short-lived service issuer has no material or renewal path. Each worker
attempt obtains one child token limited to the current signed deadline.
No live caller, credential grant, generic token creation or root fallback.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from hashlib import sha256
from uuid import UUID

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.common.credential_version_proof import canonical_statement
from app.common.secret_provider_contracts import SecretProviderError, SSHCredentialMaterial
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, KV2TransportPolicy
from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap as native
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import OpenBaoClient
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    WorkloadEnrollment,
    _enrollment,
    _protected_runtime_key,
    _runtime_login,
)
from app.secrets_pki.native_credential_reader import (
    NativeCredentialSelection,
    _paths,
    _qualify_token,
    _read_exact_native_ssh_credential,
)

_PARENT_TTL = 120
_CHILD_TTL = 60
_IDENTITY = '/run/kaori/ssh-material-broker/identity.pem'


@dataclass(frozen=True, slots=True, repr=False)
class MaterialBrokerPlan:
    project: str
    authority: str
    parent_policy: str
    parent_acl: str
    child_policy: str
    child_acl: str
    child_role: dict[str, object]


def _deny() -> SecretProviderError:
    return SecretProviderError('Scoped SSH material broker is unavailable or unqualified.')


def material_broker_plan(selection: NativeCredentialSelection, *, project: str) -> MaterialBrokerPlan:
    try:
        match = re.fullmatch(r'kaori-dev-fresh-vscode-([a-f0-9]{16})', project)
        deployment = selection.deployment
        credential = selection.selector.credential
        if (
            match is None
            or selection.selector.provider_key != 'openbao'
            or deployment.transit.endpoint != 'https://secret-store:8200'
            or deployment.transit.namespace != ''
            or credential.provider_namespace != ''
            or credential.mount != 'kaori-automation'
            or not selection.path.startswith('ssh-enrollment/')
            or str(UUID(selection.path.removeprefix('ssh-enrollment/')))
            != selection.path.removeprefix('ssh-enrollment/')
            or type(credential.version) is not int
            or credential.version <= 0
        ):
            raise _deny()
        metadata, data, child = _paths(selection)
        digest = child.removeprefix('kaori-ssh-read-')
        if re.fullmatch(r'[a-f0-9]{64}', digest) is None:
            raise _deny()
        parent = 'kaori-ssh-broker-' + digest
        authority = f'worker-{match.group(1)}-ssh-broker-{digest[:32]}'
        parent_acl = native._policy(
            ('auth/token/lookup-self', ('read',)),
            ('auth/token/revoke-self', ('update',)),
            ('sys/policies/acl/' + parent, ('read',)),
            ('sys/policies/acl/' + child, ('read',)),
            ('auth/token/roles/' + child, ('read',)),
            ('auth/token/create/' + child, ('update',)),
        )
        # OpenBao 2.7.3 native qualification independently verifies that
        # omitted/wrong version query parameters are rejected by this policy.
        child_acl = (
            native._policy(
                ('auth/token/lookup-self', ('read',)),
                ('auth/token/revoke-self', ('update',)),
                ('sys/capabilities-self', ('update',)),
                ('sys/policies/acl/' + child, ('read',)),
                (metadata, ('read',)),
            )
            + f'path "{data}" {{ capabilities = ["read"] required_parameters = ["version"] allowed_parameters = {{"version" = ["{credential.version}"]}} }}\n'
        )
        role = {
            'allowed_policies': [child],
            'disallowed_policies': ['default'],
            'orphan': False,
            'renewable': False,
            'token_no_default_policy': True,
            'token_explicit_max_ttl': _CHILD_TTL,
            'token_type': 'service',
        }
        return MaterialBrokerPlan(project, authority, parent, parent_acl, child, child_acl, role)
    except Exception:
        raise _deny() from None


def material_broker_enrollment(
    plan: MaterialBrokerPlan, *, cluster_id: str, public_key: rsa.RSAPublicKey
) -> WorkloadEnrollment:
    if (
        type(plan) is not MaterialBrokerPlan
        or not isinstance(public_key, rsa.RSAPublicKey)
        or public_key.key_size != 3072
    ):
        raise _deny()
    enrollment = _enrollment(
        authority=plan.authority, cluster_id=cluster_id, key=public_key, role='broker', policy=plan.parent_policy
    )
    return replace(
        enrollment,
        role_config={
            **enrollment.role_config,
            'token_type': 'service',
            'token_ttl': _PARENT_TTL,
            'token_max_ttl': _PARENT_TTL,
            'token_explicit_max_ttl': _PARENT_TTL,
        },
    )


def _install_fingerprint(plan: MaterialBrokerPlan, cluster: str, enrollment: WorkloadEnrollment) -> str:
    return sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.ssh_material_broker_install.v1',
                'project': plan.project,
                'cluster': cluster,
                'parent_policy': plan.parent_policy,
                'parent_acl': plan.parent_acl,
                'child_policy': plan.child_policy,
                'child_acl': plan.child_acl,
                'child_role': plan.child_role,
                'mount': enrollment.mount,
                'role': enrollment.role,
                'config': enrollment.config,
                'role_config': enrollment.role_config,
            }
        )
    ).hexdigest()


def material_broker_install_fingerprint(
    selection: NativeCredentialSelection, *, project: str, public_key: rsa.RSAPublicKey
) -> str:
    """Prepare the exact public deployment decision without a provider connection."""
    plan = material_broker_plan(selection, project=project)
    cluster = selection.deployment.transit.cluster_id
    enrollment = material_broker_enrollment(plan, cluster_id=cluster, public_key=public_key)
    return _install_fingerprint(plan, cluster, enrollment)


def _check_role(transport, token, plan):
    role = native._data(transport, token, '/v1/auth/token/roles/' + plan.child_policy)
    policy = native._data(transport, token, '/v1/sys/policies/acl/' + plan.child_policy)
    if (
        role is None
        or role.get('name') != plan.child_policy
        or policy is None
        or not native._policy_matches(policy, plan.child_acl)
        or any(type(role.get(k)) is not type(v) or role[k] != v for k, v in plan.child_role.items())
        or any(
            role.get(k) not in (None, [], '')
            for k in (
                'allowed_policies_glob',
                'disallowed_policies_glob',
                'allowed_entity_aliases',
                'token_bound_cidrs',
                'path_suffix',
                'token_audience',
            )
        )
        or any(
            role.get(k) not in (None, 0, False)
            for k in ('period', 'token_period', 'token_num_uses', 'token_strictly_bind_ip')
        )
        or role.get('explicit_max_ttl') not in (None, 0, _CHILD_TTL)
    ):
        raise _deny()


def reconcile_material_broker_install(
    selection: NativeCredentialSelection,
    *,
    project: str,
    public_key: rsa.RSAPublicKey,
    transport: KV2HTTPTransport,
    bootstrap_root: str,
    authority_current: Callable[[str], bool],
) -> str:
    """Classify an explicitly resumed initial install by exact metadata only.

    Absence permits the existing create-only installer to qualify independently;
    complete requires exact readback. Partial, conflicting or unknown states
    are refused without writes, rotation, fallback, or material access.
    """
    try:
        plan = material_broker_plan(selection, project=project)
        cluster = selection.deployment.transit.cluster_id
        enrollment = material_broker_enrollment(plan, cluster_id=cluster, public_key=public_key)
        approved = _install_fingerprint(plan, cluster, enrollment)

        def current():
            if authority_current(approved) is not True:
                raise _deny()
            native._require_current_cluster(transport, cluster_id=cluster)

        root = native._data(transport, bootstrap_root, '/v1/auth/token/lookup-self')
        if (
            transport.endpoint != native.ENDPOINT
            or transport.namespace
            or root is None
            or root.get('policies') != ['root']
            or root.get('identity_policies') not in (None, [])
        ):
            raise _deny()
        current()
        native._verify_internal_audit(native._read_metadata(transport, bootstrap_root, '/v1/sys/audit'))
        mount = native._read_metadata(transport, bootstrap_root, '/v1/sys/mounts').get('kaori-automation/')
        if not isinstance(mount, dict) or not native._mount_matches(mount, kv=True):
            raise _deny()
        mounts = native._read_metadata(transport, bootstrap_root, '/v1/sys/auth')
        present = (
            enrollment.mount + '/' in mounts,
            *(
                native._data(transport, bootstrap_root, path) is not None
                for path in (
                    '/v1/auth/token/roles/' + plan.child_policy,
                    '/v1/sys/policies/acl/' + plan.parent_policy,
                    '/v1/sys/policies/acl/' + plan.child_policy,
                )
            ),
        )
        if not any(present):
            current()
            return 'absent'
        if not all(present) or mounts[enrollment.mount + '/'].get('type') != 'jwt':
            raise _deny()
        _check_role(transport, bootstrap_root, plan)
        native._verify_runtime_reader_enrollment(
            transport,
            bootstrap_root,
            {plan.parent_policy: plan.parent_acl, plan.child_policy: plan.child_acl},
            [enrollment],
        )
        current()
        return 'complete'
    except Exception:
        raise _deny() from None


def install_material_broker(
    selection: NativeCredentialSelection,
    *,
    project: str,
    public_key: rsa.RSAPublicKey,
    transport: KV2HTTPTransport,
    bootstrap_root: str,
    authority_current: Callable[[str], bool],
) -> MaterialBrokerPlan:
    """Initial provider-owner ceremony only; no private key, token, signing or read."""
    try:
        plan = material_broker_plan(selection, project=project)
        cluster = selection.deployment.transit.cluster_id
        root = native._data(transport, bootstrap_root, '/v1/auth/token/lookup-self')
        if (
            transport.endpoint != native.ENDPOINT
            or transport.namespace
            or root is None
            or root.get('policies') != ['root']
            or root.get('identity_policies') not in (None, [])
        ):
            raise _deny()
        native._require_current_cluster(transport, cluster_id=cluster)
        native._verify_internal_audit(native._read_metadata(transport, bootstrap_root, '/v1/sys/audit'))
        mount = native._read_metadata(transport, bootstrap_root, '/v1/sys/mounts').get('kaori-automation/')
        if not isinstance(mount, dict) or not native._mount_matches(mount, kv=True):
            raise _deny()
        enrollment = material_broker_enrollment(plan, cluster_id=cluster, public_key=public_key)
        mounts = native._read_metadata(transport, bootstrap_root, '/v1/sys/auth')
        role_path = '/v1/auth/token/roles/' + plan.child_policy
        parent_path = '/v1/sys/policies/acl/' + plan.parent_policy
        child_path = '/v1/sys/policies/acl/' + plan.child_policy
        # Existing exact enrollment is deliberately not overwritten. Recovery
        # and renewal are separate from first creation.
        if enrollment.mount + '/' in mounts or any(
            native._data(transport, bootstrap_root, path) is not None for path in (role_path, parent_path, child_path)
        ):
            raise _deny()
        approved_fingerprint = _install_fingerprint(plan, cluster, enrollment)

        def current():
            if authority_current(approved_fingerprint) is not True:
                raise _deny()
            native._require_current_cluster(transport, cluster_id=cluster)

        def write(path, value):
            current()
            native._write(transport, bootstrap_root, path, value)

        current()
        for path, value in (
            (parent_path, {'policy': plan.parent_acl}),
            (child_path, {'policy': plan.child_acl}),
            (role_path, plan.child_role),
        ):
            if native._data(transport, bootstrap_root, path) is not None:
                raise _deny()
            write(path, value)
        if enrollment.mount + '/' in native._read_metadata(transport, bootstrap_root, '/v1/sys/auth'):
            raise _deny()
        write('/v1/sys/auth/' + enrollment.mount, {'type': 'jwt'})
        mount = '/v1/auth/' + enrollment.mount
        write(mount + '/config', enrollment.config)
        write(mount + '/role/' + enrollment.role, enrollment.role_config)
        _check_role(transport, bootstrap_root, plan)
        remaining = []
        native._plan_runtime_reader_enrollment(
            transport,
            bootstrap_root,
            native._read_metadata(transport, bootstrap_root, '/v1/sys/auth'),
            {plan.parent_policy: plan.parent_acl, plan.child_policy: plan.child_acl},
            [enrollment],
            remaining,
        )
        current()
        if remaining:
            raise _deny()
        return plan
    except Exception:
        raise _deny() from None


def acquire_material_broker_issuer(
    plan: MaterialBrokerPlan, *, cluster_id: str, expected_public_sha256: str
) -> tuple[KV2HTTPTransport, str]:
    """Only the isolated material broker mounts this separately enrolled key."""
    try:
        key = _protected_runtime_key(_IDENTITY)
        public = key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        if sha256(public).hexdigest() != expected_public_sha256:
            raise _deny()
        transport = KV2HTTPTransport(
            endpoint=native.ENDPOINT,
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
            authority=plan.authority,
            role='broker',
            policy=plan.parent_policy,
        )
        return transport, token
    except Exception:
        raise _deny() from None


def read_material_with_issuer(
    selection: NativeCredentialSelection,
    *,
    project: str,
    transport: KV2HTTPTransport,
    issuer_token: str,
    deadline: datetime,
    authority_current: Callable[[], bool],
) -> SSHCredentialMaterial:
    """Issue one exact non-orphan child, read only its version, retire the parent.

    This is a worker-memory-only operation. A canonical committed material-use
    audit plus current independently admitted worker start must be verified
    by the caller. Parent revocation covers ambiguous child creation.
    """
    try:
        plan = material_broker_plan(selection, project=project)
        cluster = selection.deployment.transit.cluster_id
        if transport.endpoint != native.ENDPOINT or transport.namespace:
            raise _deny()
        parent = native._data(transport, issuer_token, '/v1/auth/token/lookup-self')
        if (
            parent is None
            or parent.get('policies') != [plan.parent_policy]
            or parent.get('identity_policies') not in (None, [])
            or parent.get('type') != 'service'
            or type(parent.get('renewable')) is not bool
            or parent.get('explicit_max_ttl') != _PARENT_TTL
            or type(parent.get('ttl')) is not int
            or not 0 < parent['ttl'] <= _PARENT_TTL
        ):
            raise _deny()
        child = None
        result = None
        try:

            def current():
                if (
                    not datetime.now(UTC) < deadline <= selection.deployment.expires_at
                    or authority_current() is not True
                ):
                    raise _deny()
                native._require_current_cluster(transport, cluster_id=cluster)
                if datetime.now(UTC) >= deadline:
                    raise _deny()
                return True

            current()
            acl = native._data(transport, issuer_token, '/v1/sys/policies/acl/' + plan.parent_policy)
            if acl is None or not native._policy_matches(acl, plan.parent_acl):
                raise _deny()
            _check_role(transport, issuer_token, plan)
            current()
            # The independent currentness proof can take seconds. Compute the
            # bounded child TTL only after the proof and native health return.
            ttl = min(_CHILD_TTL, int((deadline - datetime.now(UTC)).total_seconds()) - 1)
            if ttl < 1:
                raise _deny()
            status, response = transport._request(
                '/v1/auth/token/create/' + plan.child_policy,
                method='POST',
                token=issuer_token,
                payload={
                    'policies': [plan.child_policy],
                    'no_default_policy': True,
                    'renewable': False,
                    'ttl': f'{ttl}s',
                },
            )
            auth = response.get('auth')
            if (
                status != 200
                or not isinstance(auth, dict)
                or auth.get('token_policies') != [plan.child_policy]
                or auth.get('identity_policies') not in (None, [])
                or auth.get('renewable') is not False
                or type(auth.get('lease_duration')) is not int
                or not 0 < auth['lease_duration'] <= ttl
                or not isinstance(auth.get('client_token'), str)
                or auth['client_token'] == issuer_token
            ):
                raise _deny()
            child = auth['client_token']
            child_identity = native._data(transport, child, '/v1/auth/token/lookup-self')
            child_acl = native._data(transport, child, '/v1/sys/policies/acl/' + plan.child_policy)
            if (
                child_identity is None
                or child_identity.get('orphan') is not False
                or child_identity.get('type') != 'service'
                or child_acl is None
                or not native._policy_matches(child_acl, plan.child_acl)
            ):
                raise _deny()
            metadata, data, _ = _paths(selection)
            _qualify_token(
                transport, child, policy=plan.child_policy, deadline=deadline, metadata_path=metadata, data_path=data
            )
            current()
            result = _read_exact_native_ssh_credential(
                selection, token=child, deadline=deadline, operation_current=current
            )
            current()
        finally:
            native._require_current_cluster(transport, cluster_id=cluster)
            status, _ = transport._request('/v1/auth/token/revoke-self', method='POST', token=issuer_token, payload={})
            if status != 204 or transport._request('/v1/auth/token/lookup-self', token=issuer_token)[0] != 403:
                raise _deny()
            if child is not None and transport._request('/v1/auth/token/lookup-self', token=child)[0] != 403:
                raise _deny()
        if result is None or authority_current() is not True or datetime.now(UTC) >= deadline:
            raise _deny()
        return result
    except Exception:
        raise _deny() from None
