"""Independent local Development owner/checker review of exact full artifacts.

Only the fixed protected read-only host mailbox can offer a candidate. This
App service records two exact decisions for attachment preparation; never
creates a deployment plan, calls a worker, or authorizes host execution.
"""

from datetime import UTC, datetime
from hashlib import sha256

from sqlalchemy import select

from app.extensions.db import db
from app.infrastructure_automation import managed_native_dns_policy_review as native
from app.infrastructure_automation import managed_native_setup_review as setup
from app.infrastructure_automation.remote_combined_setup_status import read_stable_setup_status_raw
from app.infrastructure_automation.security_review import begin_security_review_transaction
from app.models.audit import AuditEvent
from app.models.user import User
from app.security.authority_files import read_authority_file
from scripts.devcontainer import native_full_artifact_admission as admission
from scripts.devcontainer.combined_result_deployment import decode_combined_plan
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.portable_native_setup_display import _utc

_TARGET = 'automation_native_full_artifact_review'
_ACTION = 'automation.native_full_artifact_review.approved'
_SCHEMA = 'kaori.automation.native_full_artifact_actor_decision.v1'


def _deny():
    return ValueError('Full artifact review unavailable or changed')


def read_offer(*, now):
    try:
        raw = read_authority_file(setup.READER, admission.FILE, max_bytes=admission.LIMIT)
        data = admission.parse_offer(raw, now=now)
        if (
            not setup._mount(data['scope']['project'])
            or read_authority_file(setup.READER, admission.FILE, max_bytes=admission.LIMIT) != raw
            or not setup._mount(data['scope']['project'])
        ):
            raise _deny()
        return raw
    except Exception:
        return None


def _context(source, cid, now):
    from app.infrastructure_automation.remote_combined_technical_review_ui import read_combined_review_source

    raw = read_offer(now=now)
    data = admission.parse_offer(raw, now=now)
    scope = data['scope']
    if cid != scope['connection_id']:
        raise _deny()
    base, actors = native._base_context(
        source, scope, now, offer_issued_at=_utc(data['issued_at']), full_attachment=True
    )
    status = read_stable_setup_status_raw()
    plan = decode_combined_plan(bytes.fromhex(data['plan_wire']))
    if (
        admission.build_offer(
            plan=plan,
            setup_wire=status,
            base=base,
            issued_at=_utc(data['issued_at']),
            expires_at=_utc(data['expires_at']),
            now=now,
        )
        != raw
    ):
        raise _deny()
    if (
        read_offer(now=now) != raw
        or read_stable_setup_status_raw() != status
        or read_combined_review_source() != source
    ):
        raise _deny()
    return dict(raw=raw, data=data, fingerprint=sha256(raw).hexdigest(), actors=actors)


def _guard(context, role, owner_ref):
    actor, access = context['actors'][role]
    return sha256(
        canonical(
            dict(
                schema='kaori.automation.native_full_artifact_guard.v1',
                offer_fingerprint=context['fingerprint'],
                actor_id=actor,
                actor_access=list(access),
                role=role,
                owner_record_ref=owner_ref,
            )
        )
    ).hexdigest()


def _record(context, role, *, now, owner_ref=None):
    data = context['data']
    actor, access = context['actors'][role]
    if not _utc(data['issued_at']) <= now < _utc(data['expires_at']) or (
        role == 'owner' and owner_ref is not None or role == 'checker' and not setup._hex(owner_ref)
    ):
        raise _deny()
    return dict(
        schema=_SCHEMA,
        role=role,
        actor_id=actor,
        actor_access=list(access),
        scope=data['scope'],
        offer_fingerprint=context['fingerprint'],
        plan_fingerprint=data['plan_fingerprint'],
        setup_fingerprint=data['setup_fingerprint'],
        owner_record_ref=owner_ref,
        approved_at=now.isoformat(),
        expires_at=data['expires_at'],
        full_attachment_preparation_authorized=True,
        **{f: False for f in admission.FLAGS},
    )


def _latest(cid, actor):
    return db.session.scalar(
        select(AuditEvent)
        .where(
            AuditEvent.target_type == _TARGET,
            AuditEvent.target_id == str(cid),
            AuditEvent.action == _ACTION,
            AuditEvent.actor_user_id == actor,
        )
        .order_by(AuditEvent.id.desc())
        .limit(1)
        .with_for_update(of=AuditEvent)
        .execution_options(populate_existing=True)
    )


def _matches(event, context, role, *, now, owner_ref=None):
    try:
        actor, access = context['actors'][role]
        approved = _utc(event.metadata_json['approved_at'])
        return (
            type(event.id) is int
            and event.id > 0
            and event.actor_user_id == actor
            and _utc(context['data']['issued_at']) <= approved <= now < _utc(context['data']['expires_at'])
            and canonical(event.metadata_json) == canonical(_record(context, role, now=approved, owner_ref=owner_ref))
            and not native._actor_changed(event, actor, access)
        )
    except Exception:
        return False


def _records(context, *, now):
    cid = context['data']['scope']['connection_id']
    owner = _latest(cid, context['actors']['owner'][0])
    checker = _latest(cid, context['actors']['checker'][0])
    owner_ok = _matches(owner, context, 'owner', now=now)
    owner_ref = native.record_ref(owner) if owner_ok else None
    checker_ok = (
        owner_ok
        and checker is not None
        and checker.id > owner.id
        and _matches(checker, context, 'checker', now=now, owner_ref=owner_ref)
    )
    held = any(
        e is not None
        and isinstance(e.metadata_json, dict)
        and e.metadata_json.get('offer_fingerprint') == context['fingerprint']
        and not ok
        for e, ok in ((owner, owner_ok), (checker, checker_ok))
    )
    return owner, checker, owner_ref, checker_ok, held


def _view(context, actor_id, *, now):
    if actor_id not in {row[0] for row in context['actors'].values()}:
        return None
    role = 'owner' if actor_id == context['actors']['owner'][0] else 'checker'
    _, _, owner_ref, checker_ok, held = _records(context, now=now)
    state = (
        'held' if held else 'approved' if checker_ok else 'owner_required' if owner_ref is None else 'checker_required'
    )
    editable = (role == 'owner' and state == 'owner_required') or (role == 'checker' and state == 'checker_required')
    plan = decode_combined_plan(bytes.fromhex(context['data']['plan_wire'])).artifact
    return dict(
        state=state,
        role=role,
        expires_at=context['data']['expires_at'],
        guard=_guard(context, role, owner_ref) if editable else None,
        source=plan.source,
        gate_image=plan.gate_image,
        controller_image=plan.controller_image,
        plan_fingerprint=context['data']['plan_fingerprint'],
    )


def _approved(context, *, now):
    _, checker, owner_ref, checker_ok, held = _records(context, now=now)
    if held or not checker_ok:
        return None
    return dict(
        offer_wire=context['raw'].hex(),
        approval=admission.approval_statement(
            context['data'],
            offer_fingerprint=context['fingerprint'],
            owner_decision=owner_ref,
            checker_decision=native.record_ref(checker),
        ),
    )


def full_artifact_review_view(*, source, connection_id, actor_id, now):
    try:
        begin_security_review_transaction()
        return _view(_context(source, connection_id, now), actor_id, now=now)
    except Exception:
        return None
    finally:
        db.session.rollback()


def approve_full_artifact_review(
    *, source, connection_id, actor_id, guard_value, auth_generation, now, clock=lambda: datetime.now(UTC)
):
    from app.access.authentication.mfa.service import has_recent_kaori_admission

    try:
        begin_security_review_transaction()
        context = _context(source, connection_id, clock())
        actor = db.session.get(User, actor_id, populate_existing=True, with_for_update={'of': User})

        def current_time():
            t = clock()
            if (
                not now <= t < _utc(context['data']['expires_at'])
                or actor is None
                or type(auth_generation) is not int
                or actor.auth_session_version != auth_generation
                or not has_recent_kaori_admission(actor, now=t)
            ):
                raise _deny()
            return t

        cur = current_time()
        view = _view(context, actor_id, now=cur)
        if not view or not view['guard'] or view['guard'] != guard_value:
            raise _deny()
        cur = current_time()
        if _context(source, connection_id, cur) != context or _view(context, actor_id, now=cur) != view:
            raise _deny()
        cur = current_time()
        _, _, owner_ref, _, _ = _records(context, now=cur)
        value = _record(context, view['role'], now=current_time(), owner_ref=owner_ref)
        db.session.add(
            AuditEvent(
                actor_user_id=actor_id,
                target_type=_TARGET,
                target_id=str(connection_id),
                action=_ACTION,
                summary='Full native artifact preparation reviewed',
                metadata_json=value,
            )
        )
        current_time()
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise _deny() from None


def current_full_artifact_approval(*, scope, offer_fingerprint, now, clock=lambda: datetime.now(UTC)):
    from app.infrastructure_automation.remote_combined_technical_review_ui import read_combined_review_source

    try:
        begin_security_review_transaction()
        source = read_combined_review_source()
        first = clock()
        if first < now:
            raise _deny()
        context = _context(source, scope['connection_id'], first)
        if context['data']['scope'] != scope or context['fingerprint'] != offer_fingerprint:
            raise _deny()
        approved = _approved(context, now=first)
        final = clock()
        if (
            final < first
            or approved is None
            or _context(source, scope['connection_id'], final) != context
            or _approved(context, now=clock()) != approved
            or clock() >= _utc(context['data']['expires_at'])
        ):
            raise _deny()
        return approved
    except Exception:
        return None
    finally:
        db.session.rollback()


def current_full_artifact_offer(*, scope, now, clock=lambda: datetime.now(UTC)):
    from app.infrastructure_automation.remote_combined_technical_review_ui import read_combined_review_source

    try:
        begin_security_review_transaction()
        source = read_combined_review_source()
        t = clock()
        if t < now:
            raise _deny()
        context = _context(source, scope['connection_id'], t)
        if context['data']['scope'] != scope or _context(source, scope['connection_id'], clock()) != context:
            raise _deny()
        return context['raw'].hex()
    except Exception:
        return None
    finally:
        db.session.rollback()


def current_full_artifact_status(*, scope, now, clock=lambda: datetime.now(UTC)):
    from app.infrastructure_automation.remote_combined_technical_review_ui import read_combined_review_source

    try:
        begin_security_review_transaction()
        source = read_combined_review_source()
        t = clock()
        if t < now:
            raise _deny()
        base, actors = native._base_context(source, scope, t, full_attachment=True)
        raw = read_stable_setup_status_raw()
        data = admission.qualify_setup(raw, now=t)
        current, roles = native._base_context(source, scope, clock(), full_attachment=True)
        from scripts.devcontainer.native_full_base_context import freeze_full_base

        final = clock()
        if (
            data['scope'] != scope
            or roles != actors
            or freeze_full_base(current, until=_utc(base['base']['expires_at']), now=final) != base
            or read_stable_setup_status_raw() != raw
            or read_combined_review_source() != source
        ):
            raise _deny()
        admission.qualify_setup(raw, now=clock())
        return raw.hex()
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

    view = full_artifact_review_view(
        source=read_combined_review_source(), connection_id=connection_id, actor_id=actor_id, now=datetime.now(UTC)
    )
    return view['guard'] if view else None
