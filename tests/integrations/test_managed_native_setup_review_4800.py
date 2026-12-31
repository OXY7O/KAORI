"""Real PostgreSQL exact owner approval; synthetic deployment/offer fixture only."""

import os
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation import managed_native_setup_review as review
from app.infrastructure_automation.remote_combined_technical_source import (
    TECHNICAL_CANDIDATE_SHA,
    CombinedTechnicalSourceReview,
    combined_technical_source_fingerprint,
    combined_technical_source_policy_blobs,
)
from scripts.devcontainer import combined_native_review_offer as offer


@pytest.fixture
def context(monkeypatch):
    if os.getenv('KAORI_QA_POSTGRES_RESULT_ATTEMPT') != '1':
        pytest.skip('Disposable PostgreSQL only')
    from app import create_app
    from app.extensions.db import db
    from app.models.integration import IntegrationInstance
    from app.models.rbac import Permission, Role, RolePermission
    from app.models.user import User

    app = create_app('testing')
    with app.app_context():
        assert db.engine.dialect.name == 'postgresql'
        app.config['APP_ENV'] = 'development'
        monkeypatch.setenv('APP_ENV', 'development')
        monkeypatch.setenv('KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW', '1')
        now = datetime.now(UTC)
        nonce = uuid4().hex
        with db.session.begin():
            role = Role(name='fixture-owner-' + nonce, display_name='Fixture owner')
            db.session.add(role)
            db.session.flush()
            for key in review._REQUIRED:
                p = db.session.scalar(select(Permission).where(Permission.key == key))
                if p is None:
                    p = Permission(key=key, module=key.split('.')[0], action=key.split('.')[-1])
                    db.session.add(p)
                    db.session.flush()
                db.session.add(RolePermission(role_id=role.id, permission_id=p.id))
            maker = User(
                username='fixture-owner-' + nonce,
                email='owner-' + nonce + '@example.invalid',
                role_id=role.id,
                auth_session_issued_at=now,
                auth_session_version=1,
            )
            other = User(
                username='fixture-checker-' + nonce,
                email='checker-' + nonce + '@example.invalid',
                role_id=role.id,
                auth_session_issued_at=now,
                auth_session_version=1,
            )
            ee = 'sha256:' + 'b' * 64
            conn = IntegrationInstance(
                integration_type='configuration_automation',
                provider_key='ansible',
                adapter_key='ansible',
                name='fixture-source-' + nonce,
                enabled=False,
                environment='development',
                lifecycle_status='active',
                readiness_status='validation_required',
                metadata_json={
                    'execution_enabled': False,
                    'mutation_authorized': False,
                    'execution_environment_digest': ee,
                },
            )
            db.session.add_all((maker, other, conn))
            db.session.flush()
            mid, cid, oid, rid = maker.id, conn.id, other.id, role.id
        profile, policy = combined_technical_source_policy_blobs()
        source = CombinedTechnicalSourceReview(
            TECHNICAL_CANDIDATE_SHA, combined_technical_source_fingerprint(), policy, profile
        )
        scope = dict(
            project='kaori-dev-fresh-vscode-' + 'a' * 16,
            cluster='11111111-1111-4111-8111-111111111111',
            source='c' * 40,
            image='sha256:' + 'd' * 64,
            connection_id=cid,
            source_review_fingerprint=source.fingerprint,
            ee_digest=ee,
        )
        authority = SimpleNamespace(
            scope=SimpleNamespace(deployment_ref='e' * 64, provider_key='openbao'),
            transit=SimpleNamespace(cluster_id=scope['cluster']),
            source_owner_id=mid,
            checker_id=oid,
            evidence_ref='f' * 64,
            issued_at=now - timedelta(minutes=2),
            expires_at=now + timedelta(minutes=20),
        )
        value = dict(
            schema=offer.SCHEMA,
            purpose=offer.PURPOSE,
            scope=scope,
            deployment_ref=authority.scope.deployment_ref,
            deployment_evidence_ref=authority.evidence_ref,
            source_owner_id=mid,
            checker_id=oid,
            intent_fingerprint='1' * 64,
            catalog_fingerprint='2' * 64,
            registered=['independent_clock_reference'],
            unavailable=['dns_resolution', 'network_path_policy', 'privileged_identity'],
            issued_at=(now - timedelta(minutes=1)).isoformat(),
            expires_at=(now + timedelta(minutes=10)).isoformat(),
            execution_authorized=False,
            mutation_authorized=False,
            full_preflight_verified=False,
        )
        state = {'offer': value, 'authority': authority, 'source': source}
        monkeypatch.setattr(
            review, 'read_current_offer', lambda **kw: canonical_statement(state['offer']) if state['offer'] else None
        )
        monkeypatch.setattr(review, '_deployment', lambda now: state['authority'])
        monkeypatch.setattr(review, '_application_source', lambda: scope['source'])
        monkeypatch.setattr(
            'app.infrastructure_automation.remote_combined_technical_review_ui.read_combined_review_source',
            lambda: state['source'],
        )
        yield db, source, cid, mid, oid, rid, state, now
        db.session.rollback()


def test_exact_current_owner_approval_is_one_committed_audit_and_read_only(context):
    from app.models.audit import AuditEvent

    db, source, cid, mid, oid, rid, state, now = context

    def view(actor=mid):
        return review.owner_review_view(source=source, connection_id=cid, actor_id=actor, now=now)

    assert view(oid) is None
    projected = view()
    assert projected['state'] == 'reviewable' and projected['registered_count'] == 1
    with pytest.raises(ValueError):
        review.approve_owner_review(
            source=source, connection_id=cid, actor_id=mid, guard=projected['guard'], auth_generation=2, now=now
        )
    with pytest.raises(ValueError):
        review.approve_owner_review(
            source=source, connection_id=cid, actor_id=oid, guard=projected['guard'], auth_generation=1, now=now
        )
    approved = review.approve_owner_review(
        source=source, connection_id=cid, actor_id=mid, guard=projected['guard'], auth_generation=1, now=now
    )
    assert (
        review.current_owner_approval(connection_id=cid, offer_fingerprint=approved, now=now)['intent_fingerprint']
        == '1' * 64
    )
    assert (
        review.approve_owner_review(
            source=source, connection_id=cid, actor_id=mid, guard=projected['guard'], auth_generation=1, now=now
        )
        == approved
    )
    assert view()['state'] == 'approved' and view()['guard'] is None
    from scripts.devcontainer import combined_native_owner_review_workspace_job as job

    envelope = dict(schema=job.SCHEMA, operation='deployment', scope=state['offer']['scope'], offer_fingerprint=None)
    deployment = job.read(envelope, now=now)
    assert (
        deployment['source_owner_id'] == mid
        and deployment['deployment_evidence_ref'] == state['authority'].evidence_ref
    )
    committed = job.read(dict(envelope, operation='approval', offer_fingerprint=approved), now=now)
    assert committed['intent_fingerprint'] == '1' * 64 and committed['execution_authorized'] is False
    assert job.read(dict(envelope, operation='approval', offer_fingerprint='0' * 64), now=now) is None
    with db.session.begin():
        rows = list(
            db.session.scalars(
                select(AuditEvent).where(AuditEvent.target_id == str(cid), AuditEvent.target_type == review._TARGET)
            )
        )
        assert len(rows) == 1 and rows[0].metadata_json['execution_authorized'] is False
        assert rows[0].metadata_json['mutation_authorized'] is False
        db.session.add(
            AuditEvent(target_type='role', target_id=str(rid), action='role.updated', summary='Fixture role changed')
        )
    assert view()['state'] == 'held'
    assert review.current_owner_approval(connection_id=cid, offer_fingerprint=approved, now=now) is None


@pytest.mark.parametrize('fault', ['expiry', 'foreign_ee', 'deployment_receipt', 'wrong_source', 'offer_changed'])
def test_stale_offer_cannot_approve_or_revive(context, fault):
    db, source, cid, mid, oid, rid, state, now = context
    projected = review.owner_review_view(source=source, connection_id=cid, actor_id=mid, now=now)
    assert projected['state'] == 'reviewable'
    if fault == 'expiry':
        now += timedelta(minutes=11)
    elif fault == 'foreign_ee':
        state['offer']['scope']['ee_digest'] = 'sha256:' + '3' * 64
    elif fault == 'deployment_receipt':
        state['authority'].evidence_ref = '4' * 64
    elif fault == 'wrong_source':
        state['source'] = None
    elif fault == 'offer_changed':
        state['offer']['intent_fingerprint'] = '5' * 64
    with pytest.raises(ValueError):
        review.approve_owner_review(
            source=source, connection_id=cid, actor_id=mid, guard=projected['guard'], auth_generation=1, now=now
        )
    from app.models.audit import AuditEvent

    with db.session.begin():
        assert (
            db.session.scalar(
                select(AuditEvent.id).where(AuditEvent.target_id == str(cid), AuditEvent.target_type == review._TARGET)
            )
            is None
        )
