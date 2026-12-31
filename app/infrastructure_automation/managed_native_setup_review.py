"""Explicit Development owner approval of an exact public native setup offer.

The independently installed host service prepares the offer. This app records
only the owner's decision, not a provider enrollment, issuer grant, custody
change, host access or operational admission. The service independently reads
and requalifies the committed exact decision before it can sign the package.
"""

from __future__ import annotations

import os
import posixpath
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from sqlalchemy import and_, or_, select

from app.access.scope_policy import lock_explicit_permissions
from app.common.credential_version_proof import canonical_statement as canonical
from app.extensions.db import db
from app.infrastructure_automation.kubernetes.inventory_document import is_source_only_inventory_preparation
from app.infrastructure_automation.remote_combined_technical_source import (
    TECHNICAL_CANDIDATE_SHA,
    CombinedTechnicalSourceReview,
    combined_technical_source_fingerprint,
)
from app.infrastructure_automation.security_review import begin_security_review_transaction
from app.models.audit import AuditEvent
from app.models.integration import IntegrationInstance
from app.models.user import User
from app.secrets_pki.issuer_authority import resolve_deployment_authority
from app.security.authority_files import read_authority_file
from scripts.devcontainer import combined_native_review_offer as offer
from scripts.devcontainer.portable_docker import VOLUME, private_subpath
from scripts.devcontainer.portable_native_setup_display import _hex, _utc

_REQUIRED = {
    'integrations.manage',
    'inventory.view',
    'secrets_pki.view',
    'secrets_pki.use_automation_credential',
    'jobs.execute',
    'jobs.view',
    'secrets_pki.request_credential_issuer',
}
_TARGET = 'automation_native_source_owner_approval'
_ACTION = 'automation.native_source_setup.approved'
_SCHEMA = 'kaori.automation.native_source_owner_approval.v1'
READER = Path(offer.READER)
LABELS = {
    'dns_resolution': 'DNS Resolution',
    'network_path_policy': 'Network Policy',
    'privileged_identity': 'Privilege Eligibility',
    'independent_clock_reference': 'Clock Reference',
}


def _deny():
    return ValueError('Managed native setup approval unavailable or changed')


def _mount(project):
    suffix = '/volumes/' + VOLUME + '/_data/' + private_subpath(project, offer.RELATIVE)
    target = str(READER)
    rows = [
        row
        for line in Path('/proc/self/mountinfo').read_text(encoding='ascii').splitlines()
        if len(row := line.split()) > 8 and (row[4] == target or row[4].startswith(target + '/'))
    ]
    return (
        len(rows) == 1
        and rows[0][4] == target
        and rows[0][3].endswith(suffix)
        and posixpath.normpath(rows[0][3]) == rows[0][3]
        and 'ro' in rows[0][5].split(',')
        and 'rw' not in rows[0][5].split(',')
        and READER.resolve(strict=True) == READER
        and bool(os.statvfs(READER).f_flag & os.ST_RDONLY)
    )


def read_current_offer(*, now):
    """Fixed root-owned public mailbox, not a caller-selected path."""
    try:
        raw = read_authority_file(READER, offer.FILE, max_bytes=offer.LIMIT)
        data = offer.parse_review_offer(raw, now=now)
        if (
            not _mount(data['scope']['project'])
            or read_authority_file(READER, offer.FILE, max_bytes=offer.LIMIT) != raw
        ):
            return None
        if not _mount(data['scope']['project']):
            return None
        return raw
    except Exception:
        return None


def _deployment(now):
    # Existing independent signed authority is used only to identify the
    # selected deployment and its source Owner. No scoped grant is requested,
    # inspected or granted by this public setup decision.
    from app.secrets_pki.issuer_web import local_issuer_setup_review_scope

    scope = local_issuer_setup_review_scope()
    return None if scope is None else resolve_deployment_authority(scope, now=now)


def _access(actor):
    if (
        actor is None
        or type(actor.id) is not int
        or actor.id <= 0
        or actor.is_active is not True
        or actor.auth_source != 'database'
        or type(actor.role_id) is not int
        or actor.role_id <= 0
        or type(actor.is_super_admin) is not bool
    ):
        raise _deny()
    return [actor.role_id, actor.auth_source, actor.is_super_admin]


@dataclass(frozen=True, slots=True, repr=False)
class OwnerReviewContext:
    offer_raw: bytes
    offer_data: dict
    actor_id: int
    actor_access: tuple
    fingerprint: str
    guard: str


def qualify_context(raw, *, source, connection, authority, actor, now):
    data = offer.parse_review_offer(raw, now=now)
    scope = data['scope']
    access = _access(actor)
    if (
        type(source) is not CombinedTechnicalSourceReview
        or source.revision != TECHNICAL_CANDIDATE_SHA
        or source.fingerprint != combined_technical_source_fingerprint()
        or source.fingerprint != scope['source_review_fingerprint']
        or source.execution_authorized is not False
        or source.mutation_authorized is not False
        or connection is None
        or connection.id != scope['connection_id']
        or connection.environment != 'development'
        or not is_source_only_inventory_preparation(connection)
        or connection.metadata_json.get('execution_environment_digest') != scope['ee_digest']
        or authority is None
        or authority.scope.provider_key != 'openbao'
        or authority.scope.deployment_ref != data['deployment_ref']
        or authority.evidence_ref != data['deployment_evidence_ref']
        or authority.transit.cluster_id != scope['cluster']
        or authority.source_owner_id != data['source_owner_id']
        or authority.checker_id != data['checker_id']
        or actor.id != authority.source_owner_id
        or actor.id == authority.checker_id
        or not authority.issued_at <= _utc(data['issued_at']) <= now < _utc(data['expires_at']) <= authority.expires_at
    ):
        raise _deny()
    fingerprint = sha256(raw).hexdigest()
    guard = sha256(
        canonical(
            dict(
                schema='kaori.automation.native_source_owner_approval_guard.v1',
                offer_fingerprint=fingerprint,
                actor_id=actor.id,
                actor_access=access,
            )
        )
    ).hexdigest()
    return OwnerReviewContext(raw, data, actor.id, tuple(access), fingerprint, guard)


def _application_source():
    try:
        source = subprocess.check_output(
            ['git', '-C', '/workspace/kaori', 'rev-parse', 'HEAD'], text=True, timeout=5
        ).strip()
        if (
            not _hex(source, 40)
            or subprocess.check_output(
                ['git', '-C', '/workspace/kaori', 'status', '--porcelain', '--untracked-files=all'],
                text=True,
                timeout=5,
            ).strip()
        ):
            return None
        return source
    except Exception:
        return None


def _context(source, connection_id, actor_id, now, *, auth_generation=None):
    if type(actor_id) is not int or actor_id <= 0 or not lock_explicit_permissions(actor_id, _REQUIRED):
        raise _deny()
    actor = db.session.get(User, actor_id, populate_existing=True, with_for_update={'of': User})
    if auth_generation is not None:
        from app.access.authentication.mfa.service import has_recent_kaori_admission

        if (
            actor is None
            or type(auth_generation) is not int
            or auth_generation != actor.auth_session_version
            or not has_recent_kaori_admission(actor, now=now)
        ):
            raise _deny()
    connection = db.session.get(IntegrationInstance, connection_id, populate_existing=True, with_for_update=True)
    authority = _deployment(now)
    raw = read_current_offer(now=now)
    if raw is None or offer.parse_review_offer(raw, now=now)['scope']['source'] != _application_source():
        raise _deny()
    return qualify_context(raw, source=source, connection=connection, authority=authority, actor=actor, now=now)


def _latest(connection_id):
    return db.session.scalar(
        select(AuditEvent)
        .where(
            AuditEvent.target_type == _TARGET,
            AuditEvent.target_id == str(connection_id),
            AuditEvent.action == _ACTION,
        )
        .order_by(AuditEvent.id.desc())
        .limit(1)
        .with_for_update(of=AuditEvent)
        .execution_options(populate_existing=True)
    )


def approval_record(context, *, now):
    if type(context) is not OwnerReviewContext or not _utc(context.offer_data['issued_at']) <= now < _utc(
        context.offer_data['expires_at']
    ):
        raise _deny()
    data = context.offer_data
    return {
        'schema': _SCHEMA,
        'purpose': offer.PURPOSE,
        'state': 'approved',
        'connection_id': data['scope']['connection_id'],
        'actor_id': context.actor_id,
        'actor_access': list(context.actor_access),
        'offer_fingerprint': context.fingerprint,
        'guard': context.guard,
        'intent_fingerprint': data['intent_fingerprint'],
        'catalog_fingerprint': data['catalog_fingerprint'],
        'deployment_ref': data['deployment_ref'],
        'deployment_evidence_ref': data['deployment_evidence_ref'],
        'scope': data['scope'],
        'approved_at': now.isoformat(),
        'expires_at': data['expires_at'],
        'execution_authorized': False,
        'mutation_authorized': False,
        'full_preflight_verified': False,
    }


def _matches(event, context, *, now):
    try:
        record = event.metadata_json
        approved = _utc(record['approved_at'])
        if (
            type(event.id) is not int
            or event.id <= 0
            or event.actor_user_id != context.actor_id
            or not _utc(context.offer_data['issued_at']) <= approved <= now < _utc(context.offer_data['expires_at'])
            or canonical(record) != canonical(approval_record(context, now=approved))
        ):
            return False
        # Revocation/restoration of the role or account after the decision
        # cannot revive this approval even if the snapshot looks the same.
        role_id = str(context.actor_access[0])
        changed = db.session.scalar(
            select(AuditEvent.id)
            .where(
                AuditEvent.id > event.id,
                or_(
                    and_(
                        AuditEvent.target_type == 'user',
                        AuditEvent.target_id == str(context.actor_id),
                        AuditEvent.action.in_(
                            {
                                'user.updated',
                                'user.activated',
                                'user.deactivated',
                                'user.deleted',
                                'user.password_reset',
                            }
                        ),
                    ),
                    and_(
                        AuditEvent.target_type == 'role',
                        AuditEvent.target_id == role_id,
                        AuditEvent.action.in_({'role.updated', 'role.deleted'}),
                    ),
                ),
            )
            .limit(1)
        )
        return changed is None
    except Exception:
        return False


def _posture(context, event, *, now):
    data = context.offer_data
    state = 'reviewable' if data['registered'] else 'sources_required'
    if event is not None:
        record = event.metadata_json
        if not isinstance(record, dict):
            state = 'held'
        elif record.get('intent_fingerprint') == data['intent_fingerprint']:
            state = 'approved' if _matches(event, context, now=now) else 'held'
    return dict(
        state=state,
        registered_count=len(data['registered']),
        remaining=tuple(LABELS[p] for p in data['unavailable']),
        guard=context.guard if state == 'reviewable' else None,
        expires_at=data['expires_at'],
    )


def owner_review_view(*, source, connection_id, actor_id, now):
    """Owner-only review projection, independent of host access freshness."""
    if type(source) is not CombinedTechnicalSourceReview:
        return None
    try:
        begin_security_review_transaction()
        context = _context(source, connection_id, actor_id, now)
        result = _posture(context, _latest(connection_id), now=now)
        if result['state'] == 'approved':
            from app.infrastructure_automation import remote_combined_setup_status as setup

            try:
                installed = setup.parse_setup_status(setup.read_stable_setup_status_raw())
                if (
                    installed['scope'] == context.offer_data['scope']
                    and installed['intent_fingerprint'] == context.offer_data['intent_fingerprint']
                    and _utc(installed['issued_at']) <= now < _utc(installed['expires_at'])
                ):
                    return None
            except Exception:
                pass
        from app.infrastructure_automation.remote_combined_technical_review_ui import read_combined_review_source

        if read_current_offer(now=now) != context.offer_raw or read_combined_review_source() != source:
            return None
        return result
    except Exception:
        return None
    finally:
        db.session.rollback()


def approve_owner_review(*, source, connection_id, actor_id, guard, auth_generation, now):
    """One exact committed approval; no generic or automatic retry."""
    try:
        begin_security_review_transaction()
        if type(auth_generation) is not int or auth_generation < 0:
            raise _deny()
        context = _context(source, connection_id, actor_id, now, auth_generation=auth_generation)
        if guard != context.guard:
            raise _deny()
        event = _latest(connection_id)
        posture = _posture(context, event, now=now)
        from app.infrastructure_automation.remote_combined_technical_review_ui import read_combined_review_source

        if read_current_offer(now=now) != context.offer_raw or read_combined_review_source() != source:
            raise _deny()
        if posture['state'] == 'approved':
            db.session.rollback()
            return context.fingerprint
        if posture['state'] != 'reviewable':
            raise _deny()
        record = approval_record(context, now=now)
        db.session.add(
            AuditEvent(
                actor_user_id=actor_id,
                target_type=_TARGET,
                target_id=str(connection_id),
                action=_ACTION,
                summary='Public native source setup approved',
                metadata_json=record,
            )
        )
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise _deny() from None
    # Verify committed result through the same independent current readback.
    observed = current_owner_approval(connection_id=connection_id, offer_fingerprint=context.fingerprint, now=now)
    if observed is None or observed['intent_fingerprint'] != context.offer_data['intent_fingerprint']:
        raise _deny()
    return context.fingerprint


def current_owner_approval(*, connection_id, offer_fingerprint, now):
    """Service-only exact committed readback, not a user-facing route or grant."""
    try:
        if not _hex(offer_fingerprint):
            return None
        begin_security_review_transaction()
        raw = read_current_offer(now=now)
        data = offer.parse_review_offer(raw, now=now)
        if sha256(raw).hexdigest() != offer_fingerprint:
            return None
        from app.infrastructure_automation.remote_combined_technical_review_ui import read_combined_review_source

        source = read_combined_review_source()
        context = _context(source, connection_id, data['source_owner_id'], now)
        event = _latest(connection_id)
        if (
            context.offer_raw != raw
            or context.fingerprint != offer_fingerprint
            or event is None
            or not _matches(event, context, now=now)
            or read_current_offer(now=now) != raw
            or read_combined_review_source() != source
        ):
            return None
        return dict(event.metadata_json)
    except Exception:
        return None
    finally:
        db.session.rollback()


def confirmation_ref(connection_id, actor):
    if not actor.is_authenticated or actor.auth_source != 'database' or not actor.is_active:
        return None
    actor_id = int(actor.id)
    db.session.rollback()
    from app.infrastructure_automation.remote_combined_technical_review_ui import read_combined_review_source

    state = owner_review_view(
        source=read_combined_review_source(), connection_id=connection_id, actor_id=actor_id, now=datetime.now(UTC)
    )
    return state['guard'] if state and state['state'] == 'reviewable' else None
