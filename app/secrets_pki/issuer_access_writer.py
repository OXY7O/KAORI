"""Operator-only initial issuer role assignment using canonical Access persistence.

No HTTP route or general self-edit exception. A signed deployment receipt alone
never authorizes this transaction. Never creates a scoped grant or provider role.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

from sqlalchemy import select, text

from app.access.roles.service import _stage_custom_role, validate_custom_role_slug
from app.common.admin_audit import record_admin_event
from app.extensions.db import db
from app.models.audit import AuditEvent
from app.models.rbac import Permission, Role
from app.models.user import User
from app.secrets_pki.issuer_access_bootstrap import (
    ProposedRoleAssignment,
    _deny,
    initial_role_intent_filename,
    inspect_initial_role_authorization,
    prepare_initial_issuer_access_plan,
    refuse_consumed_initial_role_authorization,
)
from app.secrets_pki.issuer_authority import _AUTHORITY_DIR
from app.security.authority_files import read_authority_file


def _read_operator_authority(digest: str, nonce: str) -> tuple[bytes, bytes]:
    if re.fullmatch(r'[a-f0-9]{64}', digest) is None:
        raise _deny()
    pin = read_authority_file(_AUTHORITY_DIR, 'root.pub')
    raw = read_authority_file(_AUTHORITY_DIR, initial_role_intent_filename(digest, nonce))
    if pin is None or raw is None:
        raise _deny()
    return pin, raw


def _stage_assignment(item: ProposedRoleAssignment, digest: str) -> None:
    user = db.session.get(User, item.principal.actor_id, populate_existing=True)
    role = db.session.get(Role, item.principal.role_id, populate_existing=True)
    if user is None or role is None or user.role_id != role.id:
        raise _deny()
    keys = set(item.desired_permissions)
    catalog = {p.key: p.id for p in db.session.scalars(select(Permission).where(Permission.key.in_(keys)))}
    if set(catalog) != keys:
        raise _deny()
    segment = 'checker' if item.principal.super_admin else 'owner'
    slug = f'issuer_{segment}_{digest[:20]}'
    validate_custom_role_slug(slug)
    successor = _stage_custom_role(
        actor=None,
        slug=slug,
        display_name=f'Issuer {segment.title()} Access',
        description='Initial independently authorized issuer eligibility.',
        is_active=True,
        effective_permission_ids=set(catalog.values()),
        clone_source=role,
    )
    db.session.flush()
    db.session.expire(successor, ['permissions'])
    if successor.permission_keys() != keys:
        raise _deny()
    # Restricted operator-only assignment; preserve every other user field.
    user.role_record = successor
    user.auth_session_version = max(int(user.auth_session_version or 1), 1) + 1
    user.updated_at = datetime.now(UTC)
    record_admin_event(
        actor=None,
        action='user.updated',
        target=user,
        summary='Initial issuer Access eligibility assigned by deployment authority.',
        metadata={'role': successor.name, 'plan_sha256': digest, 'session_invalidated': True},
    )


def assign_initial_issuer_access(deployment_ref: str, expected_digest: str, nonce: str) -> int:
    """One atomic initial assignment; must run from a clean PostgreSQL operator session."""
    session = db.session()
    if session.in_transaction() or session.new or session.dirty or session.deleted:
        raise _deny()
    if not isinstance(expected_digest, str) or re.fullmatch(r'[a-f0-9]{64}', expected_digest) is None:
        raise _deny()
    try:
        with session.begin():
            if db.engine.dialect.name != 'postgresql':
                raise _deny()
            # Rare bounded installer operation. Lock fixed tables because absent
            # history/consumption rows cannot be protected with row locks. All
            # ordinary writers conflict; timeout (including deadlock) rolls back.
            session.execute(text('SET TRANSACTION ISOLATION LEVEL READ COMMITTED'))
            session.execute(text("SET LOCAL lock_timeout = '5s'"))
            session.execute(
                text(
                    'LOCK TABLE access_scope_policies, audit_events, integration_instances, '
                    'openbao_instances, permissions, role_permissions, roles, '
                    'secrets_pki_credential_issuer_revisions, users IN SHARE ROW EXCLUSIVE MODE'
                )
            )
            plan = prepare_initial_issuer_access_plan(deployment_ref)
            if plan.authorization_digest != expected_digest or not plan.assignments:
                raise _deny()
            pin, raw = _read_operator_authority(expected_digest, nonce)
            proof = inspect_initial_role_authorization(raw, pin, plan, now=datetime.now(UTC))
            if proof.nonce != nonce:
                raise _deny()
            refuse_consumed_initial_role_authorization(proof)
            for item in plan.assignments:
                _stage_assignment(item, expected_digest)
            # Re-read protected custody just before commit, not an expired or
            # replaced authorization after role cloning. No provider IO involved.
            check_pin, check_raw = _read_operator_authority(expected_digest, nonce)
            if inspect_initial_role_authorization(check_raw, check_pin, plan, now=datetime.now(UTC)) != proof:
                raise _deny()
            for marker in (proof.plan_sha256, proof.nonce):
                session.add(
                    AuditEvent(
                        actor_user_id=None,
                        action='access.initial_issuer_role_assignment',
                        target_type='access_initial_issuer_assignment',
                        target_id=marker,
                        summary='Deployment-authorized initial issuer Access assignment.',
                        metadata_json={'plan_sha256': proof.plan_sha256, 'evidence_ref': proof.evidence_ref},
                    )
                )
            session.flush()
            return len(plan.assignments)
    finally:
        # Context manager commits only on success; never retain a failed transaction.
        if session.in_transaction():
            session.rollback()
