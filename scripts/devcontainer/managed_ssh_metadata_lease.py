"""Private isolated metadata-only parent/child lifecycle.

Never returns a credential or provider response. The collector callback is
the existing protected metadata-only writer, not a generic web or worker
callback. Exact currentness and retirement are required, including failure
and ambiguous child issuance; no automatic retry.
"""

from datetime import UTC, datetime

from cryptography.hazmat.primitives.asymmetric import rsa

from app.common.secret_provider_contracts import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap as native
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    _assertion,
    _identity,
)
from scripts.devcontainer.managed_ssh_evidence_identity_job import retire_parent
from scripts.devcontainer.managed_ssh_evidence_install import _public_pin
from scripts.devcontainer.managed_ssh_metadata_install import check_metadata_role
from scripts.devcontainer.managed_ssh_metadata_plan import CHILD_TTL, PARENT_TTL, verify_metadata_permit


def _deny():
    return SecretProviderError('Managed SSH metadata collection refused; preserve target.')


def _token(value):
    return isinstance(value, str) and 0 < len(value) <= 4096 and all(33 <= ord(c) <= 126 for c in value)


def with_metadata_child(
    *, issuer, receipt, key, raw, pin, transport, authority_current, deadline, collect, clock=lambda: datetime.now(UTC)
):
    parent = None
    child = None
    try:
        if (
            not isinstance(key, rsa.RSAPrivateKey)
            or key.key_size != 3072
            or transport.endpoint != native.ENDPOINT
            or transport.namespace
        ):
            raise _deny()
        public_pin = _public_pin(key.public_key())
        last = clock()
        if not last < deadline <= issuer.expires_at or (deadline - last).total_seconds() > PARENT_TTL:
            raise _deny()
        permit = verify_metadata_permit(raw, pin, issuer, receipt, public_pin, now=last)
        plan = permit.plan

        def current():
            nonlocal last
            observed = clock()
            if (
                not last <= observed < deadline
                or authority_current() is not True
                or verify_metadata_permit(raw, pin, issuer, receipt, public_pin, now=observed) != permit
            ):
                raise _deny()
            native._require_current_cluster(transport, cluster_id=issuer.cluster_id)
            last = clock()
            if not observed <= last < deadline:
                raise _deny()
            return True

        result = None
        try:
            current()
            mount, _, _ = _identity(plan.authority, issuer.cluster_id)
            assertion = _assertion(authority=plan.authority, cluster_id=issuer.cluster_id, key=key)
            status, response = transport._request(
                '/v1/auth/' + mount + '/login', method='POST', payload={'role': 'collector', 'jwt': assertion}
            )
            auth = response.get('auth')
            if isinstance(auth, dict) and _token(auth.get('client_token')):
                parent = auth['client_token']
            if (
                status != 200
                or parent is None
                or auth.get('policies') != [plan.parent_policy]
                or auth.get('identity_policies') not in (None, [])
                or type(auth.get('lease_duration')) is not int
                or not 0 < auth['lease_duration'] <= PARENT_TTL
                or type(auth.get('renewable')) is not bool
            ):
                raise _deny()
            principal = native._data(transport, parent, '/v1/auth/token/lookup-self')
            acl = native._data(transport, parent, '/v1/sys/policies/acl/' + plan.parent_policy)
            if (
                principal is None
                or principal.get('policies') != [plan.parent_policy]
                or principal.get('identity_policies') not in (None, [])
                or principal.get('orphan') is not True
                or principal.get('type') != 'service'
                or type(principal.get('renewable')) is not bool
                or principal.get('explicit_max_ttl') != PARENT_TTL
                or type(principal.get('ttl')) is not int
                or not 0 < principal['ttl'] <= PARENT_TTL
                or acl is None
                or not native._policy_matches(acl, plan.parent_acl)
            ):
                raise _deny()
            check_metadata_role(transport, parent, plan)
            current()
            ttl = min(CHILD_TTL, principal['ttl'], int((deadline - clock()).total_seconds()) - 1)
            if ttl < 1:
                raise _deny()
            status, response = transport._request(
                '/v1/auth/token/create/' + plan.child_role_name,
                method='POST',
                token=parent,
                payload={
                    'policies': [plan.child_policy],
                    'no_default_policy': True,
                    'renewable': False,
                    'ttl': f'{ttl}s',
                    'explicit_max_ttl': f'{ttl}s',
                },
            )
            auth = response.get('auth')
            if isinstance(auth, dict) and _token(auth.get('client_token')) and auth['client_token'] != parent:
                child = auth['client_token']
            if (
                status != 200
                or child is None
                or auth.get('token_policies') != [plan.child_policy]
                or auth.get('identity_policies') not in (None, [])
                or auth.get('renewable') is not False
                or type(auth.get('lease_duration')) is not int
                or not 0 < auth['lease_duration'] <= ttl
            ):
                raise _deny()
            identity = native._data(transport, child, '/v1/auth/token/lookup-self')
            if (
                identity is None
                or identity.get('policies') != [plan.child_policy]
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
            result = collect(child, current)
            if type(result) is not int or not 0 < result <= 200:
                raise _deny()
        finally:
            if parent is not None:
                retire_parent(transport, cluster=issuer.cluster_id, token=parent)
                if child is not None and transport._request('/v1/auth/token/lookup-self', token=child)[0] != 403:
                    raise _deny()
        current()
        return result
    except Exception:
        raise _deny() from None
