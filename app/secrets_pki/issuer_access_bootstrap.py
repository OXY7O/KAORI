"""Read-only proposal for initial issuer role eligibility (#724, #5245).

A current signed deployment receipt binds the principals and scope. It is
NOT approval to assign either role, change Access policy, or create a grant.
No caller can use this module to mutate an account or elevate a permission.
"""

from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from sqlalchemy import select
from sqlalchemy.orm import load_only

from app.access.rbac.defaults import DEFAULT_PERMISSIONS
from app.access.rbac.service import expand_permission_keys
from app.access.roles.service import role_version_token
from app.access.users.service import user_version_token
from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.openbao.inventory_scope import (
    current_local_inventory_source,
)
from app.models.audit import AuditEvent
from app.models.integration import IntegrationInstance
from app.models.rbac import Permission
from app.models.scope_access import ScopeAccessPolicy
from app.models.secrets_pki import SecretCredentialIssuerRevision
from app.models.user import User
from app.secrets_pki.issuer_authority import DeploymentAuthority, inspect_signed_authority, resolve_deployment_reference
from app.secrets_pki.issuer_setup_scope import native_setup_deployment

REQUEST = 'secrets_pki.request_credential_issuer'
APPROVE = 'secrets_pki.approve_credential_issuer'
REVOKE = 'secrets_pki.revoke_credential_issuer'
_ISSUER_KEYS = frozenset({REQUEST, APPROVE, REVOKE})
_REQUIRED = frozenset({'roles.manage', 'users.manage', 'secrets_pki.view'})
_KNOWN_KEYS = frozenset(item[0] for item in DEFAULT_PERMISSIONS)
_PURPOSE = 'kaori.access.initial_issuer_role_assignment.v1'


class IssuerAccessBootstrapDenied(ValueError):
    """Sanitized denial. Never includes participant identifiers or role content."""


def _deny() -> IssuerAccessBootstrapDenied:
    return IssuerAccessBootstrapDenied('Initial issuer Access plan is not qualified.')


@dataclass(frozen=True, slots=True, repr=False)
class PrincipalAccessSnapshot:
    actor_id: int
    role_id: int
    role_version: str
    user_version: str
    permissions: frozenset[str]
    active: bool
    local: bool
    super_admin: bool


@dataclass(frozen=True, slots=True, repr=False)
class ProposedRoleAssignment:
    principal: PrincipalAccessSnapshot
    additions: tuple[str, ...]
    desired_permissions: tuple[str, ...]


@dataclass(frozen=True, slots=True, repr=False)
class InitialIssuerAccessPlan:
    authorization_digest: str
    assignments: tuple[ProposedRoleAssignment, ...]
    expires_at: datetime
    deployment_ref: str
    deployment_evidence_ref: str

    @property
    def requires_operator_authorization(self) -> bool:
        return bool(self.assignments)

    @property
    def assignment_authorized(self) -> bool:
        """The plan never establishes role assignment authority."""
        return False


def _principal_payload(principal: PrincipalAccessSnapshot) -> dict[str, object]:
    payload = asdict(principal)
    payload['permissions'] = sorted(principal.permissions)
    return payload


def _check_principal(
    principal: PrincipalAccessSnapshot, expected_id: int, required_issuer: frozenset[str], *, checker: bool
) -> None:
    if (
        type(principal.actor_id) is not int
        or principal.actor_id != expected_id
        or type(principal.role_id) is not int
        or principal.role_id <= 0
        or not principal.role_version
        or not principal.user_version
        or principal.active is not True
        or principal.local is not True
        or principal.super_admin is not checker
        or not _REQUIRED.issubset(principal.permissions)
        or not principal.permissions.issubset(_KNOWN_KEYS)
        or bool(principal.permissions & (_ISSUER_KEYS - required_issuer))
    ):
        raise _deny()


def build_initial_issuer_access_plan(
    deployment: DeploymentAuthority,
    owner: PrincipalAccessSnapshot,
    checker: PrincipalAccessSnapshot,
    *,
    now: datetime,
    issuer_history: bool = False,
) -> InitialIssuerAccessPlan:
    """Build an immutable proposal only; use prepare() for actual receipt/source readback."""
    if (
        not isinstance(deployment, DeploymentAuthority)
        or deployment.scope.provider_key != 'openbao'
        or deployment.source_owner_id == deployment.checker_id
        or now.utcoffset() is None
        or not deployment.issued_at <= now < deployment.expires_at
        or type(issuer_history) is not bool
    ):
        raise _deny()
    owner_required = frozenset({REQUEST})
    checker_required = frozenset({APPROVE, REVOKE})
    _check_principal(owner, deployment.source_owner_id, owner_required, checker=False)
    _check_principal(checker, deployment.checker_id, checker_required, checker=True)
    assignments = []
    for principal, required in ((owner, owner_required), (checker, checker_required)):
        desired = expand_permission_keys(principal.permissions | required)
        additions = desired - principal.permissions
        # No automatic dependency expansion or unrelated privilege elevation.
        if not additions.issubset(required):
            raise _deny()
        if additions:
            assignments.append(ProposedRoleAssignment(principal, tuple(sorted(additions)), tuple(sorted(desired))))
    # Initial bootstrap cannot restore an expired/revoked prior issuer or grant.
    # Once role eligibility exists, all later changes belong to normal Access.
    if assignments and issuer_history:
        raise _deny()
    payload = {
        'purpose': _PURPOSE,
        'scope': asdict(deployment.scope),
        'deployment_evidence_ref': deployment.evidence_ref,
        'expires_at': deployment.expires_at.isoformat(),
        'participants': [_principal_payload(owner), _principal_payload(checker)],
        'assignments': [
            {
                'actor_id': assignment.principal.actor_id,
                'additions': list(assignment.additions),
                'desired_permissions': list(assignment.desired_permissions),
            }
            for assignment in assignments
        ],
    }
    digest = sha256(canonical_statement(payload)).hexdigest()
    return InitialIssuerAccessPlan(
        digest, tuple(assignments), deployment.expires_at, deployment.scope.deployment_ref, deployment.evidence_ref
    )


def _read_principal(actor_id: int) -> PrincipalAccessSnapshot:
    user = db.session.scalar(
        select(User)
        .options(
            load_only(
                User.id,
                User.role_id,
                User.auth_source,
                User.account_is_active,
                User.is_super_admin,
                User.deleted_at,
                User.updated_at,
                User.auth_session_version,
            )
        )
        .where(User.id == actor_id)
        .execution_options(populate_existing=True)
    )
    if user is None or user.role_record is None or not user.role_record.is_active:
        raise _deny()
    role = user.role_record
    return PrincipalAccessSnapshot(
        actor_id=user.id,
        role_id=role.id,
        role_version=role_version_token(role),
        user_version=user_version_token(user),
        permissions=frozenset(role.permission_keys()),
        active=user.is_active,
        local=user.auth_source == 'database',
        super_admin=user.is_super_admin,
    )


def prepare_initial_issuer_access_plan(deployment_ref: str, *, now: datetime | None = None) -> InitialIssuerAccessPlan:
    """Common DevContainer/native preflight, no provider I/O or mutation.

    Intended for admitted installer/operator diagnostics, not an HTTP writer.
    A later writer must repeat all reads with canonical locks and transaction
    boundaries and consume explicit authorization for this exact plan digest.
    """
    current = now or datetime.now(UTC)
    deployment = resolve_deployment_reference(deployment_ref, now=current)
    if deployment is None or deployment.scope.provider_key != 'openbao':
        raise _deny()
    scope = deployment.scope
    source = db.session.get(IntegrationInstance, scope.instance_id, populate_existing=True)
    local = current_local_inventory_source(source, namespace=scope.provider_namespace, mount=scope.mount, lock=False)
    if local is not None:
        if (
            local.ownership != 'internal'
            or local.endpoint != deployment.transit.endpoint
            or local.cluster_id != deployment.transit.cluster_id
        ):
            raise _deny()
    else:
        # A configured but invalid runtime selector is a denial, not a native fallback.
        # Initial native setup may not have runtime selectors yet: use the exact
        # independently verified metadata-only selection, never enable provider access.
        if any(
            os.getenv(name)
            for name in ('KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID', 'KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT')
        ):
            raise _deny()
        if native_setup_deployment() != (scope, deployment.transit.endpoint, deployment.transit.cluster_id):
            raise _deny()
    owner = _read_principal(deployment.source_owner_id)
    checker = _read_principal(deployment.checker_id)
    registry_keys = set(db.session.scalars(select(Permission.key).where(Permission.key.in_(_ISSUER_KEYS))))
    if registry_keys != _ISSUER_KEYS:
        raise _deny()

    # Any prior lifecycle for this provider/namespace/mount prevents using
    # initial bootstrap as resurrection or recovery of an existing grant.
    grant = db.session.scalar(
        select(ScopeAccessPolicy.id)
        .where(
            ScopeAccessPolicy.scope_level == 'credential_issuer',
            ScopeAccessPolicy.integration_instance_id == scope.instance_id,
            ScopeAccessPolicy.provider_namespace == scope.provider_namespace,
            ScopeAccessPolicy.mount == scope.mount,
        )
        .limit(1)
    )
    issuer = db.session.scalar(
        select(SecretCredentialIssuerRevision.id)
        .where(
            SecretCredentialIssuerRevision.integration_instance_id == scope.instance_id,
            SecretCredentialIssuerRevision.provider_namespace == scope.provider_namespace,
            SecretCredentialIssuerRevision.mount == scope.mount,
        )
        .limit(1)
    )
    return build_initial_issuer_access_plan(
        deployment, owner, checker, now=current, issuer_history=grant is not None or issuer is not None
    )


@dataclass(frozen=True, slots=True, repr=False)
class InitialRoleAuthorization:
    """Verified intent only; not a capability to write outside canonical Access."""

    plan_sha256: str
    nonce: str
    evidence_ref: str
    expires_at: datetime


def inspect_initial_role_authorization(
    raw: bytes, pin: bytes, plan: InitialIssuerAccessPlan, *, now: datetime
) -> InitialRoleAuthorization:
    """Validate the separate purpose-bound operator statement against exact current plan."""
    verified = inspect_signed_authority(raw, pin, schema=_PURPOSE, now=now)
    if verified is None or not plan.assignments:
        raise _deny()
    payload, issued, expires, evidence_ref = verified
    nonce = payload.get('nonce')
    if (
        set(payload)
        != {
            'schema',
            'state',
            'plan_sha256',
            'deployment_ref',
            'deployment_evidence_ref',
            'issued_at',
            'expires_at',
            'nonce',
        }
        or payload['plan_sha256'] != plan.authorization_digest
        or payload['deployment_ref'] != plan.deployment_ref
        or payload['deployment_evidence_ref'] != plan.deployment_evidence_ref
        or expires > plan.expires_at
        or expires - issued > timedelta(minutes=10)
        or not isinstance(nonce, str)
        or re.fullmatch(r'[a-f0-9]{64}', nonce) is None
        or nonce == plan.authorization_digest
    ):
        raise _deny()
    return InitialRoleAuthorization(plan.authorization_digest, nonce, evidence_ref, expires)


def refuse_consumed_initial_role_authorization(proof: InitialRoleAuthorization) -> None:
    """Read durable Access consumption markers. A future writer must repeat under lock."""
    consumed = db.session.scalar(
        select(AuditEvent.id)
        .where(
            AuditEvent.action == 'access.initial_issuer_role_assignment',
            AuditEvent.target_type == 'access_initial_issuer_assignment',
            AuditEvent.target_id.in_((proof.plan_sha256, proof.nonce)),
        )
        .limit(1)
    )
    if consumed is not None:
        raise _deny()


def initial_role_intent_filename(digest: str, nonce: str) -> str:
    """Bound immutable name; both selectors remain authenticated inside the envelope."""
    if (
        any(not isinstance(value, str) or re.fullmatch(r'[a-f0-9]{64}', value) is None for value in (digest, nonce))
        or digest == nonce
    ):
        raise _deny()
    return 'access-bootstrap-' + sha256(f'{digest}:{nonce}'.encode('ascii')).hexdigest() + '.json'


def initial_role_intent_statement(plan: InitialIssuerAccessPlan, nonce: str, *, now: datetime) -> bytes:
    initial_role_intent_filename(plan.authorization_digest, nonce)
    expires = min(plan.expires_at, now + timedelta(minutes=5))
    if not plan.assignments or expires <= now:
        raise _deny()
    return canonical_statement(
        {
            'schema': _PURPOSE,
            'state': 'active',
            'plan_sha256': plan.authorization_digest,
            'deployment_ref': plan.deployment_ref,
            'deployment_evidence_ref': plan.deployment_evidence_ref,
            'nonce': nonce,
            'issued_at': now.isoformat(),
            'expires_at': expires.isoformat(),
        }
    )
