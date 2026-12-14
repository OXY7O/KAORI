"""Bounded, metadata-only read model for local issuer preparation."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from app.access.scope_policy import lock_explicit_permissions
from app.extensions.db import db
from app.models.scope_access import ScopeAccessPolicy, ScopeAccessPolicyRevision
from app.models.secrets_pki import SecretCredentialIssuerChallenge, SecretCredentialIssuerRevision
from app.secrets_pki.credential_issuer_resolution import issuer_possession_statement
from app.secrets_pki.issuer_authority import DeploymentAuthority
from app.secrets_pki.issuer_lifecycle import _challenge

_REQUEST = 'secrets_pki.request_credential_issuer'
_APPROVE = 'secrets_pki.approve_credential_issuer'
_REVOKE = 'secrets_pki.revoke_credential_issuer'
_ADMIN = {'roles.manage', 'users.manage', 'secrets_pki.view'}


class IssuerPreparationUnavailable(ValueError):
    """This actor has no view of the scoped issuer preparation."""


class IssuerPreparationConflict(ValueError):
    """Issuer records cannot be projected unambiguously."""


def project_issuer_preparation(authority: DeploymentAuthority, actor_id: int) -> dict[str, Any]:
    """Bounded canonical metadata; independent receipt and local source already checked."""
    scope = authority.scope
    admin = lock_explicit_permissions(actor_id, _ADMIN)
    owner = actor_id == authority.source_owner_id and lock_explicit_permissions(
        actor_id, {_REQUEST, 'secrets_pki.view'}
    )
    checker = actor_id == authority.checker_id and lock_explicit_permissions(actor_id, {_APPROVE, 'secrets_pki.view'})
    revoker = actor_id == authority.checker_id and lock_explicit_permissions(actor_id, {_REVOKE, 'secrets_pki.view'})
    if not (admin or owner or checker or revoker):
        raise IssuerPreparationUnavailable('No scoped issuer preparation access.')
    p, v = ScopeAccessPolicy, ScopeAccessPolicyRevision
    query = (
        select(p, v)
        .select_from(p)
        .join(v, (v.policy_id == p.id) & (v.revision_number == p.current_revision))
        .where(
            p.scope_level == 'credential_issuer',
            p.integration_instance_id == scope.instance_id,
            p.provider_namespace == scope.provider_namespace,
            p.mount == scope.mount,
            p.issuer_deployment_ref == scope.deployment_ref,
            p.permission_key.in_((_REQUEST, _APPROVE, _REVOKE)),
        )
        .order_by(p.id)
        .limit(33)
    )
    if not admin:
        query = query.where(p.principal_user_id == actor_id)
    records = db.session.execute(query).all()
    if len(records) > 32:
        raise IssuerPreparationConflict('Issuer preparation state is ambiguous.')
    now = datetime.now(UTC)
    rows = [
        {
            'id': policy.id,
            'principal': policy.principal_user_id,
            'permission': {_REQUEST: 'Owner', _APPROVE: 'Checker', _REVOKE: 'Revoker'}[policy.permission_key],
            'state': rev.lifecycle_status,
            'revision': rev.revision_number,
            'expires': rev.effective_until,
            'approve': admin
            and rev.lifecycle_status == 'draft'
            and rev.effective_until > now
            and actor_id not in (policy.principal_user_id, rev.requested_by_user_id),
        }
        for policy, rev in records
    ]
    latest = db.session.scalar(
        select(SecretCredentialIssuerRevision)
        .where(
            SecretCredentialIssuerRevision.integration_instance_id == scope.instance_id,
            SecretCredentialIssuerRevision.provider_namespace == scope.provider_namespace,
            SecretCredentialIssuerRevision.mount == scope.mount,
        )
        .order_by(SecretCredentialIssuerRevision.revision_number.desc())
        .limit(1)
    )
    if latest is not None and (
        latest.provider_key != scope.provider_key or latest.deployment_ref != scope.deployment_ref
    ):
        raise IssuerPreparationConflict('Issuer preparation state is ambiguous.')
    challenge = None
    if latest is not None and latest.lifecycle_status == 'draft' and (owner or checker):
        model = SecretCredentialIssuerChallenge
        pending = db.session.scalars(
            select(model)
            .where(
                model.integration_instance_id == scope.instance_id,
                model.provider_key == scope.provider_key,
                model.provider_namespace == scope.provider_namespace,
                model.mount == scope.mount,
                model.deployment_ref == scope.deployment_ref,
                model.revision_number == latest.revision_number + 1,
                model.lifecycle_status == 'pending',
                model.expires_at > now,
            )
            .limit(2)
        ).all()
        if len(pending) == 1:
            statement = issuer_possession_statement(_challenge(scope, pending[0]))
            if statement is not None:
                challenge = {
                    'digest': pending[0].challenge_sha256,
                    'statement': statement.decode('ascii'),
                    'expires': pending[0].expires_at,
                }
    return {
        'admin': admin,
        'owner': owner,
        'checker': checker,
        'revoker': revoker,
        'grants': rows,
        'state': latest.lifecycle_status if latest is not None else 'not_recorded',
        'revision': latest.revision_number if latest is not None else 0,
        'challenge': challenge,
    }
