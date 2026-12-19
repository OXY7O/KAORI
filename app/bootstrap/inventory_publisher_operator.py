"""Native deployment operator adapter; never imported by the web or worker.

The production entry point must hold the installation's exclusive deployment
operation lock and verify the canonical reference before invoking this adapter.
No endpoint or background task is registered here.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from flask import current_app, has_app_context
from sqlalchemy import select, text

from app.common.secret_provider_contracts import SecretProviderError
from app.extensions.db import db
from app.infrastructure_automation.kubernetes import inventory_publication_handoff
from app.infrastructure_automation.kubernetes.inventory_document import digest, is_source_only_inventory_preparation
from app.infrastructure_automation.kubernetes.inventory_kv import InventoryStoreReference, stored_document
from app.infrastructure_automation.kubernetes.inventory_publication_audit import load_inventory_publication_approval
from app.infrastructure_automation.kubernetes.inventory_publication_review import (
    InventoryPublicationRequest,
    InventoryPublicationReview,
    InventoryPublicationReviewDenied,
    InventoryPublisherEnrollment,
    inventory_publisher_policy_name,
    require_inventory_publish_handoff,
)
from app.infrastructure_automation.kubernetes.inventory_publisher_enrollment import (
    PUBLISHER_MAX_TTL_SECONDS,
    plan_inventory_publisher_enrollment,
    render_enrolled_publisher_policy,
)
from app.infrastructure_automation.kubernetes.inventory_store import (
    LocalInventoryStoreIntent,
    _persist_locked_receipt,
    _reference,
    _source,
)
from app.integrations.secrets_management.secrets_pki.providers.automation_inventory_store import _verify_or_publish
from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap as native
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    WorkloadEnrollment,
)
from app.models.integration import IntegrationInstance
from app.models.openbao import OpenBaoInstance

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


@dataclass(frozen=True, slots=True)
class InventoryPublisherReadback:
    fingerprint: str
    version: int
    execution_authorized: bool = False


def _publication_now() -> datetime:
    return datetime.now(UTC)


def _deny_publication() -> SecretProviderError:
    return SecretProviderError('Native inventory publisher authority or readback is not qualified.')


def publish_enrolled_inventory(
    *,
    request: InventoryPublicationRequest,
    review: InventoryPublicationReview,
    current_reference: InventoryStoreReference,
    requester_id: int,
    enrollment: InventoryPublisherEnrollment | None,
    inventory: dict[str, Any],
    token: str,
    transport: native.KV2HTTPTransport,
    authority_current: Callable[[], bool] | None = None,
) -> InventoryPublisherReadback:
    """Run CAS-zero readback in deployment custody, never from a browser or worker.

    The caller must hold the installation lock, rebuild the current snapshot
    and revalidate maker/checker and enrollment against their own authorities.
    The short-lived token is supplied only by the independent publisher.
    """
    try:
        if (
            not isinstance(current_reference, InventoryStoreReference)
            or current_reference.mount != 'kaori-automation'
            or transport.endpoint != native.ENDPOINT
            or transport.namespace
            or not isinstance(inventory, dict)
            or type(inventory.get('connection_id')) is not int
            or inventory['connection_id'] != current_reference.connection_id
            or inventory.get('execution_authorized') is not False
            or not isinstance(token, str)
            or not 1 <= len(token) <= 4096
            or not token.isascii()
            or any(not 33 <= ord(char) <= 126 for char in token)
        ):
            raise _deny_publication()
        document = stored_document(current_reference, inventory)
        if digest(document) != current_reference.fingerprint:
            raise _deny_publication()

        policy_name = inventory_publisher_policy_name(current_reference)
        expected_acl = render_enrolled_publisher_policy(current_reference)
        policy_path = '/v1/sys/policies/acl/' + policy_name

        def check_review() -> None:
            if authority_current is not None and not authority_current():
                raise _deny_publication()
            require_inventory_publish_handoff(
                request=request,
                review=review,
                current_reference=current_reference,
                requester_id=requester_id,
                enrollment=enrollment,
                now=_publication_now(),
            )

        def check_authority() -> None:
            check_review()
            native._require_current_cluster(transport, cluster_id=current_reference.cluster_id)
            authority = native._data(transport, token, '/v1/auth/token/lookup-self')
            if (
                authority is None
                or authority.get('policies') != [policy_name]
                or authority.get('identity_policies') not in (None, [])
                or type(authority.get('ttl')) is not int
                or not 0 < authority['ttl'] <= PUBLISHER_MAX_TTL_SECONDS
            ):
                raise _deny_publication()
            policy = native._data(transport, token, policy_path)
            if policy is None or not native._policy_matches(policy, expected_acl):
                raise _deny_publication()
            # Provider metadata reads may outlast the remaining approval window.
            check_review()

        check_authority()
        _verify_or_publish(
            transport,
            current_reference.path,
            document,
            current_reference.fingerprint,
            token=token,
            publish=True,
            before_write=check_authority,
        )
        check_authority()
        return InventoryPublisherReadback(current_reference.fingerprint, 1)
    except (InventoryPublicationReviewDenied, SecretProviderError, OSError, TypeError, ValueError):
        raise _deny_publication() from None


def publish_recorded_inventory(
    *,
    current_reference: InventoryStoreReference,
    requester_id: int,
    expected_review_id: int,
    enrollment: InventoryPublisherEnrollment | None,
    inventory: dict[str, Any],
    token: str,
    transport: native.KV2HTTPTransport,
    authority_current: Callable[[], bool] | None = None,
) -> InventoryPublisherReadback:
    """Resolve the exact persisted approval before touching the provider.

    Deployment caller owns the canonical connection/installation locks and
    passes only independently resolved inventory, enrollment and credentials.
    The provider result is returned; this function does not commit DB state.
    """
    try:
        request, review = load_inventory_publication_approval(
            current_reference,
            requester_id=requester_id,
            expected_review_id=expected_review_id,
            now=_publication_now(),
        )
    except InventoryPublicationReviewDenied:
        raise _deny_publication() from None
    return publish_enrolled_inventory(
        request=request,
        review=review,
        current_reference=current_reference,
        requester_id=requester_id,
        enrollment=enrollment,
        inventory=inventory,
        token=token,
        transport=transport,
        authority_current=authority_current,
    )


def _require_native_publish_transaction() -> None:
    if (
        not has_app_context()
        or os.getenv('APP_ENV') != 'production'
        or current_app.config.get('APP_ENV') != 'production'
        or db.engine.dialect.name != 'postgresql'
    ):
        raise _deny_publication()
    session = db.session()
    if session.in_transaction() or session.new or session.dirty or session.deleted:
        raise _deny_publication()
    if session.execute(text('SHOW transaction_isolation')).scalar_one() != 'read committed':
        session.rollback()
        raise _deny_publication()
    session.execute(text("SET LOCAL lock_timeout = '5s'"))
    session.execute(text("SET LOCAL statement_timeout = '10s'"))


def _require_native_publisher_registration(intent: LocalInventoryStoreIntent) -> None:
    identity = db.session.get(IntegrationInstance, intent.provider_id, populate_existing=True, with_for_update=True)
    if (
        identity is None
        or identity.integration_type != 'secrets_pki'
        or identity.provider_key != 'openbao'
        or identity.adapter_key != 'openbao_http_v1'
        or identity.lifecycle_status != 'active'
        or not identity.enabled
        or os.getenv('KAORI_INTERNAL_SECRET_STORE_PROVIDER') != 'openbao'
        or os.getenv('KAORI_INTERNAL_SECRET_STORE_ENDPOINT') != native.ENDPOINT
    ):
        raise _deny_publication()
    row = db.session.execute(
        select(OpenBaoInstance.cluster_id, OpenBaoInstance.endpoint, OpenBaoInstance.ownership)
        .where(OpenBaoInstance.integration_instance_id == identity.id)
        .with_for_update(of=OpenBaoInstance)
    ).one_or_none()
    if row is None or (row.cluster_id, row.endpoint, row.ownership) != (intent.cluster_id, native.ENDPOINT, 'internal'):
        raise _deny_publication()


def publish_inventory_for_admitted_peer(
    approved: inventory_publication_handoff.PublicationIntent,
    *,
    intent: LocalInventoryStoreIntent,
    enrollment: InventoryPublisherEnrollment,
    token: str,
    transport: native.KV2HTTPTransport,
    retire_credential: Callable[[], None],
) -> InventoryPublisherReadback:
    """Execute inside the publisher's production process and commit before acknowledgement.

    The installation operator supplies independently admitted scope and
    credential custody. No browser data selects the provider or network ranges.
    A provider write with uncertain credential retirement or receipt commit
    must be reconciled, never retried by the web process.
    """
    if (
        not approved.current()
        or os.geteuid() != approved.writer_uid
        or intent.provider_id != approved.dispatch.scope.provider_id
        or (intent.connection_id, intent.cluster_id, intent.mount)
        != (approved.connection, approved.cluster, 'kaori-automation')
    ):
        raise _deny_publication()
    _require_native_publish_transaction()
    committed = False
    try:
        connection, inventory = _source(intent, lock=True)
        if not is_source_only_inventory_preparation(connection):
            raise _deny_publication()
        _require_native_publisher_registration(intent)
        reference = _reference(intent, 'openbao', inventory)
        if reference.fingerprint != approved.fingerprint or enrollment.reference != reference:
            raise _deny_publication()
        if not approved.current():
            raise _deny_publication()
        # The installation approval may expire before the underlying review or enrollment.
        bounded_enrollment = InventoryPublisherEnrollment(
            reference, enrollment.policy_name, min(enrollment.expires_at, approved.expires)
        )
        result = publish_recorded_inventory(
            current_reference=reference,
            requester_id=approved.actor,
            expected_review_id=approved.review_event,
            enrollment=bounded_enrollment,
            inventory=inventory,
            token=token,
            transport=transport,
            authority_current=approved.current,
        )
        if result != InventoryPublisherReadback(reference.fingerprint, 1):
            raise _deny_publication()
        # Keep the transaction open until native retirement is confirmed.
        # A failed revocation leaves no success receipt for later UI reads.
        retire_credential()
        if not approved.current():
            raise _deny_publication()
        _persist_locked_receipt(connection, inventory, reference, transport.endpoint, publish=True)
        committed = True
        return result
    finally:
        if not committed:
            db.session.rollback()
