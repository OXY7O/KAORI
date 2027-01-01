"""Actual PostgreSQL committed decisions; only source/custody/inventory inputs synthetic."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from sqlalchemy import select
from test_managed_native_key_review_4800 import key_context as key_context
from test_managed_native_setup_review_4800 import context as context
from test_native_dns_policy_input_offer_4800 import basis
from test_remote_technical_context_summary_4800 import _context
from test_remote_technical_signed_handoff_4800 import _TARGETS

from app.infrastructure_automation import managed_native_dns_policy_review as review
from app.infrastructure_automation import managed_native_setup_review as setup
from app.infrastructure_automation.remote_combined_technical_context import CombinedTechnicalContextSnapshot
from scripts.devcontainer import native_dns_policy_input_offer as offer


@pytest.fixture
def dns_db(key_context, monkeypatch):
    db, source, cid, mid, oid, rid, state, now = key_context
    scope = state['offer']['scope']
    authority = state['authority']
    target = replace(_context(), connection_id=cid)
    snapshot = CombinedTechnicalContextSnapshot(
        target,
        _TARGETS,
        target.fingerprint(_TARGETS),
        source.revision,
        'a' * 40,
        scope['ee_digest'],
        now + timedelta(minutes=12),
    )
    monkeypatch.setattr(review, 'read_combined_technical_context', lambda **kw: snapshot)
    monkeypatch.setattr(setup, '_mount', lambda project: project == scope['project'])
    parts = basis()
    parts['scope'] = scope
    deployment = dict(
        deployment_ref=authority.scope.deployment_ref,
        deployment_evidence_ref=authority.evidence_ref,
        source_owner_id=mid,
        checker_id=oid,
        cluster_id=scope['cluster'],
        expires_at=authority.expires_at.isoformat(),
    )

    def make(issued, expires, at):
        return offer.build_input_offer(
            basis=parts,
            deployment=deployment,
            base_context=target,
            targets=_TARGETS,
            scope_expires_at=snapshot.expires_at,
            issued_at=issued,
            expires_at=expires,
            now=at,
        )

    state['dns_wire'] = make(now - timedelta(seconds=2), now + timedelta(minutes=10), now)
    monkeypatch.setattr(review, 'read_authority_file', lambda *a, **kw: state['dns_wire'])
    return db, source, cid, mid, oid, rid, state, now, make


def test_actual_committed_dns_owner_checker_audit_and_workspace_readback(dns_db):
    from app.models.audit import AuditEvent
    from scripts.devcontainer import combined_native_owner_review_workspace_job as workspace

    db, source, cid, mid, oid, rid, state, now, _ = dns_db

    def view(actor):
        return review.dns_policy_review_view(source=source, connection_id=cid, actor_id=actor, now=datetime.now(UTC))

    first = view(mid)
    assert first['state'] == 'owner_required' and first['guard'] and view(oid)['guard'] is None
    rows = [
        dict(asset_id=t.asset_id, name='fixture-authoritative.example.invalid', expected_ipv4='192.0.2.5')
        for t in _TARGETS
    ]
    kwargs = dict(
        source=source,
        connection_id=cid,
        guard_value=first['guard'],
        auth_generation=1,
        now=now,
        provider_policy_reference='fixture reviewed zone',
        rows=rows,
    )
    with pytest.raises(ValueError):
        review.approve_dns_policy_review(actor_id=oid, **kwargs)
    review.approve_dns_policy_review(actor_id=mid, **kwargs)
    with pytest.raises(ValueError):
        review.approve_dns_policy_review(actor_id=mid, **kwargs)
    second = view(oid)
    assert second['state'] == 'checker_required' and second['guard'] and view(mid)['guard'] is None
    fp = sha256(state['dns_wire']).hexdigest()
    packet = dict(
        schema=workspace.SCHEMA, operation='dns-approved-context', scope=state['offer']['scope'], offer_fingerprint=fp
    )
    assert workspace.read(packet, now=datetime.now(UTC)) is None
    review.approve_dns_policy_review(
        source=source, connection_id=cid, actor_id=oid, guard_value=second['guard'], auth_generation=1, now=now
    )
    assert view(mid)['state'] == 'approved' and view(oid)['state'] == 'approved'
    actual = workspace.read(packet, now=datetime.now(UTC))
    assert actual['approval']['source_owner_id'] == mid and actual['approval']['checker_id'] == oid
    assert actual['approval']['owner_decision'] != actual['approval']['checker_decision']
    assert actual['approval']['execution_authorized'] is False
    with db.session.begin():
        events = list(
            db.session.scalars(
                select(AuditEvent).where(
                    AuditEvent.target_type == review._TARGET,
                    AuditEvent.target_id == str(cid),
                    AuditEvent.action == review._ACTION,
                )
            )
        )
        assert len(events) == 2 and {e.actor_user_id for e in events} == {mid, oid}
        db.session.add(
            AuditEvent(target_type='role', target_id=str(rid), action='role.updated', summary='Synthetic role drift')
        )
    assert workspace.read(packet, now=datetime.now(UTC)) is None


def test_actual_owner_refresh_request_is_separate_committed_audit(dns_db):
    from app.models.audit import AuditEvent
    from scripts.devcontainer import combined_native_owner_review_workspace_job as workspace

    db, source, cid, mid, oid, rid, state, now, make = dns_db
    state['dns_wire'] = make(now - timedelta(seconds=10), now - timedelta(seconds=1), now - timedelta(seconds=5))

    def view(actor):
        return review.dns_policy_review_view(source=source, connection_id=cid, actor_id=actor, now=datetime.now(UTC))

    first = view(mid)
    assert first['state'] == 'expired' and first['guard'] and view(oid)['guard'] is None
    kwargs = dict(source=source, connection_id=cid, guard_value=first['guard'], auth_generation=1, now=now)
    with pytest.raises(ValueError):
        review.request_dns_policy_refresh(actor_id=oid, **kwargs)
    review.request_dns_policy_refresh(actor_id=mid, **kwargs)
    assert view(mid)['state'] == 'refresh_requested' and view(mid)['guard'] is None
    with pytest.raises(ValueError):
        review.request_dns_policy_refresh(actor_id=mid, **kwargs)
    fp = sha256(state['dns_wire']).hexdigest()
    packet = dict(
        schema=workspace.SCHEMA, operation='dns-refresh-request', scope=state['offer']['scope'], offer_fingerprint=fp
    )
    current = workspace.read(packet, now=datetime.now(UTC))
    assert current['public_review_preparation_authorized'] is True and current['execution_authorized'] is False
    assert workspace.read(dict(packet, operation='dns-approved-context'), now=datetime.now(UTC)) is None
    with db.session.begin():
        events = list(
            db.session.scalars(
                select(AuditEvent).where(AuditEvent.target_type == review._TARGET, AuditEvent.target_id == str(cid))
            )
        )
        assert len(events) == 1 and events[0].action == review._REFRESH_ACTION
