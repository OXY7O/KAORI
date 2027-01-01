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
    assert review.current_five_key_approval(connection_id=cid, offer_fingerprint=fingerprint, now=now) is None


def test_changed_offer_refuses_stale_guard(key_context):
    _, source, cid, mid, _, _, state, now = key_context
    first = review.key_review_view(source=source, connection_id=cid, actor_id=mid, now=now)
    state['key_offer']['intent_fingerprint'] = '8' * 64
    with pytest.raises(ValueError):
        review.approve_key_review(
            source=source, connection_id=cid, actor_id=mid, guard_value=first['guard'], auth_generation=1, now=now
        )
