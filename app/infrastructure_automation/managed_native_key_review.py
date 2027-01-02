"""Maker/checker review of fixed native five-key intent, not a dispatcher."""

from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256

from sqlalchemy import and_, or_, select

from app.access.scope_policy import lock_explicit_permissions
from app.common.credential_version_proof import canonical_statement as canonical
from app.extensions.db import db
from app.infrastructure_automation import managed_native_setup_review as setup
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
from app.security.authority_files import read_authority_file
from scripts.devcontainer import native_existing_custody_selection as legacy
from scripts.devcontainer import native_five_key_offer as offer
from scripts.devcontainer.portable_native_setup_display import _utc

_TARGET = 'automation_native_five_key_approval'
_ACTION = 'automation.native_five_key_setup.approved'
_SCHEMA = 'kaori.automation.native_five_key_actor_approval.v1'
_OWNER_REQUIRED = frozenset(setup._REQUIRED)
_CHECKER_REQUIRED = (_OWNER_REQUIRED - {'secrets_pki.request_credential_issuer'}) | {
    'secrets_pki.approve_credential_issuer'
}


def lock_key_review_actor_permissions(owner_id, checker_id):
    # Preserve the exact owner request boundary. The independent actor
    # must possess the canonical approval permission, not the request permission.
    if type(owner_id) is not int or type(checker_id) is not int or owner_id == checker_id:
        return False
    required = {owner_id: _OWNER_REQUIRED, checker_id: _CHECKER_REQUIRED}
    return all(lock_explicit_permissions(actor_id, set(required[actor_id])) for actor_id in sorted(required))


def _deny():
    return ValueError('Native five-key review unavailable or changed')


def read_current_offer(*, now):
    try:
        raw = read_authority_file(setup.READER, offer.FILE, max_bytes=offer.LIMIT)
        data = offer.parse_key_offer(raw, now=now)
        if (
            not setup._mount(data['scope']['project'])
            or read_authority_file(setup.READER, offer.FILE, max_bytes=offer.LIMIT) != raw
        ):
            return None
        if not setup._mount(data['scope']['project']):
            return None
        return raw
    except Exception:
        return None


def read_legacy_selection(offer_raw, *, now):
    """Independently pinned, exact signed legacy-mode selection, never inferred from the runner."""
    try:
        from app.secrets_pki.issuer_authority import _read_authority_file

        raw = read_authority_file(setup.READER, legacy.FILE, max_bytes=legacy.LIMIT)
        pin = _read_authority_file('root.pub')
        if raw is None or pin is None:
            return None
        owner_pin = bytes.fromhex(pin.decode('ascii').strip())
        value = legacy.verify_selection(raw, offer_raw, owner_pin=owner_pin, now=now)
        if (
            not setup._mount(value['scope']['project'])
            or read_authority_file(setup.READER, legacy.FILE, max_bytes=legacy.LIMIT) != raw
            or _read_authority_file('root.pub') != pin
        ):
            return None
        return dict(wire=raw.hex(), fingerprint=sha256(raw).hexdigest(), data=value)
    except Exception:
        return None


def qualify_context(raw, *, source, connection, deployment, maker, checker, now):
    data = offer.parse_key_offer(raw, now=now)
    scope = data['scope']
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
        or deployment is None
        or deployment.scope.provider_key != 'openbao'
        or deployment.scope.deployment_ref != data['deployment_ref']
        or deployment.evidence_ref != data['deployment_evidence_ref']
        or deployment.transit.cluster_id != scope['cluster']
        or deployment.source_owner_id != data['source_owner_id']
        or deployment.checker_id != data['checker_id']
        or maker is None
        or checker is None
        or maker.id != data['source_owner_id']
        or checker.id != data['checker_id']
        or not deployment.issued_at
        <= _utc(data['issued_at'])
        <= now
        < _utc(data['expires_at'])
        <= deployment.expires_at
    ):
        raise _deny()
    return dict(
        raw=raw,
        data=data,
        fingerprint=sha256(raw).hexdigest(),
        actors={
            'owner': (maker.id, tuple(setup._access(maker))),
            'checker': (checker.id, tuple(setup._access(checker))),
        },
    )


def _context(source, connection_id, now):
    raw = read_current_offer(now=now)
    if raw is None:
        raise _deny()
    data = offer.parse_key_offer(raw, now=now)
    if data['scope']['source'] != setup._application_source():
        raise _deny()
    ids = (data['source_owner_id'], data['checker_id'])
    # Stable lock order for the two independently authorized actors.
    if not lock_key_review_actor_permissions(*ids):
        raise _deny()
    maker, checker = (db.session.get(User, i, populate_existing=True, with_for_update={'of': User}) for i in ids)
    connection = db.session.get(IntegrationInstance, connection_id, populate_existing=True, with_for_update=True)
    context = qualify_context(
        raw,
        source=source,
        connection=connection,
        deployment=setup._deployment(now),
        maker=maker,
        checker=checker,
        now=now,
    )
    if 'legacy_custody_binding' in data:
        selected = read_legacy_selection(raw, now=now)
        if selected is None:
            raise _deny()
        context['legacy_custody_selection'] = selected
    return context


def guard(context, role):
    actor_id, access = context['actors'][role]
    return sha256(
        canonical(
            dict(
                schema='kaori.automation.native_five_key_guard.v1',
                offer_fingerprint=context['fingerprint'],
                actor_id=actor_id,
                actor_access=list(access),
                role=role,
                **(
                    {'legacy_custody_selection_ref': context['legacy_custody_selection']['fingerprint']}
                    if 'legacy_custody_selection' in context
                    else {}
                ),
            )
        )
    ).hexdigest()


def record(context, role, *, now, owner_record_ref=None):
    d = context['data']
    actor_id, access = context['actors'][role]
    if (
        not offer.decision_open(d, now=now)
        or (role == 'owner' and owner_record_ref is not None)
        or (role == 'checker' and not setup._hex(owner_record_ref))
    ):
        raise _deny()
    return dict(
        schema=_SCHEMA,
        role=role,
        actor_id=actor_id,
        actor_access=list(access),
        scope=d['scope'],
        intent_fingerprint=d['intent_fingerprint'],
        offer_fingerprint=context['fingerprint'],
        guard=guard(context, role),
        independent_owner_ref=d['independent_owner_ref'],
        owner_record_ref=owner_record_ref,
        approved_at=now.isoformat(),
        expires_at=d.get('approval_expires_at', d['expires_at']),
        **(
            {
                'legacy_custody_selection_ref': context['legacy_custody_selection']['fingerprint'],
                'legacy_custody_mode': legacy.MODE,
                'legacy_operator_subject_ref': context['legacy_custody_selection']['data']['operator_subject_ref'],
            }
            if 'legacy_custody_selection' in context
            else {}
        ),
        **{x: False for x in offer.FLAGS},
    )


def _latest(connection_id, actor_id):
    return db.session.scalar(
        select(AuditEvent)
        .where(
            AuditEvent.target_type == _TARGET,
            AuditEvent.target_id == str(connection_id),
            AuditEvent.action == _ACTION,
            AuditEvent.actor_user_id == actor_id,
        )
        .order_by(AuditEvent.id.desc())
        .limit(1)
        .with_for_update(of=AuditEvent)
        .execution_options(populate_existing=True)
    )


def _matches(event, context, role, *, now, owner_record_ref=None):
    try:
        if event is None or type(event.id) is not int or event.id <= 0:
            return False
        actor, access = context['actors'][role]
        d = event.metadata_json
        approved = _utc(d['approved_at'])
        if (
            event.actor_user_id != actor
            or not offer.decision_open(context['data'], now=approved)
            or not approved <= now < _utc(context['data']['expires_at'])
            or canonical(d) != canonical(record(context, role, now=approved, owner_record_ref=owner_record_ref))
        ):
            return False
        changed = db.session.scalar(
            select(AuditEvent.id)
            .where(
                AuditEvent.id > event.id,
                or_(
                    and_(
                        AuditEvent.target_type == 'user',
                        AuditEvent.target_id == str(actor),
                        AuditEvent.action.in_(
                            (
                                'user.updated',
                                'user.activated',
                                'user.deactivated',
                                'user.deleted',
                                'user.password_reset',
                            )
                        ),
                    ),
                    and_(
                        AuditEvent.target_type == 'role',
                        AuditEvent.target_id == str(access[0]),
                        AuditEvent.action.in_(('role.updated', 'role.deleted')),
                    ),
                ),
            )
            .limit(1)
        )
        return changed is None
    except Exception:
        return False


def _records(context, *, now):
    cid = context['data']['scope']['connection_id']
    owner = _latest(cid, context['actors']['owner'][0])
    checker = _latest(cid, context['actors']['checker'][0])
    owner_ok = _matches(owner, context, 'owner', now=now)
    owner_ref = sha256(canonical(dict(event_id=owner.id, record=owner.metadata_json))).hexdigest() if owner_ok else None
    checker_ok = (
        owner_ok
        and checker is not None
        and checker.id > owner.id
        and _matches(checker, context, 'checker', now=now, owner_record_ref=owner_ref)
    )
    return owner, checker, owner_ref, owner_ok, checker_ok


def view_context(context, actor_id, *, now):
    owner, checker, owner_ref, owner_ok, checker_ok = _records(context, now=now)
    if actor_id not in {a[0] for a in context['actors'].values()}:
        return None
    role = 'owner' if actor_id == context['actors']['owner'][0] else 'checker'
    held = any(
        e is not None
        and isinstance(e.metadata_json, dict)
        and e.metadata_json.get('offer_fingerprint') == context['fingerprint']
        and not ok
        for e, ok in ((owner, owner_ok), (checker, checker_ok))
    )
    if held:
        state = 'held'
    elif checker_ok:
        state = 'approved'
    elif not owner_ok:
        state = 'owner_required'
    else:
        state = 'checker_required'
    timing = {}
    if 'approval_expires_at' in context['data']:
        timing['separate_installer_window'] = True
        if checker_ok:
            operation_expires = offer.operation_window(context['data'], checker_approved_at=_utc(checker.metadata_json['approved_at']))
            timing['operation_expires_at'] = operation_expires.isoformat()
            if now >= operation_expires:
                state = 'held'
    editable = offer.decision_open(context['data'], now=now) and (role, state) in (('owner', 'owner_required'), ('checker', 'checker_required'))
    if not offer.decision_open(context['data'], now=now) and not checker_ok:
        state = 'held'
    return dict(
        state=state,
        role=role,
        guard=guard(context, role) if editable else None,
        expires_at=context['data'].get('approval_expires_at', context['data']['expires_at']),
        key_count=5,
        authority_count=1,
        provider_count=4,
        **timing,
        **(
            {
                'legacy_custody_mode': True,
                'legacy_operator_hint': context['legacy_custody_selection']['data']['operator_subject_ref'][-12:],
            }
            if 'legacy_custody_selection' in context
            else {}
        ),
    )


def _fresh_context(source, connection_id, now):
    context = _context(source, connection_id, now)
    from app.infrastructure_automation.remote_combined_technical_review_ui import read_combined_review_source

    if (
        read_current_offer(now=now) != context['raw']
        or read_combined_review_source() != source
        or (
            'legacy_custody_binding' in context['data']
            and read_legacy_selection(context['raw'], now=now) != context.get('legacy_custody_selection')
        )
    ):
        raise _deny()
    return context


def key_review_view(*, source, connection_id, actor_id, now):
    try:
        begin_security_review_transaction()
        return view_context(_fresh_context(source, connection_id, now), actor_id, now=now)
    except Exception:
        return None
    finally:
        db.session.rollback()


def approve_key_review(*, source, connection_id, actor_id, guard_value, auth_generation, now):
    try:
        begin_security_review_transaction()
        context = _fresh_context(source, connection_id, now)
        actor = db.session.get(User, actor_id, populate_existing=True, with_for_update={'of': User})
        from app.access.authentication.mfa.service import has_recent_kaori_admission

        if (
            actor is None
            or type(auth_generation) is not int
            or auth_generation != actor.auth_session_version
            or not has_recent_kaori_admission(actor, now=now)
        ):
            raise _deny()
        view = view_context(context, actor_id, now=now)
        if not view or not view['guard'] or guard_value != view['guard']:
            raise _deny()
        _, _, owner_ref, _, _ = _records(context, now=now)
        role = view['role']
        value = record(context, role, now=now, owner_record_ref=owner_ref if role == 'checker' else None)
        if _fresh_context(source, connection_id, now) != context:
            raise _deny()
        db.session.add(
            AuditEvent(
                actor_user_id=actor_id,
                target_type=_TARGET,
                target_id=str(connection_id),
                action=_ACTION,
                summary='Native five-key setup review approved',
                metadata_json=value,
            )
        )
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise _deny() from None


def _current_five_key_approved_context(*, connection_id, offer_fingerprint, now, require_legacy):
    """Read exact public offer and both committed decisions in one transaction."""
    try:
        from app.infrastructure_automation.remote_combined_technical_review_ui import read_combined_review_source

        begin_security_review_transaction()
        context = _fresh_context(read_combined_review_source(), connection_id, now)
        owner, checker, owner_ref, owner_ok, checker_ok = _records(context, now=now)
        if (
            context['fingerprint'] != offer_fingerprint
            or not (owner_ok and checker_ok)
            or require_legacy != ('legacy_custody_selection' in context)
        ):
            return None
        timing = {}
        if 'approval_expires_at' in context['data']:
            checker_at = _utc(checker.metadata_json['approved_at'])
            operation_expires = offer.operation_window(context['data'], checker_approved_at=checker_at)
            if not checker_at <= now < operation_expires:
                return None
            timing = dict(checker_approved_at=checker_at.isoformat(), operation_expires_at=operation_expires.isoformat())
        approval = dict(
            scope=context['data']['scope'],
            **timing,
            intent_fingerprint=context['data']['intent_fingerprint'],
            offer_fingerprint=context['fingerprint'],
            independent_owner_ref=context['data']['independent_owner_ref'],
            owner_decision=owner_ref,
            checker_decision=sha256(canonical(dict(event_id=checker.id, record=checker.metadata_json))).hexdigest(),
            **{f: False for f in offer.FLAGS},
        )
        result = dict(offer_wire=context['raw'].hex(), approval=approval)
        if require_legacy:
            result['legacy_selection_wire'] = context['legacy_custody_selection']['wire']
        return result
    except Exception:
        return None
    finally:
        db.session.rollback()


def current_five_key_approved_context(*, connection_id, offer_fingerprint, now):
    return _current_five_key_approved_context(
        connection_id=connection_id, offer_fingerprint=offer_fingerprint, now=now, require_legacy=False
    )


def current_existing_development_custody_approval(*, connection_id, offer_fingerprint, now):
    """Explicit legacy mode and exact selected subject are part of both committed records."""
    return _current_five_key_approved_context(
        connection_id=connection_id, offer_fingerprint=offer_fingerprint, now=now, require_legacy=True
    )


def current_five_key_approval(*, connection_id, offer_fingerprint, now):
    """Existing protected decision-only readback contract."""
    current = current_five_key_approved_context(
        connection_id=connection_id, offer_fingerprint=offer_fingerprint, now=now
    )
    return current['approval'] if current is not None else None


def confirmation_ref(connection_id, actor):
    if not actor.is_authenticated or actor.auth_source != 'database' or not actor.is_active:
        return None
    actor_id = int(actor.id)
    db.session.rollback()
    from app.infrastructure_automation.remote_combined_technical_review_ui import read_combined_review_source

    state = key_review_view(
        source=read_combined_review_source(), connection_id=connection_id, actor_id=actor_id, now=datetime.now(UTC)
    )
    return state['guard'] if state else None
