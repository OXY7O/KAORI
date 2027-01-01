"""Exact local Development source-owner DNS intent and independent Checker review.

Only the authenticated source owner may explicitly declare expected DNS rows
for a protected current input offer. The separately authenticated Checker sees
and confirms the exact declaration. The App records decisions only; it never
signs, publishes, adopts a generation or grants host access/execution.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from sqlalchemy import and_, or_, select

from app.common.credential_version_proof import canonical_statement as canonical
from app.extensions.db import db
from app.infrastructure_automation import managed_native_setup_review as setup
from app.infrastructure_automation.kubernetes.inventory_document import is_source_only_inventory_preparation
from app.infrastructure_automation.managed_native_key_review import lock_key_review_actor_permissions
from app.infrastructure_automation.remote_combined_technical_context import read_combined_technical_context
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
from scripts.devcontainer import native_dns_policy_input_offer as offer
from scripts.devcontainer.portable_native_setup_display import _utc

_TARGET = 'automation_native_dns_policy_review'
_ACTION = 'automation.native_dns_policy_review.approved'
_SCHEMA = 'kaori.automation.native_dns_policy_actor_decision.v1'


def _deny():
    return ValueError('Native DNS policy review unavailable or changed')


def read_current_offer(*, now):
    try:
        raw = read_authority_file(setup.READER, offer.FILE, max_bytes=offer.LIMIT)
        data = offer.parse_input_offer(raw, now=now)
        if (
            not setup._mount(data['scope']['project'])
            or read_authority_file(setup.READER, offer.FILE, max_bytes=offer.LIMIT) != raw
        ):
            return None
        return raw if setup._mount(data['scope']['project']) else None
    except Exception:
        return None


def _base_context(source, scope, now, *, offer_issued_at=None, full_attachment=False):
    """Locked public target context, independent of the policy review mailbox."""
    from scripts.devcontainer.native_dns_base_context import build_base_context
    from scripts.devcontainer.portable_native_setup_display import _scope

    _scope(scope)
    deployment = setup._deployment(now)
    if (
        deployment is None
        or deployment.scope.provider_key != 'openbao'
        or deployment.transit.cluster_id != scope['cluster']
        or scope['source'] != setup._application_source()
        or not setup._mount(scope['project'])
        or not lock_key_review_actor_permissions(deployment.source_owner_id, deployment.checker_id)
    ):
        raise _deny()
    maker, checker = (
        db.session.get(User, actor_id, populate_existing=True, with_for_update={'of': User})
        for actor_id in (deployment.source_owner_id, deployment.checker_id)
    )
    actors = {
        'owner': (maker.id, tuple(setup._access(maker))),
        'checker': (checker.id, tuple(setup._access(checker))),
    }
    connection_id = scope['connection_id']
    connection = db.session.get(IntegrationInstance, connection_id, populate_existing=True, with_for_update=True)
    if (
        type(source) is not CombinedTechnicalSourceReview
        or source.revision != TECHNICAL_CANDIDATE_SHA
        or source.fingerprint != combined_technical_source_fingerprint()
        or source.fingerprint != scope['source_review_fingerprint']
        or source.execution_authorized is not False
        or source.mutation_authorized is not False
        or connection is None
        or connection.id != connection_id
        or connection.environment != 'development'
        or not is_source_only_inventory_preparation(connection)
        or connection.metadata_json.get('execution_environment_digest') != scope['ee_digest']
        or maker.id == checker.id
        or not deployment.issued_at <= now < deployment.expires_at
        or offer_issued_at is not None
        and not deployment.issued_at <= offer_issued_at <= now
    ):
        raise _deny()
    snapshot = read_combined_technical_context(
        source=source,
        actor_id=maker.id,
        connection_id=connection_id,
        now=now,
    )
    if (
        snapshot is None
        or snapshot.execution_authorized is not False
        or snapshot.mutation_authorized is not False
        or snapshot.execution_environment_digest != scope['ee_digest']
        or snapshot.source_revision != source.revision
        or snapshot.context.fingerprint(snapshot.targets) != snapshot.context_fingerprint
        or setup._deployment(now) != deployment
    ):
        raise _deny()
    base = replace(snapshot.context, dns_policy_ref=None, dns_requirements=())
    public_deployment = dict(
        deployment_ref=deployment.scope.deployment_ref,
        deployment_evidence_ref=deployment.evidence_ref,
        source_owner_id=maker.id,
        checker_id=checker.id,
        cluster_id=deployment.transit.cluster_id,
        expires_at=deployment.expires_at.isoformat(),
    )
    packet = build_base_context(
        scope=scope,
        deployment=public_deployment,
        context=base,
        targets=snapshot.targets,
        expires_at=snapshot.expires_at,
        now=now,
    )
    if full_attachment:
        from scripts.devcontainer.native_full_base_context import build_full_base

        packet = build_full_base(packet, inventory_source_revision=snapshot.inventory_source_revision)
    return packet, actors


def read_dns_base_context(*, scope, now, clock=lambda: datetime.now(UTC)):
    """Fixed workspace-only public read; never approves or dispatches a job."""
    try:
        from app.infrastructure_automation.remote_combined_technical_review_ui import read_combined_review_source
        from scripts.devcontainer.native_dns_base_context import freeze_base_context

        begin_security_review_transaction()
        source = read_combined_review_source()
        first_time = clock()
        if first_time < now:
            raise _deny()
        first, actors = _base_context(source, scope, first_time)
        until = _utc(first['expires_at'])
        current, current_actors = _base_context(source, scope, clock())
        last = clock()
        if (
            last < first_time
            or current_actors != actors
            or freeze_base_context(current, until=until, now=last) != first
            or read_combined_review_source() != source
            or clock() >= until
        ):
            raise _deny()
        return first
    except Exception:
        return None
    finally:
        db.session.rollback()


def read_full_attachment_base_context(*, scope, now, clock=lambda: datetime.now(UTC)):
    """Existing read-only deployment authority; never reads a caller DNS policy."""
    try:
        from app.infrastructure_automation.remote_combined_technical_review_ui import read_combined_review_source
        from scripts.devcontainer.native_full_base_context import freeze_full_base

        begin_security_review_transaction()
        source = read_combined_review_source()
        first_time = clock()
        if first_time < now:
            raise _deny()
        first, actors = _base_context(source, scope, first_time, full_attachment=True)
        until = _utc(first['base']['expires_at'])
        current, current_actors = _base_context(source, scope, clock(), full_attachment=True)
        last = clock()
        if (
            last < first_time
            or current_actors != actors
            or freeze_full_base(current, until=until, now=last) != first
            or read_combined_review_source() != source
            or clock() >= until
        ):
            raise _deny()
        return first
    except Exception:
        return None
    finally:
        db.session.rollback()


def _context(source, connection_id, now):
    from scripts.devcontainer.native_dns_base_context import freeze_base_context, typed_base_context

    raw = read_current_offer(now=now)
    data = offer.parse_input_offer(raw, now=now)
    scope = data['scope']
    if connection_id != scope['connection_id']:
        raise _deny()
    packet, actors = _base_context(source, scope, now, offer_issued_at=_utc(data['issued_at']))
    deployment = packet['deployment']
    if (
        any(
            deployment[k] != data[k]
            for k in ('deployment_ref', 'deployment_evidence_ref', 'source_owner_id', 'checker_id')
        )
        or packet['fingerprint'] != data['base_context_fingerprint']
        or packet['targets'] != data['targets']
    ):
        raise _deny()
    # The live reader may return now+15m on adjacent calls. Bind review to the
    # fixed offer deadline, while independently requiring current coverage.
    frozen = freeze_base_context(packet, until=_utc(data['expires_at']), now=now)
    base, targets, fixed_expiry = typed_base_context(frozen)
    return dict(
        raw=raw,
        data=data,
        fingerprint=sha256(raw).hexdigest(),
        actors=actors,
        context=base,
        targets=targets,
        scope_expires_at=fixed_expiry,
    )


def _fresh_context(source, connection_id, now):
    context = _context(source, connection_id, now)
    from app.infrastructure_automation.remote_combined_technical_review_ui import read_combined_review_source

    if read_current_offer(now=now) != context['raw'] or read_combined_review_source() != source:
        raise _deny()
    return context


def declaration(context, *, provider_policy_reference, rows, now):
    return offer.prepare_declaration(
        context['raw'],
        provider_policy_reference=provider_policy_reference,
        rows=rows,
        base_context=context['context'],
        targets=context['targets'],
        scope_expires_at=context['scope_expires_at'],
        now=now,
    )


def _guard(context, role, *, declared=None, owner_record_ref=None):
    actor, access = context['actors'][role]
    return sha256(
        canonical(
            dict(
                schema='kaori.automation.native_dns_policy_guard.v1',
                offer_fingerprint=context['fingerprint'],
                actor_id=actor,
                actor_access=list(access),
                role=role,
                declaration_fingerprint=None if declared is None else declared.fingerprint,
                owner_record_ref=owner_record_ref,
            )
        )
    ).hexdigest()


def record(context, role, declared, *, now, owner_record_ref=None):
    data = context['data']
    actor, access = context['actors'][role]
    if (
        not _utc(data['issued_at']) <= now < _utc(data['expires_at'])
        or declared.offer_fingerprint != context['fingerprint']
        or role == 'owner'
        and owner_record_ref is not None
        or role == 'checker'
        and not setup._hex(owner_record_ref)
    ):
        raise _deny()
    return dict(
        schema=_SCHEMA,
        role=role,
        actor_id=actor,
        actor_access=list(access),
        scope=data['scope'],
        offer_fingerprint=context['fingerprint'],
        declaration_fingerprint=declared.fingerprint,
        declaration_wire=declared.wire.hex(),
        policy_review_fingerprint=declared.review.fingerprint,
        owner_record_ref=owner_record_ref,
        approved_at=now.isoformat(),
        expires_at=data['expires_at'],
        # Explicit bounded consent: the existing role may sign this exact
        # reviewed policy, publish the immutable generation and adopt it
        # only into the same registered source. A later package review is separate.
        policy_sign_publish_adopt_authorized=True,
        **{flag: False for flag in offer.FLAGS},
    )


def record_ref(event):
    return sha256(canonical(dict(event_id=event.id, record=event.metadata_json))).hexdigest()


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


def _actor_changed(event, actor, access):
    return (
        db.session.scalar(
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
        is not None
    )


def _matches(event, context, role, declared, *, now, owner_record_ref=None):
    try:
        if event is None or type(event.id) is not int or event.id <= 0:
            return False
        actor, access = context['actors'][role]
        data = event.metadata_json
        approved = _utc(data['approved_at'])
        return (
            event.actor_user_id == actor
            and _utc(context['data']['issued_at']) <= approved <= now < _utc(context['data']['expires_at'])
            and canonical(data)
            == canonical(record(context, role, declared, now=approved, owner_record_ref=owner_record_ref))
            and not _actor_changed(event, actor, access)
        )
    except Exception:
        return False


def _records(context, *, now):
    cid = context['data']['scope']['connection_id']
    owner = _latest(cid, context['actors']['owner'][0])
    checker = _latest(cid, context['actors']['checker'][0])
    declared = None
    try:
        wire = bytes.fromhex(owner.metadata_json['declaration_wire'])
        stored = json.loads(wire)
        actual = declaration(
            context, provider_policy_reference=stored['provider_policy_reference'], rows=stored['requirements'], now=now
        )
        if actual.wire == wire and _matches(owner, context, 'owner', actual, now=now):
            declared = actual
    except Exception:
        pass
    owner_ref = record_ref(owner) if declared is not None else None
    checker_ok = (
        declared is not None
        and checker is not None
        and checker.id > owner.id
        and _matches(checker, context, 'checker', declared, now=now, owner_record_ref=owner_ref)
    )
    held = any(
        e is not None
        and isinstance(e.metadata_json, dict)
        and e.metadata_json.get('offer_fingerprint') == context['fingerprint']
        and not ok
        for e, ok in ((owner, declared is not None), (checker, checker_ok))
    )
    return owner, checker, declared, owner_ref, checker_ok, held


def view_context(context, actor_id, *, now):
    owner, checker, declared, owner_ref, checker_ok, held = _records(context, now=now)
    if actor_id not in {row[0] for row in context['actors'].values()}:
        return None
    role = 'owner' if actor_id == context['actors']['owner'][0] else 'checker'
    state = (
        'held' if held else 'approved' if checker_ok else 'owner_required' if declared is None else 'checker_required'
    )
    editable = (role == 'owner' and state == 'owner_required') or (role == 'checker' and state == 'checker_required')
    wire = None if declared is None else json.loads(declared.wire)
    members = context['context'].inventory()
    targets = [
        dict(
            row,
            address=members[row['asset_id']]['address'],
            role_label='Control Plane' if row['role'] == 'control_plane' else 'Worker',
        )
        for row in context['data']['targets']
    ]
    return dict(
        state=state,
        role=role,
        expires_at=context['data']['expires_at'],
        targets=targets,
        guard=(_guard(context, role, declared=declared, owner_record_ref=owner_ref) if editable else None),
        rows=[] if wire is None else wire['requirements'],
        provider_policy_reference=None if wire is None else wire['provider_policy_reference'],
    )


def approved_context(context, *, now):
    owner, checker, declared, owner_ref, checker_ok, held = _records(context, now=now)
    if not checker_ok or held or declared is None:
        return None
    data = context['data']
    return dict(
        offer_wire=context['raw'].hex(),
        declaration_wire=declared.wire.hex(),
        approval=dict(
            schema='kaori.automation.native_dns_policy_dual_approval.v1',
            scope=data['scope'],
            offer_fingerprint=context['fingerprint'],
            declaration_fingerprint=declared.fingerprint,
            policy_review_fingerprint=declared.review.fingerprint,
            provider_policy_ref=declared.provider_policy_ref,
            registration_fingerprint=data['registration_fingerprint'],
            catalog_fingerprint=data['catalog_fingerprint'],
            owner_decision=owner_ref,
            checker_decision=record_ref(checker),
            source_owner_id=data['source_owner_id'],
            checker_id=data['checker_id'],
            expires_at=data['expires_at'],
            policy_sign_publish_adopt_authorized=True,
            **{flag: False for flag in offer.FLAGS},
        ),
    )


_REFRESH_ACTION = 'automation.native_dns_policy_review.refresh_requested'


def _expired_context(source, connection_id, now):
    from app.infrastructure_automation.remote_combined_technical_review_ui import read_combined_review_source

    raw = read_authority_file(setup.READER, offer.FILE, max_bytes=offer.LIMIT)
    decoded = json.loads(raw)
    data = offer.parse_input_offer(raw, now=_utc(decoded['issued_at']))
    scope = data['scope']
    if connection_id != scope['connection_id'] or now < _utc(data['expires_at']) or not setup._mount(scope['project']):
        raise _deny()
    packet, actors = _base_context(source, scope, now, offer_issued_at=_utc(data['issued_at']))
    if (
        any(
            packet['deployment'][k] != data[k]
            for k in ('deployment_ref', 'deployment_evidence_ref', 'source_owner_id', 'checker_id')
        )
        or read_authority_file(setup.READER, offer.FILE, max_bytes=offer.LIMIT) != raw
        or read_combined_review_source() != source
    ):
        raise _deny()
    return dict(raw=raw, data=data, fingerprint=sha256(raw).hexdigest(), packet=packet, actors=actors)


def refresh_guard(context):
    from scripts.devcontainer.native_dns_review_refresh import SCHEMA

    actor, access = context['actors']['owner']
    return sha256(
        canonical(
            dict(
                schema=SCHEMA,
                prior_offer_fingerprint=context['fingerprint'],
                scope=context['data']['scope'],
                base_context_fingerprint=context['packet']['fingerprint'],
                actor_id=actor,
                actor_access=list(access),
            )
        )
    ).hexdigest()


def refresh_record(context, *, requested_at, expires_at):
    from scripts.devcontainer.native_dns_review_refresh import SCHEMA

    data = context['data']
    actor, access = context['actors']['owner']
    if (
        not _utc(data['expires_at']) <= requested_at < expires_at <= _utc(context['packet']['expires_at'])
        or expires_at > requested_at + timedelta(minutes=15)
        or actor != data['source_owner_id']
    ):
        raise _deny()
    return dict(
        schema=SCHEMA,
        scope=data['scope'],
        prior_offer_fingerprint=context['fingerprint'],
        registration_fingerprint=data['registration_fingerprint'],
        catalog_fingerprint=data['catalog_fingerprint'],
        deployment_ref=data['deployment_ref'],
        deployment_evidence_ref=data['deployment_evidence_ref'],
        source_owner_id=actor,
        checker_id=data['checker_id'],
        actor_access=list(access),
        base_context_fingerprint=context['packet']['fingerprint'],
        requested_at=requested_at.isoformat(),
        expires_at=expires_at.isoformat(),
        public_review_preparation_authorized=True,
        **{k: False for k in offer.FLAGS},
    )


def _latest_refresh(connection_id, actor_id):
    return db.session.scalar(
        select(AuditEvent)
        .where(
            AuditEvent.target_type == _TARGET,
            AuditEvent.target_id == str(connection_id),
            AuditEvent.action == _REFRESH_ACTION,
            AuditEvent.actor_user_id == actor_id,
        )
        .order_by(AuditEvent.id.desc())
        .limit(1)
        .with_for_update(of=AuditEvent)
        .execution_options(populate_existing=True)
    )


def current_refresh(context, *, now):
    from scripts.devcontainer.native_dns_review_refresh import qualify_refresh_request

    actor, access = context['actors']['owner']
    try:
        event = _latest_refresh(context['data']['scope']['connection_id'], actor)
        if event is None or event.actor_user_id != actor or _actor_changed(event, actor, access):
            return None
        body = event.metadata_json
        expected = refresh_record(context, requested_at=_utc(body['requested_at']), expires_at=_utc(body['expires_at']))
        if canonical(expected) != canonical(body):
            return None
        decision = dict(body, request_fingerprint=record_ref(event))
        return qualify_refresh_request(
            decision,
            scope=context['data']['scope'],
            prior=context['data'],
            old_fingerprint=context['fingerprint'],
            now=now,
        )
    except Exception:
        return None


def expired_view(context, actor_id, *, now):
    if actor_id not in {r[0] for r in context['actors'].values()}:
        return None
    role = 'owner' if actor_id == context['actors']['owner'][0] else 'checker'
    requested = current_refresh(context, now=now)
    return dict(
        state='refresh_requested' if requested else 'expired',
        role=role,
        expires_at=context['data']['expires_at'],
        targets=[],
        guard=refresh_guard(context) if role == 'owner' and not requested else None,
        rows=[],
        provider_policy_reference=None,
    )


def request_dns_policy_refresh(
    *, source, connection_id, actor_id, guard_value, auth_generation, now, clock=lambda: datetime.now(UTC)
):
    from app.access.authentication.mfa.service import has_recent_kaori_admission

    try:
        begin_security_review_transaction()
        started = clock()
        context = _expired_context(source, connection_id, started)
        actor = db.session.get(User, actor_id, populate_existing=True, with_for_update={'of': User})
        if (
            actor is None
            or type(auth_generation) is not int
            or actor.auth_session_version != auth_generation
            or actor_id != context['actors']['owner'][0]
            or refresh_guard(context) != guard_value
            or current_refresh(context, now=started) is not None
        ):
            raise _deny()
        current = clock()
        refreshed = _expired_context(source, connection_id, current)
        if (
            refreshed['fingerprint'] != context['fingerprint']
            or refreshed['actors'] != context['actors']
            or refresh_guard(refreshed) != guard_value
            or current_refresh(refreshed, now=current) is not None
        ):
            raise _deny()
        last = clock()
        expires = min(_utc(refreshed['packet']['expires_at']), last + timedelta(minutes=15))
        if not started <= last < expires or not has_recent_kaori_admission(actor, now=last):
            raise _deny()
        value = refresh_record(refreshed, requested_at=last, expires_at=expires)
        db.session.add(
            AuditEvent(
                actor_user_id=actor_id,
                target_type=_TARGET,
                target_id=str(connection_id),
                action=_REFRESH_ACTION,
                summary='Fresh DNS policy public review requested',
                metadata_json=value,
            )
        )
        if clock() >= expires:
            raise _deny()
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise _deny() from None


def current_dns_refresh_request(*, scope, prior_offer_fingerprint, now, clock=lambda: datetime.now(UTC)):
    try:
        from app.infrastructure_automation.remote_combined_technical_review_ui import read_combined_review_source

        begin_security_review_transaction()
        source = read_combined_review_source()
        context = _expired_context(source, scope['connection_id'], clock())
        if context['data']['scope'] != scope or context['fingerprint'] != prior_offer_fingerprint:
            return None
        result = current_refresh(context, now=clock())
        if result is None:
            return None
        refreshed = _expired_context(source, scope['connection_id'], clock())
        if current_refresh(refreshed, now=clock()) != result or not now <= clock() < _utc(result['expires_at']):
            return None
        return result
    except Exception:
        return None
    finally:
        db.session.rollback()


def dns_policy_review_view(*, source, connection_id, actor_id, now):
    try:
        begin_security_review_transaction()
        try:
            return view_context(_fresh_context(source, connection_id, now), actor_id, now=now)
        except Exception:
            db.session.rollback()
        begin_security_review_transaction()
        return expired_view(_expired_context(source, connection_id, now), actor_id, now=now)
    except Exception:
        return None
    finally:
        db.session.rollback()


def _live_review_time(context, since, clock):
    now = clock()
    if not since <= now < min(_utc(context['data']['expires_at']), context['scope_expires_at']):
        raise _deny()
    return now


def approve_dns_policy_review(
    *,
    source,
    connection_id,
    actor_id,
    guard_value,
    auth_generation,
    now,
    provider_policy_reference=None,
    rows=None,
    clock=lambda: datetime.now(UTC),
):
    try:
        begin_security_review_transaction()
        context = _fresh_context(source, connection_id, clock())
        actor = db.session.get(User, actor_id, populate_existing=True, with_for_update={'of': User})
        from app.access.authentication.mfa.service import has_recent_kaori_admission

        def current_time():
            current = _live_review_time(context, now, clock)
            if (
                actor is None
                or type(auth_generation) is not int
                or auth_generation != actor.auth_session_version
                or not has_recent_kaori_admission(actor, now=current)
            ):
                raise _deny()
            return current

        current = current_time()
        view = view_context(context, actor_id, now=current)
        if not view or not view['guard'] or view['guard'] != guard_value:
            raise _deny()
        role = view['role']
        if role == 'owner':
            declared = declaration(context, provider_policy_reference=provider_policy_reference, rows=rows, now=current)
            owner_ref = None
        else:
            if provider_policy_reference is not None or rows is not None:
                raise _deny()
            _, _, declared, owner_ref, _, _ = _records(context, now=current)
        current = current_time()
        if (
            _fresh_context(source, connection_id, current) != context
            or view_context(context, actor_id, now=current) != view
        ):
            raise _deny()
        # Fresh real time after expensive native/App reads, before writing a decision.
        current = current_time()
        value = record(context, role, declared, now=current, owner_record_ref=owner_ref)
        db.session.add(
            AuditEvent(
                actor_user_id=actor_id,
                target_type=_TARGET,
                target_id=str(connection_id),
                action=_ACTION,
                summary='Native DNS policy source-owner declaration'
                if role == 'owner'
                else 'Independent native DNS policy review',
                metadata_json=value,
            )
        )
        current_time()
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise _deny() from None


def current_dns_offer_for_registration(*, scope, registration_fingerprint, now, clock=lambda: datetime.now(UTC)):
    """Read an already published exact offer; never replace a pending review."""
    try:
        from app.infrastructure_automation.remote_combined_technical_review_ui import read_combined_review_source

        begin_security_review_transaction()
        source = read_combined_review_source()
        context = _fresh_context(source, scope['connection_id'], clock())
        if context['data']['scope'] != scope or context['data']['registration_fingerprint'] != registration_fingerprint:
            return None
        current = _live_review_time(context, now, clock)
        if _fresh_context(source, scope['connection_id'], current) != context:
            return None
        _live_review_time(context, now, clock)
        return context['raw'].hex()
    except Exception:
        return None
    finally:
        db.session.rollback()


def current_dns_input_offer(*, scope, offer_fingerprint, now, clock=lambda: datetime.now(UTC)):
    """Independently reread the exact App-visible protected public offer."""
    try:
        from app.infrastructure_automation.remote_combined_technical_review_ui import read_combined_review_source

        begin_security_review_transaction()
        source = read_combined_review_source()
        context = _fresh_context(source, scope['connection_id'], clock())
        if context['data']['scope'] != scope or context['fingerprint'] != offer_fingerprint:
            return None
        current = _live_review_time(context, now, clock)
        if _fresh_context(source, scope['connection_id'], current) != context:
            return None
        _live_review_time(context, now, clock)
        return context['raw'].hex()
    except Exception:
        return None
    finally:
        db.session.rollback()


def current_dns_policy_approved_context(*, connection_id, offer_fingerprint, now, clock=lambda: datetime.now(UTC)):
    try:
        from app.infrastructure_automation.remote_combined_technical_review_ui import read_combined_review_source

        begin_security_review_transaction()
        source = read_combined_review_source()
        context = _fresh_context(source, connection_id, clock())
        if context['fingerprint'] != offer_fingerprint:
            return None
        current = _live_review_time(context, now, clock)
        result = approved_context(context, now=current)
        current = _live_review_time(context, now, clock)
        if (
            _fresh_context(source, connection_id, current) != context
            or approved_context(context, now=current) != result
        ):
            return None
        _live_review_time(context, now, clock)
        return result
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

    state = dns_policy_review_view(
        source=read_combined_review_source(), connection_id=connection_id, actor_id=actor_id, now=datetime.now(UTC)
    )
    return state['guard'] if state else None
