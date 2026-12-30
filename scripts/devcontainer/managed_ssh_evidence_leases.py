"""Private two-purpose lease coordinator, not an application or worker API.

Only the future independently authorized isolated controller may call this
primitive after verifying and reserving a current exact attempt. No live
caller is installed. It returns no tokens and suppresses provider responses.
The producer callback must produce only canonical public evidence.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from app.bootstrap.ssh_material_broker import _check_role
from app.common.secret_provider_contracts import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport
from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap as native
from scripts.devcontainer.managed_ssh_evidence_failure_context import (
    cleanup_stage,
    mark_stage,
    preserve_success_stage,
)
from scripts.devcontainer.managed_ssh_evidence_plan import EvidenceRole, ManagedEvidencePlan


def _deny() -> SecretProviderError:
    return SecretProviderError('Managed SSH evidence attempt is unavailable or unqualified.')


def _token(value: object) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 4096 and all(33 <= ord(c) <= 126 for c in value)


def _with_managed_evidence_children(
    *,
    transport: KV2HTTPTransport,
    plan: ManagedEvidencePlan,
    cluster: str,
    deadline: datetime,
    authority_current: Callable[[], bool],
    login: Callable[[EvidenceRole], str],
    produce: Callable[[str, str, Callable[[], bool]], bytes],
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> bytes:
    """Two exact child leases; independently recheck and retire both parents.

    The login adapter must return a handle immediately on successful login so
    this scope can retire it even if subsequent qualifications fail. An
    ambiguous login is a stopped attempt, not an automatic retry. Native parent
    max TTL is 120 seconds and all child leases expire in at most 60 seconds.
    """
    parents: list[str] = []
    children: list[tuple[str, str]] = []
    try:
        if (
            type(plan) is not ManagedEvidencePlan
            or tuple(r.purpose for r in plan.roles) != ('sign', 'inspect')
            or transport.endpoint != native.ENDPOINT
            or transport.namespace
        ):
            raise _deny()
        last = clock()

        @preserve_success_stage
        def current() -> bool:
            nonlocal last
            mark_stage('attempt-current')
            now = clock()
            if now < last or not now < deadline or authority_current() is not True:
                raise _deny()
            mark_stage('native-cluster')
            native._require_current_cluster(transport, cluster_id=cluster)
            observed = clock()
            if not now <= observed < deadline:
                raise _deny()
            last = observed
            return True

        result = None
        operation_finished = False
        try:
            for role in plan.roles:
                current()
                mark_stage('role-parent')
                parent = login(role)
                if not _token(parent) or parent in parents:
                    raise _deny()
                parents.append(parent)
                mark_stage('parent-policy')
                principal = native._data(transport, parent, '/v1/auth/token/lookup-self')
                acl = native._data(transport, parent, '/v1/sys/policies/acl/' + role.parent_policy)
                if (
                    principal is None
                    or principal.get('policies') != [role.parent_policy]
                    or principal.get('identity_policies') not in (None, [])
                    or principal.get('type') != 'service'
                    or type(principal.get('renewable')) is not bool
                    or principal.get('explicit_max_ttl') != 120
                    or type(principal.get('ttl')) is not int
                    or not 0 < principal['ttl'] <= 120
                    or acl is None
                    or not native._policy_matches(acl, role.parent_acl)
                ):
                    raise _deny()
                _check_role(transport, parent, role)
                current()
                mark_stage('child-ttl')
                ttl = min(60, principal['ttl'], int((deadline - clock()).total_seconds()) - 1)
                if ttl < 1:
                    raise _deny()
                mark_stage('child-issue')
                status, response = transport._request(
                    '/v1/auth/token/create/' + role.child_policy,
                    method='POST',
                    token=parent,
                    payload={
                        'policies': [role.child_policy],
                        'no_default_policy': True,
                        'renewable': False,
                        'ttl': f'{ttl}s',
                        'explicit_max_ttl': f'{ttl}s',
                    },
                )
                auth = response.get('auth')
                child = auth.get('client_token') if isinstance(auth, dict) else None
                if _token(child) and child not in parents and all(child != existing for _, existing in children):
                    children.append((parent, child))
                else:
                    raise _deny()
                if (
                    status != 200
                    or auth.get('token_policies') != [role.child_policy]
                    or auth.get('identity_policies') not in (None, [])
                    or auth.get('renewable') is not False
                    or type(auth.get('lease_duration')) is not int
                    or not 0 < auth['lease_duration'] <= ttl
                ):
                    raise _deny()
                mark_stage('child-readback')
                identity = native._data(transport, child, '/v1/auth/token/lookup-self')
                if (
                    identity is None
                    or identity.get('policies') != [role.child_policy]
                    or identity.get('identity_policies') not in (None, [])
                    or identity.get('orphan') is not False
                    or identity.get('type') != 'service'
                    or identity.get('renewable') is not False
                    or identity.get('explicit_max_ttl') != ttl
                    or type(identity.get('ttl')) is not int
                    or not 0 < identity['ttl'] <= ttl
                ):
                    raise _deny()
                current()
            mark_stage('transit-prepare')
            result = produce(children[0][1], children[1][1], current)
            current()
            operation_finished = True
        finally:
            with cleanup_stage(preserve=not operation_finished):
                mark_stage('parent-retirement')
                retired = True
                for parent in reversed(parents):
                    try:
                        native._require_current_cluster(transport, cluster_id=cluster)
                        status, _ = transport._request(
                            '/v1/auth/token/revoke-self', method='POST', token=parent, payload={}
                        )
                        if status != 204 or transport._request('/v1/auth/token/lookup-self', token=parent)[0] != 403:
                            raise _deny()
                        for owner, child in children:
                            if (
                                owner == parent
                                and transport._request('/v1/auth/token/lookup-self', token=child)[0] != 403
                            ):
                                raise _deny()
                    except Exception:
                        # A failure to retire one parent must not prevent retirement
                        # of its independently authenticated counterpart.
                        retired = False
                if not retired:
                    raise _deny()
        if type(result) is not bytes or not result or not current():
            raise _deny()
        return result
    except Exception:
        raise _deny() from None
