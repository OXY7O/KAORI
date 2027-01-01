"""Actual PostgreSQL maker/checker approval, no native mutation."""

from hashlib import sha256

import pytest
from sqlalchemy import select
from test_managed_native_setup_review_4800 import context as context

from app.common.credential_version_proof import canonical_statement as canonical
from app.infrastructure_automation import managed_native_key_review as review
from scripts.devcontainer import native_five_key_offer as offer


@pytest.fixture
def key_context(context, monkeypatch):
    db, source, cid, mid, oid, rid, state, now = context
    from uuid import uuid4

    from app.infrastructure_automation import managed_native_setup_review as setup
    from app.models.rbac import Permission, Role, RolePermission
    from app.models.user import User

    # Real X300 policy: Maker can request, independent Checker can approve.
    # Neither actor receives the other's role-specific permission.
    required = (setup._REQUIRED - {'secrets_pki.request_credential_issuer'}) | {
        'secrets_pki.approve_credential_issuer'
    }
    with db.session.begin():
        role = Role(name='fixture-key-checker-' + uuid4().hex, display_name='Fixture key checker')
        db.session.add(role)
        db.session.flush()
        for key in required:
            p = db.session.scalar(select(Permission).where(Permission.key == key))
            if p is None:
                p = Permission(key=key, module=key.split('.')[0], action=key.split('.')[-1])
                db.session.add(p)
                db.session.flush()
            db.session.add(RolePermission(role_id=role.id, permission_id=p.id))
        db.session.get(User, oid).role_id = role.id
    old = state['offer']
    value = dict(
        schema=offer.SCHEMA,
        purpose=offer.PURPOSE,
        scope=old['scope'],
        deployment_ref=old['deployment_ref'],
        deployment_evidence_ref=old['deployment_evidence_ref'],
        source_owner_id=mid,
        checker_id=oid,
        intent_fingerprint='9' * 64,
        independent_owner_ref=offer.independent_owner_ref(old['scope'], old),
        network_source_fingerprint='7' * 64,
        keys=list(offer.KEYS),
        issued_at=old['issued_at'],
        expires_at=old['expires_at'],
        **{f: False for f in offer.FLAGS},
    )
    state['key_offer'] = value
    monkeypatch.setattr(review, 'read_current_offer', lambda **kw: canonical(state['key_offer']))
    return context


def test_owner_and_checker_exact_order_and_committed_readback(key_context):
    from app.models.audit import AuditEvent
    from scripts.devcontainer import combined_native_owner_review_workspace_job as job

    db, source, cid, mid, oid, rid, state, now = key_context

    def view(actor):
        return review.key_review_view(source=source, connection_id=cid, actor_id=actor, now=now)

    first = view(mid)
    assert first['state'] == 'owner_required' and first['guard'] and view(oid)['guard'] is None
    preflight = dict(schema=job.SCHEMA, operation='key-deployment',
                     scope=state['key_offer']['scope'], offer_fingerprint=None)
    qualified = job.read(preflight, now=now)
    assert qualified['source_owner_id'] == mid and qualified['checker_id'] == oid
    with pytest.raises(ValueError):
        review.approve_key_review(
            source=source, connection_id=cid, actor_id=oid, guard_value=first['guard'], auth_generation=1, now=now
        )
    with pytest.raises(ValueError):
        review.approve_key_review(
            source=source, connection_id=cid, actor_id=mid, guard_value=first['guard'], auth_generation=2, now=now
        )
    review.approve_key_review(
        source=source, connection_id=cid, actor_id=mid, guard_value=first['guard'], auth_generation=1, now=now
    )
    fingerprint = sha256(canonical(state['key_offer'])).hexdigest()
    assert review.current_five_key_approval(connection_id=cid, offer_fingerprint=fingerprint, now=now) is None
    packet = dict(schema=job.SCHEMA, operation='key-approved-context',
                  scope=state['key_offer']['scope'], offer_fingerprint=fingerprint)
    assert job.read(packet, now=now) is None
    second = view(oid)
    assert second['state'] == 'checker_required' and second['guard'] and view(mid)['guard'] is None
    review.approve_key_review(
        source=source, connection_id=cid, actor_id=oid, guard_value=second['guard'], auth_generation=1, now=now
    )
    assert view(mid)['state'] == 'approved' and view(oid)['state'] == 'approved'
    result = job.read(
        dict(
            schema=job.SCHEMA,
            operation='key-approval',
            scope=state['key_offer']['scope'],
            offer_fingerprint=fingerprint,
        ),
        now=now,
    )
    assert result['intent_fingerprint'] == '9' * 64 and all(result[f] is False for f in offer.FLAGS)
    assert result['owner_decision'] != result['checker_decision']
    assert job.read(packet, now=now) == dict(offer_wire=canonical(state['key_offer']).hex(), approval=result)
    assert job.read(dict(packet, offer_fingerprint='0' * 64), now=now) is None
    from datetime import timedelta
    assert job.read(packet, now=now + timedelta(hours=25)) is None
    with db.session.begin():
        count = list(
            db.session.scalars(
                select(AuditEvent).where(AuditEvent.target_type == review._TARGET, AuditEvent.target_id == str(cid))
            )
        )
        assert len(count) == 2
        db.session.add(
            AuditEvent(target_type='role', target_id=str(rid), action='role.updated', summary='Fixture role changed')
        )
    assert view(mid)['state'] == 'held'
    assert job.read(packet, now=now) is None
    assert review.current_five_key_approval(connection_id=cid, offer_fingerprint=fingerprint, now=now) is None


def test_changed_offer_refuses_stale_guard(key_context):
    _, source, cid, mid, _, _, state, now = key_context
    first = review.key_review_view(source=source, connection_id=cid, actor_id=mid, now=now)
    state['key_offer']['intent_fingerprint'] = '8' * 64
    with pytest.raises(ValueError):
        review.approve_key_review(
            source=source, connection_id=cid, actor_id=mid, guard_value=first['guard'], auth_generation=1, now=now
        )



@pytest.mark.parametrize('actor_role,missing', [('owner', 'secrets_pki.request_credential_issuer'),
                                                 ('checker', 'secrets_pki.approve_credential_issuer')])
def test_missing_role_specific_permission_refuses_both_views(key_context, actor_role, missing):
    from app.models.rbac import Permission, RolePermission
    from app.models.user import User
    from scripts.devcontainer import combined_native_owner_review_workspace_job as job

    db, source, cid, mid, oid, _, state, now = key_context
    first = review.key_review_view(source=source, connection_id=cid, actor_id=mid, now=now)
    assert first is not None and first['guard']
    with db.session.begin():
        role_id = db.session.get(User, mid if actor_role == 'owner' else oid).role_id
        permission = db.session.scalar(select(Permission).where(Permission.key == missing))
        binding = db.session.scalar(select(RolePermission).where(
            RolePermission.role_id == role_id, RolePermission.permission_id == permission.id
        ))
        db.session.delete(binding)
    for actor in (mid, oid):
        assert review.key_review_view(source=source, connection_id=cid, actor_id=actor, now=now) is None
    assert job.read(dict(schema=job.SCHEMA, operation='key-deployment',
                         scope=state['key_offer']['scope'], offer_fingerprint=None), now=now) is None
    with pytest.raises(ValueError):
        review.approve_key_review(source=source, connection_id=cid, actor_id=mid,
                                  guard_value=first['guard'], auth_generation=1, now=now)
