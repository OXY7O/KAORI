"""Native create-only reconciliation for the dedicated metadata collector.

The independently authorized recovery installer supplies its temporary
root; this helper never creates, logs, stores or exports root or JWT
credentials. Existing collector policy is compared exactly, never widened.
"""

from dataclasses import replace
from datetime import UTC, datetime

from app.common.secret_provider_contracts import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap as native
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import _enrollment
from app.integrations.secrets_management.secrets_pki.providers.openbao.ssh_inventory import (
    EnrolledSSHVersion,
    enrolled_metadata_policy,
)
from scripts.devcontainer.managed_ssh_evidence_install import _public_pin
from scripts.devcontainer.managed_ssh_metadata_plan import (
    CHILD_TTL,
    PARENT_TTL,
    MetadataPlan,
    metadata_plan,
    verify_metadata_permit,
)
from scripts.ssh_metadata_delegation import _check_record


def _deny():
    return SecretProviderError('Managed SSH metadata installation refused; preserve target.')


def metadata_enrollment(plan, issuer, identity):
    if type(plan) is not MetadataPlan or (plan.child_policy, plan.child_acl) != enrolled_metadata_policy():
        raise _deny()
    enrollment = _enrollment(
        authority=plan.authority,
        cluster_id=issuer.cluster_id,
        key=identity,
        role='collector',
        policy=plan.parent_policy,
    )
    return replace(
        enrollment,
        role_config={
            **enrollment.role_config,
            'token_type': 'service',
            'token_ttl': PARENT_TTL,
            'token_max_ttl': PARENT_TTL,
            'token_explicit_max_ttl': PARENT_TTL,
        },
    )


def check_metadata_role(transport, token, plan):
    role = native._data(transport, token, '/v1/auth/token/roles/' + plan.child_role_name)
    policy = native._data(transport, token, '/v1/sys/policies/acl/' + plan.child_policy)
    if (
        role is None
        or role.get('name') != plan.child_role_name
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
        or role.get('explicit_max_ttl') not in (None, 0, CHILD_TTL)
    ):
        raise _deny()


def install_metadata_identity(
    *,
    issuer,
    receipt,
    identity,
    raw,
    pin,
    transport,
    bootstrap_root,
    authority_current,
    clock=lambda: datetime.now(UTC),
):
    """No change for exact existing state; partial, conflicting, unknown refuses."""
    try:
        initial = clock()
        plan = metadata_plan(issuer, receipt, now=initial)
        enrollment = metadata_enrollment(plan, issuer, identity)
        public_pin = _public_pin(identity)
        last = initial

        def current():
            nonlocal last
            now = clock()
            if now < last:
                raise _deny()
            last = now
            permit = verify_metadata_permit(raw, pin, issuer, receipt, public_pin, now=now)
            if permit.plan != plan or authority_current(permit.evidence_ref) is not True:
                raise _deny()
            native._require_current_cluster(transport, cluster_id=issuer.cluster_id)

        if transport.endpoint != native.ENDPOINT or transport.namespace:
            raise _deny()
        current()
        root = native._data(transport, bootstrap_root, '/v1/auth/token/lookup-self')
        if root is None or root.get('policies') != ['root'] or root.get('identity_policies') not in (None, []):
            raise _deny()
        native._verify_internal_audit(native._read_metadata(transport, bootstrap_root, '/v1/sys/audit'))
        mount = native._read_metadata(transport, bootstrap_root, '/v1/sys/mounts').get('kaori-automation/')
        if not isinstance(mount, dict) or not native._mount_matches(mount, kv=True):
            raise _deny()
        expected = EnrolledSSHVersion(receipt.cluster, receipt.record, datetime.fromisoformat(receipt.created_at))

        def record():
            current()
            _check_record(transport, bootstrap_root, expected)
            current()

        shared = '/v1/sys/policies/acl/' + plan.child_policy
        parent = '/v1/sys/policies/acl/' + plan.parent_policy
        child = '/v1/auth/token/roles/' + plan.child_role_name
        auth = '/v1/auth/' + enrollment.mount

        def snapshot():
            policy = native._data(transport, bootstrap_root, shared)
            if policy is not None and not native._policy_matches(policy, plan.child_acl):
                raise _deny()
            entry = native._read_metadata(transport, bootstrap_root, '/v1/sys/auth').get(enrollment.mount + '/')
            if entry is not None and (not isinstance(entry, dict) or entry.get('type') != 'jwt'):
                raise _deny()
            presence = (
                native._data(transport, bootstrap_root, parent) is not None,
                native._data(transport, bootstrap_root, child) is not None,
                entry is not None,
            )
            if any(presence) and not all(presence) or all(presence) and policy is None:
                raise _deny()
            return all(presence), policy is not None

        def verify():
            if snapshot() != (True, True):
                raise _deny()
            check_metadata_role(transport, bootstrap_root, plan)
            native._verify_runtime_reader_enrollment(
                transport,
                bootstrap_root,
                {plan.parent_policy: plan.parent_acl, plan.child_policy: plan.child_acl},
                [enrollment],
            )
            record()

        record()
        complete, shared_present = snapshot()
        if complete:
            verify()
            return 'complete'

        def create(path, payload):
            current()
            if native._data(transport, bootstrap_root, path) is not None:
                raise _deny()
            native._write(transport, bootstrap_root, path, payload)

        if not shared_present:
            create(shared, {'policy': plan.child_acl})
        create(parent, {'policy': plan.parent_acl})
        create(child, plan.child_role)
        current()
        if enrollment.mount + '/' in native._read_metadata(transport, bootstrap_root, '/v1/sys/auth'):
            raise _deny()
        native._write(transport, bootstrap_root, '/v1/sys/auth/' + enrollment.mount, {'type': 'jwt'})
        for suffix, payload in (('/config', enrollment.config), ('/role/' + enrollment.role, enrollment.role_config)):
            current()
            native._write(transport, bootstrap_root, auth + suffix, payload)
        verify()
        return 'complete'
    except Exception:
        raise _deny() from None
