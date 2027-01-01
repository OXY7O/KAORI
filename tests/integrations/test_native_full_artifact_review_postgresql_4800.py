"""Actual committed independent artifact decisions; synthetic source/status inputs."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from sqlalchemy import select
from test_managed_native_key_review_4800 import key_context as key_context
from test_managed_native_setup_review_4800 import context as context
from test_native_dns_review_postgresql_4800 import dns_db as dns_db
from test_remote_technical_context_summary_4800 import _context
from test_remote_technical_signed_handoff_4800 import _TARGETS

from app.infrastructure_automation import managed_native_full_artifact_review as review
from scripts.devcontainer import native_full_artifact_admission as artifact
from scripts.devcontainer.combined_result_deployment import CombinedDeploymentPlan
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.native_dns_base_context import build_base_context
from scripts.devcontainer.native_full_base_context import build_full_base
from scripts.devcontainer.result_live_launcher import LiveResultDeployment


@pytest.fixture
def artifact_db(dns_db, monkeypatch):
    db, source, cid, mid, oid, rid, state, now, _ = dns_db
    scope = state['offer']['scope']
    authority = state['authority']
    deployment = dict(
        deployment_ref=authority.scope.deployment_ref,
        deployment_evidence_ref=authority.evidence_ref,
        source_owner_id=mid,
        checker_id=oid,
        cluster_id=scope['cluster'],
        expires_at=authority.expires_at.isoformat(),
    )
    base = build_full_base(
        build_base_context(
            scope=scope,
            deployment=deployment,
            context=replace(_context(), connection_id=cid),
            targets=_TARGETS,
            expires_at=now + timedelta(minutes=12),
            now=now,
        ),
        inventory_source_revision='a' * 40,
    )
    plan = CombinedDeploymentPlan(
        LiveResultDeployment(
            scope['project'], cid, scope['source'], 'sha256:' + '7' * 64, '8' * 64, 'sha256:' + '9' * 64
        )
    )
    status = canonical(
        dict(
            schema='kaori.automation.combined_native_setup_status.v1',
            scope=scope,
            intent_fingerprint='1' * 64,
            package_fingerprint='2' * 64,
            installation_fingerprint='3' * 64,
            registry_fingerprint='4' * 64,
            policy_generation='5' * 64,
            registered=sorted(artifact.PURPOSES),
            unavailable=[],
            issued_at=(now - timedelta(minutes=1)).isoformat(),
            expires_at=(now + timedelta(minutes=10)).isoformat(),
            **{f: False for f in artifact.FLAGS},
        )
    )
    state['artifact_status'] = status
    state['artifact_wire'] = artifact.build_offer(
        plan=plan,
        setup_wire=status,
        base=base,
        issued_at=now - timedelta(seconds=2),
        expires_at=now + timedelta(minutes=5),
        now=now,
    )
    monkeypatch.setattr(review, 'read_authority_file', lambda *a, **kw: state['artifact_wire'])
    monkeypatch.setattr(review, 'read_stable_setup_status_raw', lambda: state['artifact_status'])
    return db, source, cid, mid, oid, rid, state, now


def test_actual_full_artifact_dual_approval_and_readback(artifact_db):
    from app.models.audit import AuditEvent
    from scripts.devcontainer import combined_native_owner_review_workspace_job as workspace

    db, source, cid, mid, oid, rid, state, now = artifact_db

    def view(actor):
        return review.full_artifact_review_view(source=source, connection_id=cid, actor_id=actor, now=datetime.now(UTC))

    first = view(mid)
    assert first['state'] == 'owner_required' and first['guard'] and view(oid)['guard'] is None
    kwargs = dict(source=source, connection_id=cid, guard_value=first['guard'], auth_generation=1, now=now)
    with pytest.raises(ValueError):
        review.approve_full_artifact_review(actor_id=oid, **kwargs)
    review.approve_full_artifact_review(actor_id=mid, **kwargs)
    with pytest.raises(ValueError):
        review.approve_full_artifact_review(actor_id=mid, **kwargs)
    second = view(oid)
    assert second['state'] == 'checker_required' and second['guard'] and view(mid)['guard'] is None
    scope = state['offer']['scope']
    fp = sha256(state['artifact_wire']).hexdigest()
    packet = dict(schema=workspace.SCHEMA, operation='full-artifact-approval', scope=scope, offer_fingerprint=fp)
    assert workspace.read(packet, now=datetime.now(UTC)) is None
    review.approve_full_artifact_review(
        actor_id=oid, source=source, connection_id=cid, guard_value=second['guard'], auth_generation=1, now=now
    )
    approved = workspace.read(packet, now=datetime.now(UTC))
    assert (
        artifact.qualify_approval(state['artifact_wire'], approved['approval'], now=datetime.now(UTC))
        == approved['approval']
    )
    assert (
        approved['approval']['full_attachment_preparation_authorized']
        and not approved['approval']['execution_authorized']
    )
    assert (
        workspace.read(dict(packet, operation='full-artifact-offer', offer_fingerprint=None), now=datetime.now(UTC))
        == state['artifact_wire'].hex()
    )
    assert (
        workspace.read(dict(packet, operation='full-artifact-status', offer_fingerprint=None), now=datetime.now(UTC))
        == state['artifact_status'].hex()
    )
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
