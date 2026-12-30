"""Explicit source-only owner request for public SSH evidence preparation.

This audit event is not material access, issuer enrollment, scoped grant,
trust or execution approval. A protected controller must separately verify
its installer and consume the exact one-time signed attempt.
"""

from __future__ import annotations

import re
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.access.scope_policy import lock_explicit_permissions
from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.managed_ssh_evidence_status import current_controller_status
from app.infrastructure_automation.security_review import begin_security_review_transaction
from app.models.audit import AuditEvent
from app.models.user import User
from scripts.devcontainer.credential_evidence_intake import (
    PublicationSelection,
    _current_draft_rows,
    cohort_reference,
    qualify_current_publication_selection,
)

_TARGET = 'automation_managed_ssh_evidence_request'
_ACTION = 'automation.ssh_evidence.requested'
_SCHEMA = 'kaori.local.managed_ssh_evidence_request.v1'
_REQUIRED = {
    'integrations.manage',
    'inventory.view',
    'secrets_pki.view',
    'secrets_pki.use_automation_credential',
    'jobs.execute',
    'roles.manage',
    'users.manage',
}


def _deny():
    return ValueError('Managed SSH evidence request is unavailable or unqualified.')


def _digest(value):
    return type(value) is str and re.fullmatch(r'[a-f0-9]{64}', value) is not None


def _fields(selection, rows, *, actor, connection_id, plan_ref, install_ref, nonce):
    if (
        type(selection) is not PublicationSelection
        or type(connection_id) is not int
        or connection_id <= 0
        or actor is None
        or type(actor.id) is not int
        or actor.id != selection.native.deployment.source_owner_id
        or actor.id == selection.native.deployment.checker_id
        or actor.is_active is not True
        or actor.auth_source != 'database'
        or type(actor.role_id) is not int
        or actor.role_id <= 0
        or type(actor.is_super_admin) is not bool
        or len(rows) != 6
        or any(p.principal_user_id != actor.id or r.requested_by_user_id != actor.id for p, _, r in rows)
        or not all(
            _digest(v)
            for v in (
                selection.cohort_ref,
                selection.issuer_evidence_ref,
                selection.native.deployment.evidence_ref,
                plan_ref,
                install_ref,
                nonce,
            )
        )
    ):
        raise _deny()
    return {
        'schema': _SCHEMA,
        'purpose': 'prepare-public-ssh-evidence',
        'state': 'requested',
        'connection_id': connection_id,
        'requester_id': actor.id,
        'requester_access': [actor.role_id, actor.auth_source, actor.is_super_admin],
        'cohort_ref': selection.cohort_ref,
        'issuer_ref': selection.issuer_evidence_ref,
        'deployment_ref': selection.native.deployment.evidence_ref,
        'plan_ref': plan_ref,
        'install_ref': install_ref,
        'nonce': nonce,
    }


def build_request(selection, rows, *, actor, connection_id, plan_ref, install_ref, now, nonce):
    try:
        fields = _fields(
            selection,
            rows,
            actor=actor,
            connection_id=connection_id,
            plan_ref=plan_ref,
            install_ref=install_ref,
            nonce=nonce,
        )
        if now.utcoffset() != timedelta(0) or not selection.issued_at <= now < selection.expires_at:
            raise _deny()
        expiry = min(now + timedelta(minutes=10), selection.expires_at - timedelta(seconds=300))
        if expiry <= now:
            raise _deny()
        return {**fields, 'requested_at': now.isoformat(), 'expires_at': expiry.isoformat()}
    except Exception:
        raise _deny() from None


def request_matches(record, selection, rows, *, actor, connection_id, plan_ref, install_ref, now):
    try:
        requested = datetime.fromisoformat(record['requested_at'])
        expires = datetime.fromisoformat(record['expires_at'])
        if (
            requested.utcoffset() != timedelta(0)
            or expires.utcoffset() != timedelta(0)
            or now.utcoffset() != timedelta(0)
            or not requested
            <= now
            < expires
            <= min(requested + timedelta(minutes=10), selection.expires_at - timedelta(seconds=300))
        ):
            return False
        expected = _fields(
            selection,
            rows,
            actor=actor,
            connection_id=connection_id,
            plan_ref=plan_ref,
            install_ref=install_ref,
            nonce=record['nonce'],
        )
        return canonical_statement(record) == canonical_statement(
            {**expected, 'requested_at': requested.isoformat(), 'expires_at': expires.isoformat()}
        )
    except Exception:
        return False


def _latest(connection_id: int, *, lock: bool):
    query = (
        select(AuditEvent)
        .where(
            AuditEvent.target_type == _TARGET, AuditEvent.target_id == str(connection_id), AuditEvent.action == _ACTION
        )
        .order_by(AuditEvent.id.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )
    if lock:
        query = query.with_for_update(of=AuditEvent)
    return db.session.scalar(query)


def _selection_rows(connection_id, now):
    selection = qualify_current_publication_selection(connection_id=connection_id, now=now, managed=True)
    _, rows = _current_draft_rows(connection_id=connection_id, now=now)
    if cohort_reference(rows, connection_id=connection_id) != selection.cohort_ref:
        raise _deny()
    return selection, rows


def request_managed_evidence(
    *,
    actor_id: int,
    connection_id: int,
    plan_ref: str,
    install_ref: str,
    expected_cohort: str,
    now: datetime | None = None,
) -> dict:
    """Append one owner request per exact cohort; no retry of expired attempt."""
    stage = 'transaction'
    try:
        begin_security_review_transaction()
        now = now or datetime.now(UTC)
        stage = 'actor-permissions'
        if not lock_explicit_permissions(actor_id, _REQUIRED):
            raise _deny()
        actor = db.session.get(User, actor_id, with_for_update={'of': User}, populate_existing=True)
        stage = 'current-cohort'
        selection, rows = _selection_rows(connection_id, now)
        stage = 'controller-status'
        status = current_controller_status(selection, connection_id=connection_id, now=now)
        if (
            selection.cohort_ref != expected_cohort
            or status is None
            or status['status'] not in ('idle', 'ready')
            or status['plan_ref'] != plan_ref
            or status['install_ref'] != install_ref
        ):
            raise _deny()
        stage = 'request-history'
        previous = _latest(connection_id, lock=True)
        if previous is not None and (previous.metadata_json or {}).get('cohort_ref') == selection.cohort_ref:
            value = previous.metadata_json
            if previous.actor_user_id != actor_id or not request_matches(
                value,
                selection,
                rows,
                actor=actor,
                connection_id=connection_id,
                plan_ref=plan_ref,
                install_ref=install_ref,
                now=now,
            ):
                raise _deny()
            db.session.rollback()
            return value
        stage = 'owner-request'
        value = build_request(
            selection,
            rows,
            actor=actor,
            connection_id=connection_id,
            plan_ref=plan_ref,
            install_ref=install_ref,
            now=now,
            nonce=secrets.token_hex(32),
        )
        db.session.add(
            AuditEvent(
                actor_user_id=actor_id,
                target_type=_TARGET,
                target_id=str(connection_id),
                action=_ACTION,
                summary='Public SSH evidence preparation requested',
                metadata_json=value,
            )
        )
        stage = 'audit-commit'
        db.session.commit()
        return value
    except Exception:
        db.session.rollback()
        raise ValueError('Managed SSH evidence request refused at ' + stage) from None


def current_managed_request(
    *, connection_id: int, plan_ref: str, install_ref: str, now: datetime, strict_read: bool = False
) -> dict | None:
    """Read committed request, independently requalify exact authority, never mutate."""
    try:
        # Match the maker view/writer lock order: actor, permissions, cohort,
        # then the audit event. Never hold its row while waiting for the actor.
        hint = _latest(connection_id, lock=False)
        if hint is None or type(hint.actor_user_id) is not int or type(hint.id) is not int:
            return None
        event_id, actor_id = hint.id, hint.actor_user_id
        expected = canonical_statement(hint.metadata_json)
        if not lock_explicit_permissions(actor_id, _REQUIRED):
            return None
        actor = db.session.get(User, actor_id, with_for_update={'of': User}, populate_existing=True)
        selection, rows = _selection_rows(connection_id, now)
        event = _latest(connection_id, lock=True)
        if (
            event is None
            or event.id != event_id
            or event.actor_user_id != actor_id
            or canonical_statement(event.metadata_json) != expected
            or not request_matches(
                event.metadata_json,
                selection,
                rows,
                actor=actor,
                connection_id=connection_id,
                plan_ref=plan_ref,
                install_ref=install_ref,
                now=now,
            )
        ):
            return None
        return event.metadata_json
    except SQLAlchemyError:
        if strict_read:
            raise ValueError('Managed SSH evidence request read refused.') from None
        return None
    except Exception:
        return None
    finally:
        db.session.rollback()
