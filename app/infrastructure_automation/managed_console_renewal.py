"""Non-authorizing exact console renewal request (Development review lane).

The current canonical target is derived under the existing trust lifecycle
locks. No browser fingerprint, SSH material, or execution authority.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from uuid import UUID

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.ssh_trust_authority import ConsoleTarget

SCHEMA = 'kaori.automation.managed_console_renewal.v1'
ACTION = 'automation.console_renewal.requested'
TARGET_TYPE = 'automation_console_renewal_request'
REQUEST_LIFETIME = timedelta(minutes=10)


def digest(value):
    return type(value) is str and re.fullmatch(r'[a-f0-9]{64}', value) is not None


def utc(value):
    if type(value) is not str or len(value) > 40:
        raise ValueError('Console renewal time unavailable.')
    result = datetime.fromisoformat(value)
    if result.utcoffset() != timedelta(0) or result.isoformat() != value:
        raise ValueError('Console renewal time unavailable.')
    return result


def _target_valid(target):
    try:
        return (
            type(target) is ConsoleTarget
            and all(
                type(v) is int and v > 0
                for v in (
                    target.connection_id,
                    target.assignment_id,
                    target.revision_number,
                    target.requested_by_user_id,
                    target.verified_by_user_id,
                    target.ssh_port,
                )
            )
            and target.ssh_port <= 65535
            and target.requested_by_user_id != target.verified_by_user_id
            and str(UUID(target.host_id)) == target.host_id
            and digest(target.host_revision)
            and digest(target.reference_fingerprint)
            and type(target.address) is str
            and 0 < len(target.address) <= 255
            and type(target.host_key_digest) is str
            and re.fullmatch(r'sha256:[0-9a-f]{64}', target.host_key_digest) is not None
        )
    except (ValueError, TypeError, AttributeError):
        return False


def target_binding_ref(target):
    """Stable exact provider/host/access binding, distinct from a renewal attempt."""
    if not _target_valid(target):
        raise ValueError('Console renewal target unavailable.')
    fields = asdict(target)
    for key in ('revision_number', 'requested_by_user_id', 'verified_by_user_id'):
        del fields[key]
    return sha256(canonical_statement(fields)).hexdigest()


@dataclass(frozen=True, slots=True, repr=False)
class ConsoleRenewalIntent:
    target: ConsoleTarget
    record: bytes
    fingerprint: str
    issued_at: datetime
    expires_at: datetime


def build_renewal_request(target, *, revoked_revision, prior_evidence_ref, now, nonce):
    if (
        not _target_valid(target)
        or type(revoked_revision) is not int
        or revoked_revision < 2
        or target.revision_number != revoked_revision + 1
        or type(prior_evidence_ref) is not str
        or re.fullmatch(r'sha256:[0-9a-f]{64}', prior_evidence_ref) is None
        or not digest(nonce)
        or not isinstance(now, datetime)
        or now.utcoffset() != timedelta(0)
    ):
        raise ValueError('Console renewal request unavailable.')
    return dict(
        schema=SCHEMA,
        target_ref=sha256(canonical_statement({'target': asdict(target)})).hexdigest(),
        binding_ref=target_binding_ref(target),
        connection_id=target.connection_id,
        assignment_id=target.assignment_id,
        revoked_revision=revoked_revision,
        prior_evidence_ref=prior_evidence_ref,
        requester_id=target.requested_by_user_id,
        checker_id=target.verified_by_user_id,
        nonce=nonce,
        requested_at=now.isoformat(),
        expires_at=(now + REQUEST_LIFETIME).isoformat(),
        trust_authorized=False,
        execution_authorized=False,
    )


def qualify_renewal_request(record, target, *, revoked_revision, prior_evidence_ref, now):
    try:
        if type(record) is not dict or now.utcoffset() != timedelta(0):
            return None
        issued, expires = utc(record['requested_at']), utc(record['expires_at'])
        expected = build_renewal_request(
            target,
            revoked_revision=revoked_revision,
            prior_evidence_ref=prior_evidence_ref,
            now=issued,
            nonce=record['nonce'],
        )
        raw = canonical_statement(record)
        if raw != canonical_statement(expected) or not issued <= now < expires:
            return None
        return ConsoleRenewalIntent(target, raw, sha256(raw).hexdigest(), issued, expires)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None


def intent_current(intent, *, now):
    try:
        if type(intent) is not ConsoleRenewalIntent:
            return False
        record = json.loads(intent.record)
        return (
            qualify_renewal_request(
                record,
                intent.target,
                revoked_revision=record['revoked_revision'],
                prior_evidence_ref=record['prior_evidence_ref'],
                now=now,
            )
            == intent
        )
    except (ValueError, TypeError, KeyError):
        return False


def stage_console_renewal_request(assignment, prior, revoked, *, checker_id):
    """Stage the exact request in the existing revocation transaction, never commit here."""
    import secrets

    from app.extensions.db import db
    from app.infrastructure_automation.ssh_trust_authority import console_target
    from app.models.audit import AuditEvent
    from app.models.automation import AutomationHostAccessBinding

    binding = db.session.get(AutomationHostAccessBinding, assignment.id, populate_existing=True, with_for_update=True)
    if (
        binding is None
        or prior.lifecycle_status != 'active'
        or revoked.lifecycle_status != 'revoked'
        or prior.assignment_id != assignment.id
        or revoked.assignment_id != assignment.id
        or revoked.recorded_by_user_id != checker_id
        or prior.effective_until > revoked.recorded_at
        or revoked.revision_number != prior.revision_number + 1
    ):
        raise ValueError('Console renewal request unavailable.')
    target = console_target(
        assignment,
        binding,
        revision_number=revoked.revision_number + 1,
        requester_id=prior.requested_by_user_id,
        verifier_id=checker_id,
    )
    record = build_renewal_request(
        target,
        revoked_revision=revoked.revision_number,
        prior_evidence_ref=prior.evidence_ref,
        now=revoked.recorded_at,
        nonce=secrets.token_hex(32),
    )
    db.session.add(
        AuditEvent(
            actor_user_id=checker_id,
            target_type=TARGET_TYPE,
            target_id=str(assignment.id),
            action=ACTION,
            summary='Independent console renewal evidence requested',
            metadata_json=record,
            created_at=revoked.recorded_at,
        )
    )


def current_console_renewal_request(*, connection_id, assignment_id, checker_id, now):
    """Only fresh committed requests may be used by a producer."""
    return _console_renewal_request(
        connection_id=connection_id,
        assignment_id=assignment_id,
        checker_id=checker_id,
        now=now,
        for_projection=False,
    )


def _console_renewal_request(*, connection_id, assignment_id, checker_id, now, for_projection):
    """Read one committed request under existing canonical locks; caller rolls back.

    A plain revoked record, a notification, old console proof, or a valid UI
    session cannot substitute for an explicit exact renewal intent.
    """
    from sqlalchemy import select

    from app.extensions.db import db
    from app.infrastructure_automation.ssh_trust_authority import console_target
    from app.infrastructure_automation.ssh_trust_lifecycle import (
        _expired_renewal_target_current,
        _locked_revocation_target,
        latest_host_trust_revision,
    )
    from app.models.audit import AuditEvent
    from app.models.automation import AutomationHostAccessBinding, AutomationHostTrustRevision

    try:
        if any(type(v) is not int or v <= 0 for v in (connection_id, assignment_id, checker_id)):
            return None
        assignment = _locked_revocation_target(
            actor_id=checker_id, connection_id=connection_id, assignment_id=assignment_id
        )
        latest = latest_host_trust_revision(assignment.id, lock=True)
        if (
            latest is None
            or latest.lifecycle_status != 'revoked'
            or latest.revision_number < 2
            or latest.recorded_by_user_id != checker_id
        ):
            return None
        prior = db.session.scalar(
            select(AutomationHostTrustRevision)
            .where(
                AutomationHostTrustRevision.assignment_id == assignment.id,
                AutomationHostTrustRevision.revision_number == latest.revision_number - 1,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if (
            prior is None
            or prior.lifecycle_status != 'active'
            or prior.effective_until > latest.recorded_at
            or not _expired_renewal_target_current(assignment, prior, actor_id=checker_id, now=now)
            or any(
                getattr(prior, k) != getattr(latest, k)
                for k in (
                    'host_revision',
                    'reference_fingerprint',
                    'address',
                    'ssh_port',
                    'algorithm',
                    'public_key',
                    'host_key_digest',
                    'source_kind',
                    'evidence_ref',
                    'requested_by_user_id',
                    'verified_by_user_id',
                    'verified_at',
                    'effective_until',
                )
            )
        ):
            return None
        binding = db.session.get(
            AutomationHostAccessBinding, assignment.id, populate_existing=True, with_for_update=True
        )
        if binding is None:
            return None
        target = console_target(
            assignment,
            binding,
            revision_number=latest.revision_number + 1,
            requester_id=prior.requested_by_user_id,
            verifier_id=checker_id,
        )
        event = db.session.scalar(
            select(AuditEvent)
            .where(
                AuditEvent.target_type == TARGET_TYPE,
                AuditEvent.target_id == str(assignment.id),
                AuditEvent.action == ACTION,
            )
            .order_by(AuditEvent.id.desc())
            .limit(1)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if event is None or event.actor_user_id != checker_id or event.created_at != latest.recorded_at:
            return None
        intent = qualify_renewal_request(
            event.metadata_json,
            target,
            revoked_revision=latest.revision_number,
            prior_evidence_ref=prior.evidence_ref,
            # Display-only projection may inspect the exact expired request
            # at its issuance, never authorizing a producer or another nonce.
            now=event.created_at if for_projection else now,
        )
        if intent is None or intent.issued_at != latest.recorded_at or intent.issued_at > now:
            return None
        return intent
    except Exception:
        return None


def managed_console_renewal_rows(connection_id, checker_id, *, now):
    """Bounded redacted projection for the existing Checker table, not a new queue."""
    from sqlalchemy import String, cast, exists, select

    from app.extensions.db import db
    from app.infrastructure_automation.ssh_trust_authority import resolve_console_evidence
    from app.models.audit import AuditEvent
    from app.models.automation import AutomationHostAsset, AutomationInventoryAssignment
    from app.models.user import User

    assignment = AutomationInventoryAssignment
    candidates = db.session.execute(
        select(assignment.id, AutomationHostAsset.name)
        .join(AutomationHostAsset, AutomationHostAsset.id == assignment.host_id)
        .where(
            assignment.integration_instance_id == connection_id,
            assignment.enabled.is_(True),
            exists(
                select(AuditEvent.id).where(
                    AuditEvent.target_type == TARGET_TYPE,
                    AuditEvent.action == ACTION,
                    AuditEvent.target_id == cast(assignment.id, String),
                    AuditEvent.actor_user_id == checker_id,
                )
            ),
        )
        .order_by(AutomationHostAsset.name, assignment.id)
        .limit(33)
    ).all()
    if len(candidates) > 32:
        raise ValueError('Console renewal queue exceeds its bound.')
    result = []
    for assignment_id, host in candidates:
        try:
            intent = _console_renewal_request(
                connection_id=connection_id,
                assignment_id=assignment_id,
                checker_id=checker_id,
                now=now,
                for_projection=True,
            )
            if intent is None:
                continue
            requester = db.session.get(User, intent.target.requested_by_user_id)
            if requester is None:
                continue
            evidence = resolve_console_evidence(intent.target, now=now)
            result.append(
                dict(
                    assignment_id=assignment_id,
                    host=host,
                    principal=requester.username,
                    state='trust_only',
                    revision=0,
                    expires=None,
                    trust_revision=intent.target.revision_number - 1,
                    trust_available=True,
                    trust_expired=False,
                    trust_expires=None,
                    approval_ready=False,
                    trust_ready=False,
                    renewal_ready=False,
                    renewal_status=(
                        'evidence_available'
                        if evidence is not None
                        else 'review_required'
                        if now >= intent.expires_at
                        else 'awaiting_evidence'
                    ),
                    renewal_expires=intent.expires_at,
                )
            )
        finally:
            db.session.rollback()
    return result
