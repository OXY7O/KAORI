"""Mint short-lived native SSH task tokens using an already scoped installer identity."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from app.bootstrap import ssh_credential_enrollment as enrollment
from app.common.secret_provider_contracts import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap as native

_TTL = 120


@dataclass(frozen=True, slots=True)
class TaskIssuerPlan:
    name: str
    policy: str
    roles: dict[str, dict[str, object]]
    policies: dict[str, str]


def _deny() -> SecretProviderError:
    return SecretProviderError('Exact SSH task issuer is not qualified; preserve installer evidence.')


def issuer_plan(scope: enrollment.SSHEnrollmentScope) -> TaskIssuerPlan:
    """Render approved ACL/role objects for the deployment control plane; never install them."""
    policies = dict(enrollment.enrollment_policies(scope).values())
    name = f'kaori-ssh-{scope.record_id}-issuer'
    roles: dict[str, dict[str, object]] = {
        policy: {
            'allowed_policies': [policy],
            'disallowed_policies': ['default'],
            'orphan': False,
            'renewable': False,
            'token_no_default_policy': True,
            'token_explicit_max_ttl': _TTL,
            'token_type': 'service',
        }
        for policy in policies
    }
    policy = native._policy(
        ('auth/token/lookup-self', ('read',)),
        ('auth/token/revoke-self', ('update',)),
        ('sys/policies/acl/' + name, ('read',)),
        *((f'sys/policies/acl/{role}', ('read',)) for role in roles),
        *((f'auth/token/roles/{role}', ('read',)) for role in roles),
        *((f'auth/token/create/{role}', ('update',)) for role in roles),
    )
    return TaskIssuerPlan(name, policy, roles, policies)


def _check_role(transport: native.KV2HTTPTransport, token: str, plan: TaskIssuerPlan, role: str) -> None:
    current = native._data(transport, token, '/v1/auth/token/roles/' + role)
    policy = native._data(transport, token, '/v1/sys/policies/acl/' + role)
    if (
        current is None
        or current.get('name') != role
        or policy is None
        or not native._policy_matches(policy, plan.policies[role])
        or any(
            type(current.get(key)) is not type(value) or current[key] != value
            for key, value in plan.roles[role].items()
        )
        or any(
            current.get(key) not in (None, [], '')
            for key in (
                'allowed_policies_glob',
                'disallowed_policies_glob',
                'allowed_entity_aliases',
                'token_bound_cidrs',
                'path_suffix',
                'token_audience',
            )
        )
        or any(
            current.get(key) not in (None, 0, False)
            for key in ('period', 'token_period', 'token_num_uses', 'token_strictly_bind_ip')
        )
        or current.get('explicit_max_ttl') not in (None, 0, _TTL)
    ):
        raise _deny()


def with_issued_task_tokens(
    scope: enrollment.SSHEnrollmentScope,
    *,
    transport: native.KV2HTTPTransport,
    issuer_token: str,
    authority_current: Callable[[], bool],
    run: Callable[[str, str], enrollment.SSHEnrollmentReceipt],
) -> enrollment.SSHEnrollmentReceipt:
    """Use exact non-orphan token roles, with no root or arbitrary token creation.

    The custodian owns initial policy/role provisioning. The signed intake must
    stay valid throughout the operation. An already-qualified issuer is always
    retired; parent revocation also covers a child whose creation was ambiguous.
    """
    try:
        if transport.endpoint != native.ENDPOINT or transport.namespace or not enrollment._token_format(issuer_token):
            raise _deny()
        plan = issuer_plan(scope)
        native._require_current_cluster(transport, cluster_id=scope.cluster_id)
        enrollment._qualify_token(transport, issuer_token, (plan.name, plan.policy))
        children = []
        try:
            enrollment._current(scope, authority_current)
            for role in plan.roles:
                _check_role(transport, issuer_token, plan, role)
            for role in plan.roles:
                enrollment._current(scope, authority_current)
                native._require_current_cluster(transport, cluster_id=scope.cluster_id)
                _check_role(transport, issuer_token, plan, role)
                remaining = int((scope.expires_at - datetime.now(UTC)).total_seconds())
                if remaining < 1:
                    raise _deny()
                ttl = min(_TTL, remaining)
                status, response = transport._request(
                    '/v1/auth/token/create/' + role,
                    method='POST',
                    token=issuer_token,
                    payload={'policies': [role], 'no_default_policy': True, 'renewable': False, 'ttl': f'{ttl}s'},
                )
                auth = response.get('auth')
                if (
                    status != 200
                    or not isinstance(auth, dict)
                    or auth.get('token_policies') != [role]
                    or auth.get('identity_policies') not in (None, [])
                    or auth.get('renewable') is not False
                    or type(auth.get('lease_duration')) is not int
                    or not 0 < auth['lease_duration'] <= ttl
                ):
                    raise _deny()
                token = auth.get('client_token')
                if (
                    not isinstance(token, str)
                    or not enrollment._token_format(token)
                    or token in (*children, issuer_token)
                ):
                    raise _deny()
                children.append(token)
                enrollment._qualify_token(transport, token, (role, plan.policies[role]))
                child = native._data(transport, token, '/v1/auth/token/lookup-self')
                if child is None or child.get('orphan') is not False:
                    raise _deny()
            enrollment._current(scope, authority_current)
            result = run(children[0], children[1])
        finally:
            enrollment._retire(transport, scope, [issuer_token])
            if any(transport._request('/v1/auth/token/lookup-self', token=token)[0] != 403 for token in children):
                raise _deny()
        enrollment._current(scope, authority_current)
        if (
            not isinstance(result, enrollment.SSHEnrollmentReceipt)
            or result.record_id != scope.record_id
            or result.version != 1
            or result.execution_authorized is not False
        ):
            raise _deny()
        return result
    except Exception:
        raise _deny() from None


def bootstrap_ssh_issuer(
    scope: enrollment.SSHEnrollmentScope,
    *,
    transport: native.KV2HTTPTransport,
    bootstrap_root: str,
    authority_current: Callable[[], bool],
    run: Callable[[str, str], enrollment.SSHEnrollmentReceipt],
) -> enrollment.SSHEnrollmentReceipt:
    """Delegate one approved SSH task during a native bootstrap or recovery ceremony.

    Only the outer installer owns the ephemeral root identity and its retirement.
    Never return it or pass it to the credential task. On uncertain results keep
    exact temporary objects for audit and do not silently reconcile or overwrite.
    """
    try:
        if transport.endpoint != native.ENDPOINT or transport.namespace or not enrollment._token_format(bootstrap_root):
            raise _deny()
        plan = issuer_plan(scope)
        enrollment._current(scope, authority_current)
        native._require_current_cluster(transport, cluster_id=scope.cluster_id)
        root_identity = native._data(transport, bootstrap_root, '/v1/auth/token/lookup-self')
        if (
            root_identity is None
            or root_identity.get('policies') != ['root']
            or root_identity.get('identity_policies') not in (None, [])
        ):
            raise _deny()
        native._verify_internal_audit(native._read_metadata(transport, bootstrap_root, '/v1/sys/audit'))
        mount = native._read_metadata(transport, bootstrap_root, '/v1/sys/mounts').get('kaori-automation/')
        if not isinstance(mount, dict) or not native._mount_matches(mount, kv=True):
            raise _deny()
        policies = plan.policies | {plan.name: plan.policy}
        operations: list[tuple[str, dict[str, object]]] = [
            (f'/v1/sys/policies/acl/{name}', {'policy': rules}) for name, rules in policies.items()
        ]
        operations.extend((f'/v1/auth/token/roles/{name}', role) for name, role in plan.roles.items())
        if any(native._data(transport, bootstrap_root, path) is not None for path, _ in operations):
            raise _deny()
        # No overwrites: the native qualification lock is owned by the caller.
        # Check the exact target and absence again immediately before creating.
        for path, value in operations:
            enrollment._current(scope, authority_current)
            native._require_current_cluster(transport, cluster_id=scope.cluster_id)
            if native._data(transport, bootstrap_root, path) is not None:
                raise _deny()
            native._write(transport, bootstrap_root, path, value)
        for name in plan.roles:
            _check_role(transport, bootstrap_root, plan, name)
        self_policy = native._data(transport, bootstrap_root, '/v1/sys/policies/acl/' + plan.name)
        if self_policy is None or not native._policy_matches(self_policy, plan.policy):
            raise _deny()
        enrollment._current(scope, authority_current)
        native._require_current_cluster(transport, cluster_id=scope.cluster_id)
        ttl = min(180, int((scope.expires_at - datetime.now(UTC)).total_seconds()))
        if ttl < 1:
            raise _deny()
        status, response = transport._request(
            '/v1/auth/token/create',
            token=bootstrap_root,
            method='POST',
            payload={
                'policies': [plan.name],
                'no_default_policy': True,
                'renewable': False,
                'type': 'service',
                'ttl': f'{ttl}s',
                'explicit_max_ttl': f'{ttl}s',
            },
        )
        auth = response.get('auth')
        if (
            status != 200
            or not isinstance(auth, dict)
            or auth.get('token_policies') != [plan.name]
            or auth.get('renewable') is not False
            or auth.get('identity_policies') not in (None, [])
            or type(auth.get('lease_duration')) is not int
            or not 0 < auth['lease_duration'] <= ttl
        ):
            raise _deny()
        child = auth.get('client_token')
        if not isinstance(child, str) or not enrollment._token_format(child) or child == bootstrap_root:
            raise _deny()
        result = with_issued_task_tokens(
            scope,
            transport=transport,
            issuer_token=child,
            authority_current=authority_current,
            run=run,
        )
        for name in plan.roles:
            _check_role(transport, bootstrap_root, plan, name)
        for name, rules in policies.items():
            current = native._data(transport, bootstrap_root, '/v1/sys/policies/acl/' + name)
            if current is None or not native._policy_matches(current, rules):
                raise _deny()
        # Only remove exact objects created by this successfully retired ceremony.
        for path, _ in reversed(operations):
            enrollment._current(scope, authority_current)
            native._require_current_cluster(transport, cluster_id=scope.cluster_id)
            deleted, _ = transport._request(path, token=bootstrap_root, method='DELETE')
            if deleted != 204 or native._data(transport, bootstrap_root, path) is not None:
                raise _deny()
        return result
    except Exception:
        raise _deny() from None
