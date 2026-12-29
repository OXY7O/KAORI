"""Combined six-revision atomic owner in a disposable PostgreSQL fixture."""

from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
from uuid import uuid4

import pytest
from sqlalchemy import select
from test_remote_combined_technical_controller_4800 import _start_fixture
from test_remote_combined_technical_controller_4800 import controller as controller

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation import remote_combined_technical_controller as ctl
from app.infrastructure_automation import remote_combined_technical_replacement as service
from app.infrastructure_automation.remote_credential_readback import _ReplacementReadback
from app.infrastructure_automation.remote_credential_transition import _ReplacementMember
from app.models.rbac import Permission
from app.models.scope_access import ScopeAccessPolicy, ScopeAccessPolicyRevision


@pytest.fixture
def replacement_owner(controller, monkeypatch):
    session, values, state, now = controller
    with session.begin():
        attempt = ctl.stage_combined_attempt(**values, now=now + timedelta(seconds=1))
        assert attempt is not None
    started_at = now + timedelta(seconds=2)
    worker, start = _start_fixture(values, state, attempt, started_at)
    state.append(worker)
    with session.begin():
        started = ctl.stage_combined_worker_start(**values, start=start, now=started_at)
        assert started is not None
    review, signature, members = prepare_replacement_fixture(session, values, state, now, attempt, started, monkeypatch)
    return session, values, state, now, start, review, signature, members, started


def prepare_replacement_fixture(session, values, state, now, attempt, started, monkeypatch):
    binding = values['binding']
    with session.begin():
        if (
            session.execute(
                select(Permission.id).where(Permission.key == 'secrets_pki.use_automation_credential')
            ).first()
            is None
        ):
            session.add(
                Permission(
                    key='secrets_pki.use_automation_credential',
                    module='secrets_pki',
                    action='use_automation_credential',
                )
            )
            session.flush()
        prior = ctl.read_combined_technical_context()
        prior = replace(prior, expires_at=attempt.consumed.expires_at)
        members = []
        for i, target in enumerate(values['targets'], 1):
            ids = (str(uuid4()), str(uuid4()))
            for policy_id, active in zip(ids, (True, False), strict=True):
                policy = ScopeAccessPolicy(
                    id=policy_id,
                    principal_user_id=binding.actor_id,
                    permission_key='secrets_pki.use_automation_credential',
                    integration_instance_id=binding.connection_id,
                    scope_level='automation_credential',
                    provider_namespace='',
                    mount='fixture',
                    current_revision=1,
                )
                rev = ScopeAccessPolicyRevision(
                    policy=policy,
                    revision_number=1,
                    lifecycle_status='active' if active else 'draft',
                    effective_from=now - timedelta(seconds=20),
                    effective_until=now + timedelta(seconds=150),
                    requested_by_user_id=binding.actor_id,
                    approved_by_user_id=state[0].evidence.checker_id if active else None,
                    approved_at=now - timedelta(seconds=10) if active else None,
                    change_reason='operational_access',
                    credential_evidence_ref='c' * 64 if active else None,
                )
                session.add_all((policy, rev))
            members.append(_ReplacementMember(target.asset_id, i, ids[0], 1, ids[1], 1, str(i) * 64, prior.expires_at))
        session.flush()
    members = tuple(members)
    material = service._review_material(binding, prior, members, prior.expires_at)
    review = service.CombinedCredentialReplacementReview(
        prior, members, sha256(canonical_statement(material)).hexdigest(), prior.expires_at
    )
    signature = state[2].sign(service.combined_replacement_statement(binding, review, started))
    # Upstream issuer/console and inventory are explicit synthetic test readbacks.
    # The six revisions and audit/marker writes are the real PostgreSQL transaction.
    monkeypatch.setattr(service, 'review_combined_credential_replacement', lambda **kwargs: review)
    monkeypatch.setattr(service, '_read_replaced_combined_context', lambda **kwargs: prior)

    def readback(*args, **kwargs):
        for member in members:
            for policy_id, expected in ((member.local_policy_id, 'revoked'), (member.remote_policy_id, 'active')):
                policy = session.get(ScopeAccessPolicy, policy_id, populate_existing=True)
                assert policy.current_revision == 2
                row = session.execute(
                    select(ScopeAccessPolicyRevision).where(
                        ScopeAccessPolicyRevision.policy_id == policy_id, ScopeAccessPolicyRevision.revision_number == 2
                    )
                ).scalar_one()
                assert row.lifecycle_status == expected
        return _ReplacementReadback('f' * 64, prior.expires_at)

    monkeypatch.setattr(service, '_readback', readback)
    return review, signature, members


def test_combined_replacement_commits_all_six_and_post_readback(replacement_owner):
    session, values, state, now, start, review, signature, members, started = replacement_owner
    with session.begin():
        proof = service.stage_combined_credential_replacement(
            **values, start=start, review=review, reviewer_signature=signature, now=now + timedelta(seconds=3)
        )
        assert proof is not None and proof.replacement_fingerprint == 'f' * 64
    state[0] = replace(state[0], replacement_evidence=proof)
    with session.begin():
        assert ctl.current_combined_worker(**values, start=start, now=now + timedelta(seconds=4)) == started
        for member in members:
            assert session.get(ScopeAccessPolicy, member.local_policy_id).current_revision == 2
            assert session.get(ScopeAccessPolicy, member.remote_policy_id).current_revision == 2
        assert (
            service.stage_combined_credential_replacement(
                **values, start=start, review=review, reviewer_signature=signature, now=now + timedelta(seconds=4)
            )
            is None
        )


def test_combined_replacement_rollback_if_native_readback_refused(replacement_owner, monkeypatch):
    session, values, state, now, start, review, signature, members, _started = replacement_owner

    def refused(*args, **kwargs):
        raise RuntimeError('fixture readback refused')

    monkeypatch.setattr(service, '_readback', refused)
    with session.begin():
        assert (
            service.stage_combined_credential_replacement(
                **values, start=start, review=review, reviewer_signature=signature, now=now + timedelta(seconds=3)
            )
            is None
        )
    with session.begin():
        for member in members:
            assert session.get(ScopeAccessPolicy, member.local_policy_id).current_revision == 1
            assert session.get(ScopeAccessPolicy, member.remote_policy_id).current_revision == 1
