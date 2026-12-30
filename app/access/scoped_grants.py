"""Governed scope-policy lifecycle; no Secret read authorization is exposed.

#724 / #2724. Existing Access RBAC and Activity Audit remain authoritative.
The policy evaluator and Vault Secret Registry are intentionally NOT enabled.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.access.scope_policy import KUBESPRAY_METADATA_REVIEW_REASON, VAULT_CASE_OPERATOR_PERMISSION
from app.extensions.db import db
from app.infrastructure_automation.security_review import begin_security_review_transaction
from app.integrations.secrets_management.secrets_pki.providers.openbao.inventory_scope import (
    current_local_inventory_source,
)
from app.models.integration import IntegrationInstance
from app.models.scope_access import ScopeAccessPolicy, ScopeAccessPolicyRevision
from app.models.secrets_pki import SecretInventoryCollectionState, SecretProviderRepresentation
from app.models.user import User
from app.models.vault import VaultInstance
from app.platform_operations.notifications.service import stage_operational_activity

_ADMIN_PERMISSIONS = frozenset({'roles.manage', 'users.manage'})
_SUPPORTED_PERMISSION = 'secrets_pki.view'
_KUBESPRAY_MOUNT = 'kaori-automation'
_REASON_CODES = frozenset({'operational_access', 'incident_response', 'audit_review', KUBESPRAY_METADATA_REVIEW_REASON})


class ScopedGrantRejected(ValueError):
    """A scoped policy transition is not authorized or fails qualification."""


def require_scope_grant_administrator(user_id: int) -> User:
    user = db.session.get(User, user_id)
    if (
        user is None
        or not user.is_active
        or user.role_record is None
        or not user.role_record.is_active
        or not _ADMIN_PERMISSIONS.issubset(user.role_record.permission_keys())
    ):
        # An unassigned local Super Admin is not an implicit resource-policy administrator.
        raise ScopedGrantRejected('Scoped grant administration is not authorized.')
    return user


def require_scope_grant_principal(user_id: int, permission_key: str) -> None:
    user = db.session.get(User, user_id)
    if (
        user is None
        or not user.is_active
        or user.role_record is None
        or not user.role_record.is_active
        or permission_key not in user.role_record.permission_keys()
    ):
        raise ScopedGrantRejected('Grant principal is not eligible for the requested permission.')


def _require_supported_grant_scope(*, permission_key: str, scope_level: str) -> None:
    if permission_key == _SUPPORTED_PERMISSION:
        return
    if permission_key == VAULT_CASE_OPERATOR_PERMISSION and scope_level == 'instance':
        return
    raise ScopedGrantRejected('Grant permission or scope is not qualified.')


def _target(
    *,
    integration_instance_id: int,
    scope_level: str,
    provider_namespace: str | None,
    mount: str | None,
) -> tuple[str | None, str | None]:
    identity = db.session.get(IntegrationInstance, integration_instance_id)
    if scope_level == 'openbao_mount':
        identity = db.session.get(
            IntegrationInstance,
            integration_instance_id,
            populate_existing=True,
            with_for_update={'of': IntegrationInstance},
        )
        if (
            provider_namespace != ''
            or not isinstance(mount, str)
            or current_local_inventory_source(identity, namespace=provider_namespace, mount=mount, lock=True) is None
        ):
            raise ScopedGrantRejected('Grant requires an exact approved scope.')
        return provider_namespace, mount
    if (
        identity is None
        or not identity.enabled
        or identity.lifecycle_status != 'active'
        or identity.integration_type != 'secrets_pki'
        or identity.provider_key != 'vault'
    ):
        raise ScopedGrantRejected('Grant target is unavailable.')
    vault = VaultInstance.query.filter_by(integration_instance_id=integration_instance_id).first()
    if vault is None:
        raise ScopedGrantRejected('Grant target is unavailable.')
    if scope_level == 'instance' and provider_namespace is None and mount is None:
        return None, None
    if scope_level != 'vault_mount':
        raise ScopedGrantRejected('Grant requires an exact approved scope.')
    namespace = str(vault.namespace or '')
    # No automatic inheritance, arbitrary provider path, wildcard or partial mount name.
    if provider_namespace != namespace or not mount or mount not in (vault.kv2_mounts or []):
        raise ScopedGrantRejected('Grant requires an exact approved scope.')
    if '*' in mount or len(mount) > 160:
        raise ScopedGrantRejected('Grant requires an exact approved scope.')
    return namespace, mount


def _window(value: datetime, label: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ScopedGrantRejected(f'{label} must be timezone-aware.')
    return value.astimezone(UTC)


def _persisted_window(value: datetime) -> datetime:
    """Read existing UTC validity after database timezone metadata round-trips."""
    if not isinstance(value, datetime):
        raise ScopedGrantRejected('Persisted grant validity is unavailable.')
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


@contextmanager
def _rollback_incomplete_grant_transition() -> Iterator[None]:
    """Release pending revisions and audit on failure or cancellation."""
    completed = False
    try:
        yield
        completed = True
    finally:
        if not completed:
            db.session.rollback()


def commit_scope_grant_transition(
    *,
    actor_user_id: int,
    policy: ScopeAccessPolicy,
    revision_number: int,
    event_type: str,
    label: str,
) -> None:
    stage_scope_grant_transition(
        actor_user_id=actor_user_id,
        policy=policy,
        revision_number=revision_number,
        event_type=event_type,
        label=label,
    )
    db.session.commit()


def stage_scope_grant_transition(
    *,
    actor_user_id: int,
    policy: ScopeAccessPolicy,
    revision_number: int,
    event_type: str,
    label: str,
) -> None:
    # Stage the canonical Activity Audit record into the SAME transaction.
    # Unlike record_operational_activity, this propagates persistence errors.
    # Do not put Vault path, mount, namespace, Secret identity or credentials in the audit.
    stage_operational_activity(
        user_id=actor_user_id,
        event_type=event_type,
        status='success',
        title=label,
        message='A governed scoped policy lifecycle change was recorded.',
        metadata={
            'actor_user_id': actor_user_id,
            'policy_ref': policy.id,
            'policy_revision': revision_number,
            'permission_key': policy.permission_key,
            'scope_level': policy.scope_level,
            'integration_instance_id': policy.integration_instance_id,
            'audit_contract': 'scoped_policy.v1',
        },
    )


@dataclass(frozen=True, slots=True)
class ScopeGrantValidity:
    effective_from: datetime
    effective_until: datetime


def qualify_scope_grant_validity(
    validity: ScopeGrantValidity, reason_code: str, *, now: datetime
) -> tuple[datetime, datetime]:
    """Validate the canonical time window and bounded reason vocabulary."""
    if not isinstance(validity, ScopeGrantValidity):
        raise ScopedGrantRejected('Grant validity or reason is invalid.')
    starts, ends = _window(validity.effective_from, 'Start'), _window(validity.effective_until, 'End')
    if starts >= ends or ends <= now or reason_code not in _REASON_CODES:
        raise ScopedGrantRejected('Grant validity or reason is invalid.')
    return starts, ends


@dataclass(frozen=True, slots=True)
class _ScopeGrantTarget:
    integration_instance_id: int
    scope_level: str
    provider_namespace: str | None
    mount: str | None


def request_scope_grant(
    *,
    actor_user_id: int,
    principal_user_id: int,
    integration_instance_id: int,
    scope_level: str,
    provider_namespace: str | None,
    mount: str | None,
    validity: ScopeGrantValidity,
    reason_code: str,
) -> ScopeAccessPolicy:
    """Create a read grant draft only; requesting NEVER activates a permit."""
    return _request_grant(
        actor_user_id=actor_user_id,
        principal_user_id=principal_user_id,
        target=_ScopeGrantTarget(integration_instance_id, scope_level, provider_namespace, mount),
        validity=validity,
        reason_code=reason_code,
        permission_key=_SUPPORTED_PERMISSION,
    )


def request_vault_case_operator_grant(
    *,
    actor_user_id: int,
    principal_user_id: int,
    integration_instance_id: int,
    scope_level: str,
    provider_namespace: str | None,
    mount: str | None,
    validity: ScopeGrantValidity,
    reason_code: str,
) -> ScopeAccessPolicy:
    """Create an independently approved exact-instance operator grant draft."""
    return _request_grant(
        actor_user_id=actor_user_id,
        principal_user_id=principal_user_id,
        target=_ScopeGrantTarget(integration_instance_id, scope_level, provider_namespace, mount),
        validity=validity,
        reason_code=reason_code,
        permission_key=VAULT_CASE_OPERATOR_PERMISSION,
    )


def _request_grant(
    *,
    actor_user_id: int,
    principal_user_id: int,
    target: _ScopeGrantTarget,
    validity: ScopeGrantValidity,
    reason_code: str,
    permission_key: str,
    metadata_self_request: bool = False,
) -> ScopeAccessPolicy:
    if metadata_self_request:
        if (
            actor_user_id != principal_user_id
            or permission_key != _SUPPORTED_PERMISSION
            or target.scope_level != 'openbao_mount'
            or target.provider_namespace != ''
            or target.mount != _KUBESPRAY_MOUNT
            or reason_code != KUBESPRAY_METADATA_REVIEW_REASON
        ):
            raise ScopedGrantRejected('Exact self-requested metadata scope required.')
        _require_kubespray_metadata_principal(actor_user_id)
    else:
        if reason_code == KUBESPRAY_METADATA_REVIEW_REASON:
            raise ScopedGrantRejected('Dedicated local metadata review required.')
        require_scope_grant_administrator(actor_user_id)
    _require_supported_grant_scope(permission_key=permission_key, scope_level=target.scope_level)
    require_scope_grant_principal(principal_user_id, permission_key)
    namespace, exact_mount = _target(
        integration_instance_id=target.integration_instance_id,
        scope_level=target.scope_level,
        provider_namespace=target.provider_namespace,
        mount=target.mount,
    )
    starts, ends = qualify_scope_grant_validity(validity, reason_code, now=datetime.now(UTC))
    policy = ScopeAccessPolicy()
    policy.principal_user_id = principal_user_id
    policy.permission_key = permission_key
    policy.integration_instance_id = target.integration_instance_id
    policy.scope_level = target.scope_level
    policy.provider_namespace = namespace
    policy.mount = exact_mount
    policy.current_revision = 1
    revision = ScopeAccessPolicyRevision()
    revision.policy = policy
    revision.revision_number = 1
    revision.lifecycle_status = 'draft'
    revision.effective_from = starts
    revision.effective_until = ends
    revision.requested_by_user_id = actor_user_id
    revision.change_reason = reason_code
    with _rollback_incomplete_grant_transition():
        db.session.add(policy)
        db.session.add(revision)
        db.session.flush()
        commit_scope_grant_transition(
            actor_user_id=actor_user_id,
            policy=policy,
            revision_number=1,
            event_type='access_scope_grant_requested',
            label='Scoped Grant Requested',
        )
    return policy


def _lock_current(policy_id: str) -> tuple[ScopeAccessPolicy, ScopeAccessPolicyRevision]:
    policy = (
        ScopeAccessPolicy.query.filter_by(id=policy_id)
        .enable_eagerloads(False)
        .with_for_update(of=ScopeAccessPolicy)
        .first()
    )
    if policy is None:
        raise ScopedGrantRejected('Scoped policy is unavailable.')
    revision = ScopeAccessPolicyRevision.query.filter_by(
        policy_id=policy.id,
        revision_number=policy.current_revision,
    ).first()
    if revision is None:
        raise ScopedGrantRejected('Scoped policy revision is unavailable.')
    return policy, revision


def _require_kubespray_metadata_principal(actor_user_id: int) -> User:
    user = db.session.get(User, actor_user_id, populate_existing=True, with_for_update={'of': User})
    if (
        user is None
        or not user.is_active
        or user.role_record is None
        or not user.role_record.is_active
        or not {'integrations.manage', 'inventory.view', _SUPPORTED_PERMISSION}.issubset(
            user.role_record.permission_keys()
        )
    ):
        raise ScopedGrantRejected('Kubespray metadata requester is not eligible.')
    return user


def _require_kubespray_metadata_source(*, instance_id: int, now: datetime) -> None:
    instance = db.session.get(
        IntegrationInstance, instance_id, populate_existing=True, with_for_update={'of': IntegrationInstance}
    )
    scope = current_local_inventory_source(instance, namespace='', mount=_KUBESPRAY_MOUNT, lock=True)
    if scope is None or scope.ownership != 'internal' or scope.endpoint != 'https://secret-store:8200':
        raise ScopedGrantRejected('Exact local OpenBao metadata scope is not available.')
    state = db.session.scalar(
        select(SecretInventoryCollectionState)
        .where(
            SecretInventoryCollectionState.integration_instance_id == instance_id,
            SecretInventoryCollectionState.provider_namespace == '',
            SecretInventoryCollectionState.mount == _KUBESPRAY_MOUNT,
        )
        .with_for_update()
    )
    if (
        state is None
        or state.status != 'ready'
        or not 1 <= (state.observed_count or 0) <= 200
        or state.last_observed_at is None
        or state.last_committed_at is None
        or not now - timedelta(hours=24) <= _persisted_window(state.last_observed_at) <= now
    ):
        raise ScopedGrantRejected('Current enrolled SSH metadata is not yet available.')
    observed = db.session.scalar(
        select(SecretProviderRepresentation.id)
        .where(
            SecretProviderRepresentation.integration_instance_id == instance_id,
            SecretProviderRepresentation.provider_key == 'openbao',
            SecretProviderRepresentation.provider_namespace == '',
            SecretProviderRepresentation.mount == _KUBESPRAY_MOUNT,
            SecretProviderRepresentation.representation_role == 'material_authority',
            SecretProviderRepresentation.observation_status == 'observed',
            SecretProviderRepresentation.current_version == 1,
            SecretProviderRepresentation.last_observed_at == state.last_observed_at,
            SecretProviderRepresentation.path.like('ssh-enrollment/%'),
        )
        .limit(1)
    )
    if observed is None:
        raise ScopedGrantRejected('Current enrolled SSH metadata is not yet available.')


def request_kubespray_metadata_grant(*, actor_user_id: int, instance_id: int) -> ScopeAccessPolicy:
    """Local self-request only. Never approve or qualify credential material."""
    with _rollback_incomplete_grant_transition():
        begin_security_review_transaction()
        now = datetime.now(UTC)
        _require_kubespray_metadata_principal(actor_user_id)
        _require_kubespray_metadata_source(instance_id=instance_id, now=now)
        duplicate = db.session.scalar(
            select(ScopeAccessPolicy.id)
            .join(
                ScopeAccessPolicyRevision,
                (
                    (ScopeAccessPolicyRevision.policy_id == ScopeAccessPolicy.id)
                    & (ScopeAccessPolicyRevision.revision_number == ScopeAccessPolicy.current_revision)
                ),
            )
            .where(
                ScopeAccessPolicy.principal_user_id == actor_user_id,
                ScopeAccessPolicy.integration_instance_id == instance_id,
                ScopeAccessPolicy.permission_key == _SUPPORTED_PERMISSION,
                ScopeAccessPolicy.scope_level == 'openbao_mount',
                ScopeAccessPolicy.provider_namespace == '',
                ScopeAccessPolicy.mount == _KUBESPRAY_MOUNT,
                ScopeAccessPolicyRevision.lifecycle_status.in_(('draft', 'active')),
                ScopeAccessPolicyRevision.effective_until > now,
            )
            .limit(1)
        )
        if duplicate is not None:
            raise ScopedGrantRejected('A current metadata request or grant already exists.')
        return _request_grant(
            actor_user_id=actor_user_id,
            principal_user_id=actor_user_id,
            target=_ScopeGrantTarget(instance_id, 'openbao_mount', '', _KUBESPRAY_MOUNT),
            validity=ScopeGrantValidity(now, now + timedelta(minutes=15)),
            reason_code=KUBESPRAY_METADATA_REVIEW_REASON,
            permission_key=_SUPPORTED_PERMISSION,
            metadata_self_request=True,
        )


def approve_kubespray_metadata_grant(
    *,
    policy_id: str,
    approver_user_id: int,
    expected_revision: int,
) -> ScopeAccessPolicy:
    """Only the dedicated local checker may approve this marker."""
    with _rollback_incomplete_grant_transition():
        begin_security_review_transaction()
        return _approve_scope_grant(
            policy_id=policy_id,
            approver_user_id=approver_user_id,
            expected_revision=expected_revision,
            kubespray_metadata=True,
        )


def approve_scope_grant(
    *,
    policy_id: str,
    approver_user_id: int,
    expected_revision: int,
) -> ScopeAccessPolicy:
    """Independently approve an exact ordinary draft and commit audit atomically."""
    return _approve_scope_grant(
        policy_id=policy_id,
        approver_user_id=approver_user_id,
        expected_revision=expected_revision,
    )


def _approve_scope_grant(
    *,
    policy_id: str,
    approver_user_id: int,
    expected_revision: int,
    kubespray_metadata: bool = False,
) -> ScopeAccessPolicy:
    require_scope_grant_administrator(approver_user_id)
    with _rollback_incomplete_grant_transition():
        policy, current = _lock_current(policy_id)
        if (
            expected_revision != policy.current_revision
            or current.lifecycle_status != 'draft'
            or current.requested_by_user_id == approver_user_id
        ):
            raise ScopedGrantRejected('Grant approval is stale or is not independent.')
        if (current.change_reason == KUBESPRAY_METADATA_REVIEW_REASON) != kubespray_metadata:
            raise ScopedGrantRejected('Dedicated local metadata review required.')
        if kubespray_metadata:
            reviewer = db.session.get(User, approver_user_id, populate_existing=True, with_for_update={'of': User})
            if (
                reviewer is None
                or not reviewer.is_active
                or not reviewer.is_super_admin
                or reviewer.auth_source != 'database'
                or policy.principal_user_id == approver_user_id
                or current.requested_by_user_id != policy.principal_user_id
                or policy.permission_key != _SUPPORTED_PERMISSION
                or policy.scope_level != 'openbao_mount'
                or policy.provider_namespace != ''
                or policy.mount != _KUBESPRAY_MOUNT
            ):
                raise ScopedGrantRejected('Independent active Local Database Super Admin required.')
            _require_kubespray_metadata_principal(policy.principal_user_id)
            _require_kubespray_metadata_source(instance_id=policy.integration_instance_id, now=datetime.now(UTC))
        _require_supported_grant_scope(permission_key=policy.permission_key, scope_level=policy.scope_level)
        require_scope_grant_principal(policy.principal_user_id, policy.permission_key)
        _target(
            integration_instance_id=policy.integration_instance_id,
            scope_level=policy.scope_level,
            provider_namespace=policy.provider_namespace,
            mount=policy.mount,
        )
        approved_at = datetime.now(UTC)
        if _persisted_window(current.effective_until) <= approved_at:
            raise ScopedGrantRejected('Grant validity has expired.')
        revision = ScopeAccessPolicyRevision()
        revision.policy_id = policy.id
        revision.revision_number = expected_revision + 1
        revision.lifecycle_status = 'active'
        # The draft's review window and the approved metadata visibility window are distinct.
        revision.effective_from = approved_at if kubespray_metadata else current.effective_from
        revision.effective_until = (
            approved_at + timedelta(minutes=15) if kubespray_metadata else current.effective_until
        )
        revision.requested_by_user_id = current.requested_by_user_id
        revision.approved_by_user_id = approver_user_id
        revision.approved_at = approved_at
        revision.change_reason = current.change_reason
        db.session.add(revision)
        policy.current_revision = revision.revision_number
        db.session.flush()
        commit_scope_grant_transition(
            actor_user_id=approver_user_id,
            policy=policy,
            revision_number=revision.revision_number,
            event_type='access_scope_grant_approved',
            label='Scoped Grant Approved',
        )
    return policy


def revoke_scope_grant(
    *,
    policy_id: str,
    actor_user_id: int,
    expected_revision: int,
) -> ScopeAccessPolicy:
    """Immediately revoke a current active grant, retaining immutable history."""
    require_scope_grant_administrator(actor_user_id)
    with _rollback_incomplete_grant_transition():
        policy, current = _lock_current(policy_id)
        if (
            policy.scope_level == 'credential_issuer'
            or expected_revision != policy.current_revision
            or current.lifecycle_status != 'active'
        ):
            raise ScopedGrantRejected('Scoped grant is not active or revision has changed.')
        revision = ScopeAccessPolicyRevision()
        revision.policy_id = policy.id
        revision.revision_number = expected_revision + 1
        revision.lifecycle_status = 'revoked'
        revision.effective_from = current.effective_from
        revision.effective_until = current.effective_until
        revision.requested_by_user_id = actor_user_id
        revision.approved_by_user_id = current.approved_by_user_id
        revision.approved_at = current.approved_at
        revision.change_reason = 'revocation'
        db.session.add(revision)
        policy.current_revision = revision.revision_number
        db.session.flush()
        commit_scope_grant_transition(
            actor_user_id=actor_user_id,
            policy=policy,
            revision_number=revision.revision_number,
            event_type='access_scope_grant_revoked',
            label='Scoped Grant Revoked',
        )
    return policy
