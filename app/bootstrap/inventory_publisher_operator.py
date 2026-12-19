"""Native deployment operator adapter; never imported by the web or worker.

The production entry point must hold the installation's exclusive deployment
operation lock and verify the canonical reference before invoking this adapter.
No endpoint or background task is registered here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.common.secret_provider_contracts import SecretProviderError
from app.infrastructure_automation.kubernetes.inventory_kv import InventoryStoreReference
from app.infrastructure_automation.kubernetes.inventory_publisher_enrollment import plan_inventory_publisher_enrollment
from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap as native
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    WorkloadEnrollment,
)

_MAX_ADMIN_TTL = 300


@dataclass(frozen=True, slots=True)
class InventoryPublisherEnrollmentResult:
    objects_created: int
    publication_authorized: bool = False
    execution_authorized: bool = False


def _deny() -> SecretProviderError:
    return SecretProviderError('Native inventory publisher enrollment is not qualified.')


def _operator_acl(plan: dict[str, Any]) -> tuple[str, str]:
    publisher_policy = plan['policy_name']
    operator_policy = publisher_policy + '-enroll'
    mount = plan['auth_mount']
    role = plan['role']
    return operator_policy, native._policy(
        ('auth/token/lookup-self', ('read',)),
        ('auth/token/revoke-self', ('update',)),
        ('sys/auth', ('read',)),
        ('sys/mounts', ('read',)),
        ('sys/audit', ('read', 'sudo')),
        ('sys/policies/acl/' + operator_policy, ('read',)),
        ('sys/policies/acl/' + publisher_policy, ('create', 'read', 'update')),
        ('sys/auth/' + mount, ('create', 'update', 'sudo')),
        ('auth/' + mount + '/config', ('create', 'read', 'update')),
        ('auth/' + mount + '/role/' + role, ('create', 'read', 'update')),
        ('auth/' + mount + '/role', ('list',)),
        ('auth/' + mount + '/role/', ('list',)),
    )


def native_inventory_enrollment_operator_acl(reference: InventoryStoreReference, public_pem: str) -> tuple[str, str]:
    """Generate the exact temporary operator ACL; never install or issue it."""
    return _operator_acl(plan_inventory_publisher_enrollment(reference, public_pem))


def _require_authority(transport: native.KV2HTTPTransport, token: str, name: str, expected_acl: str) -> None:
    authority = native._data(transport, token, '/v1/auth/token/lookup-self')
    if (
        authority is None
        or authority.get('policies') != [name]
        or authority.get('identity_policies') not in (None, [])
        or authority.get('renewable') is not False
        or type(authority.get('ttl')) is not int
        or not 0 < authority['ttl'] <= _MAX_ADMIN_TTL
    ):
        raise _deny()
    policy = native._data(transport, token, '/v1/sys/policies/acl/' + name)
    if policy is None or not native._policy_matches(policy, expected_acl):
        raise _deny()


def enroll_native_inventory_publisher(
    reference: InventoryStoreReference, public_pem: str, *, token: str, transport: native.KV2HTTPTransport | None = None
) -> InventoryPublisherEnrollmentResult:
    """Create or compare a dedicated JWT mount, policy and role; never publish.

    An independently authenticated deployment operator provides an exact
    short-lived enrollment identity. Its token must remain in operator
    memory, never be supplied by the browser, and never be a bootstrap/root
    token. The caller owns lock, credential retirement and the audit receipt.
    """
    if (
        not isinstance(token, str)
        or not 1 <= len(token) <= 4096
        or not token.isascii()
        or any(not 33 <= ord(char) <= 126 for char in token)
    ):
        raise _deny()
    try:
        plan = plan_inventory_publisher_enrollment(reference, public_pem)
    except (TypeError, ValueError):
        raise _deny() from None
    if transport is None:
        transport = native._transport(reference.cluster_id)
    elif transport.endpoint != native.ENDPOINT or transport.namespace:
        raise _deny()
    else:
        native._require_current_cluster(transport, cluster_id=reference.cluster_id)
    operator_policy, operator_acl = _operator_acl(plan)
    _require_authority(transport, token, operator_policy, operator_acl)
    native._verify_internal_audit(native._read_metadata(transport, token, '/v1/sys/audit'))
    kv = native._read_metadata(transport, token, '/v1/sys/mounts').get(reference.mount + '/')
    if not isinstance(kv, dict) or not native._mount_matches(kv, kv=True):
        raise _deny()

    mounts = native._read_metadata(transport, token, '/v1/sys/auth')
    enrollment = WorkloadEnrollment(plan['auth_mount'], plan['role'], plan['auth_config'], plan['role_config'])
    publishers = {plan['policy_name']: plan['policy']}
    pending: list[tuple[str, dict[str, Any]]] = []
    mount_key = enrollment.mount + '/'
    if mount_key in mounts:
        current = mounts[mount_key]
        if not isinstance(current, dict) or current.get('type') != 'jwt':
            raise _deny()
        # Compare role set and forbidden extra bindings before any write.
        native._verify_runtime_reader_enrollment(transport, token, {}, [enrollment])
    native._plan_runtime_reader_enrollment(transport, token, mounts, publishers, [enrollment], pending)
    allowed_creates = [
        '/v1/sys/policies/acl/' + plan['policy_name'],
        '/v1/sys/auth/' + enrollment.mount,
        '/v1/auth/' + enrollment.mount + '/config',
        '/v1/auth/' + enrollment.mount + '/role/' + enrollment.role,
    ]
    if pending and (mount_key in mounts or [path for path, _ in pending] != allowed_creates):
        # Do not repair or continue an interrupted journal implicitly. An
        # exact, already complete enrollment is a no-op and is read back.
        raise _deny()
    for path, payload in pending:
        native._require_current_cluster(transport, cluster_id=reference.cluster_id)
        _require_authority(transport, token, operator_policy, operator_acl)
        native._write(transport, token, path, payload)
    native._verify_runtime_reader_enrollment(transport, token, publishers, [enrollment])
    native._require_current_cluster(transport, cluster_id=reference.cluster_id)
    return InventoryPublisherEnrollmentResult(objects_created=len(pending))
