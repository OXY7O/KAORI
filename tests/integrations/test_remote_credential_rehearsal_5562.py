"""Disposable PostgreSQL revision and audit rehearsal; authority is synthetic."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select, text

from app.infrastructure_automation import remote_credential_rehearsal as service
from app.infrastructure_automation.credential_scope_target import CREDENTIAL_USE_PERMISSION
from app.infrastructure_automation.remote_credential_transition import (
    RemoteCredentialTransitionReview,
    _ReplacementMember,
)
from app.infrastructure_automation.source import AutomationPilotDenied
from app.models.notification import Notification
from app.models.scope_access import ScopeAccessPolicy, ScopeAccessPolicyRevision


@pytest.fixture
def postgres_rehearsal(monkeypatch):
    if os.getenv('KAORI_QA_POSTGRES_RESULT_ATTEMPT') != '1':
        pytest.skip('Requires disposable PostgreSQL CI fixture')
    from app import create_app
    from app.extensions.db import db
    from app.models.integration import IntegrationInstance
    from app.models.rbac import Permission
    from app.models.user import User

    app = create_app('testing')
    with app.app_context():
        session = db.session()
        assert db.engine.dialect.name == 'postgresql'
        now = datetime.now(UTC)
        expiry = now + timedelta(minutes=5)
        unique = uuid4().hex
        members = []
        with session.begin():
            users = [User(username=f'qa-{unique}-{i}', email=f'{unique}-{i}@example.invalid') for i in range(4)]
            provider = IntegrationInstance(
                integration_type='secrets_pki',
                provider_key='openbao',
                adapter_key='openbao_http_v1',
                name=f'qa-{unique}',
                enabled=False,
            )
            session.add_all([*users, provider])
            permission = session.execute(
                select(Permission).where(Permission.key == CREDENTIAL_USE_PERMISSION)
            ).scalar_one_or_none()
            if permission is None:
                session.add(
                    Permission(key=CREDENTIAL_USE_PERMISSION, module='secrets_pki', action='use_automation_credential')
                )
            session.flush()
            actor, requester, checker, old_checker = (user.id for user in users)
            provider_id = provider.id
            for i in range(3):
                ids = []
                for remote in (False, True):
                    policy = ScopeAccessPolicy(
                        principal_user_id=actor,
                        integration_instance_id=provider_id,
                        permission_key=CREDENTIAL_USE_PERMISSION,
                        scope_level='automation_credential',
                        provider_namespace='',
                        mount='ssh',
                        current_revision=1 if remote else 2,
                    )
                    session.add(policy)
                    session.flush()
                    ids.append(policy.id)
                    common = {
                        'policy_id': policy.id,
                        'effective_from': now - timedelta(minutes=1),
                        'effective_until': expiry,
                        'requested_by_user_id': requester,
                        'change_reason': 'operational_access',
                    }
                    session.add(ScopeAccessPolicyRevision(revision_number=1, lifecycle_status='draft', **common))
                    if not remote:
                        session.add(
                            ScopeAccessPolicyRevision(
                                revision_number=2,
                                lifecycle_status='active',
                                approved_by_user_id=old_checker,
                                approved_at=now - timedelta(seconds=10),
                                credential_evidence_ref='c' * 64,
                                **common,
                            )
                        )
                members.append(
                    _ReplacementMember(str(uuid4()), i + 1, ids[0], 2, ids[1], 1, str(i + 1) * 64, expiry)
                )
        review = RemoteCredentialTransitionReview('d' * 64, 'e' * 64, tuple(members), expiry)
        kwargs = {
            'connection_id': provider_id,
            'maker_id': actor,
            'checker_id': checker,
            'request_fingerprint': 'a' * 64,
            'worker_identity': 'automation@fixture',
            'runtime_identity': 'container:fixture',
        }
        monkeypatch.setattr(service, 'review_remote_credential_transition', lambda **kw: review)

        def begin():
            assert session.execute(text('SHOW transaction_isolation')).scalar_one() == 'read committed'

        monkeypatch.setattr(service, 'begin_security_review_transaction', begin)
        yield session, review, kwargs


def _snapshot(session, review, checker):
    ids = [identity for member in review.members for identity in (member.local_policy_id, member.remote_policy_id)]
    policies = session.scalars(select(ScopeAccessPolicy).where(ScopeAccessPolicy.id.in_(ids))).all()
    revisions = session.scalars(
        select(ScopeAccessPolicyRevision).where(ScopeAccessPolicyRevision.policy_id.in_(ids))
    ).all()
    events = session.scalars(select(Notification).where(Notification.user_id == checker)).all()
    return (
        sorted((policy.id, policy.current_revision) for policy in policies),
        sorted((row.policy_id, row.revision_number, row.lifecycle_status) for row in revisions),
        len(events),
    )


@pytest.mark.parametrize('failure', ['none', 'audit', 'readback'])
def test_postgres_rehearsal_rolls_back_all_six_revisions_and_audit(postgres_rehearsal, monkeypatch, failure):
    session, review, kwargs = postgres_rehearsal
    checker = kwargs['checker_id']
    with session.begin():
        before = _snapshot(session, review, checker)
    original = service.stage_operational_activity
    calls = []

    def audit(**values):
        result = original(**values)
        calls.append(values)
        if failure == 'audit' and len(calls) == 3:
            raise RuntimeError('synthetic audit failure')
        return result

    def readback(**values):
        staged = _snapshot(session, review, checker)
        assert len(staged[1]) == len(before[1]) + 6
        assert staged[2] == before[2] + 6
        assert all(
            (member.local_policy_id, 3, 'revoked') in staged[1]
            and (member.remote_policy_id, 2, 'active') in staged[1]
            for member in review.members
        )
        if failure == 'readback':
            return None
        return SimpleNamespace(fingerprint='f' * 64, execution_authorized=False, mutation_authorized=False)

    monkeypatch.setattr(service, 'stage_operational_activity', audit)
    monkeypatch.setattr(service, '_review_replacement_readback', readback)
    if failure == 'none':
        assert service.rehearse_remote_credential_replacement(**kwargs) == 'f' * 64
    else:
        with pytest.raises(AutomationPilotDenied):
            service.rehearse_remote_credential_replacement(**kwargs)
    assert not session.in_transaction()
    with session.begin():
        assert _snapshot(session, review, checker) == before
