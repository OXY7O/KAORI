"""Synthetic operation-specific grant replacement preconditions, never activation."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.infrastructure_automation import remote_credential_transition as service
from app.infrastructure_automation.credential_scope_target import CREDENTIAL_USE_PERMISSION
from tests.integrations.test_remote_result_handoff_5555 import _TARGETS

_SCOPE = {
    'connection_id': 31,
    'maker_id': 7,
    'checker_id': 9,
    'request_fingerprint': 'a' * 64,
    'worker_identity': 'automation@fixture',
    'runtime_identity': 'container:fixture',
}


@pytest.fixture
def pair(monkeypatch):
    now = datetime.now(UTC)
    expiry = now + timedelta(minutes=5)
    common = {
        'principal_user_id': 7,
        'integration_instance_id': 42,
        'provider_namespace': '',
        'mount': 'ssh',
        'scope_level': 'automation_credential',
        'permission_key': CREDENTIAL_USE_PERMISSION,
    }
    policies = [
        SimpleNamespace(id='local', current_revision=2, **common),
        SimpleNamespace(id='remote', current_revision=1, **common),
    ]
    target = {
        'ansible_connection_id': 31,
        'assignment_id': 1,
        'host_id': _TARGETS[0].asset_id,
        'host_revision': 'a' * 64,
        'reference_fingerprint': 'b' * 64,
        'secret_identity_id': 'identity',
        'secret_representation_id': 51,
        'secret_version': 2,
        'profile_key': service.PROFILE_KEY,
    }
    targets = {
        'local': SimpleNamespace(
            **target,
            policy_id='local',
            source_revision=service.SOURCE_CANDIDATE_SHA,
            operation_key=service.READ_ONLY_FACTS_OPERATION,
        ),
        'remote': SimpleNamespace(
            **target,
            policy_id='remote',
            source_revision=service.REMOTE_CANDIDATE_SHA,
            operation_key=service.REMOTE_PLAYBOOK,
        ),
    }
    window = {'effective_from': now - timedelta(minutes=1), 'effective_until': expiry, 'requested_by_user_id': 8}
    revisions = {
        'local': SimpleNamespace(revision_number=2, lifecycle_status='active', **window),
        'remote': SimpleNamespace(
            revision_number=1,
            lifecycle_status='draft',
            approved_by_user_id=None,
            approved_at=None,
            credential_evidence_ref=None,
            **window,
        ),
    }
    proof = SimpleNamespace(expires_at=expiry)
    local = SimpleNamespace(policy_id='local', revision=2, evidence=proof, expires_at=expiry)
    remote = SimpleNamespace(
        policy_id='remote', revision=1, evidence=proof, expires_at=expiry, execution_authorized=False
    )
    access = SimpleNamespace(fingerprint='c' * 64, expires_at=expiry, execution_authorized=False)
    state = SimpleNamespace(
        now=now, policies=policies, targets=targets, revisions=revisions, local=local, remote=remote, access=access
    )
    monkeypatch.setattr(service, 'review_source_only_credential_grant', lambda **kwargs: state.local)
    monkeypatch.setattr(service, 'review_source_only_remote_credential_draft', lambda **kwargs: state.remote)
    monkeypatch.setattr(service, 'review_source_only_access_preparation', lambda **kwargs: state.access)
    monkeypatch.setattr(
        service, 'locked_credential_policy_history', lambda **kwargs: [(p, revisions.get(p.id)) for p in policies]
    )
    monkeypatch.setattr(
        service,
        'db',
        SimpleNamespace(
            session=SimpleNamespace(
                execute=lambda statement: SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: policies)),
                get=lambda model, identity, **kwargs: targets.get(identity),
            )
        ),
    )
    return state


def _member(pair, checker_id=9):
    return service._review_member(actor_id=7, checker_id=checker_id, connection_id=31, member=_TARGETS[0], now=pair.now)


def test_exact_remote_replacement_pair_is_nonmutating(pair):
    result = _member(pair)
    assert result is not None
    assert (result.local_policy_id, result.local_revision) == ('local', 2)
    assert (result.remote_policy_id, result.remote_revision) == ('remote', 1)
    assert pair.revisions['local'].lifecycle_status == 'active'
    assert pair.revisions['remote'].lifecycle_status == 'draft'


@pytest.mark.parametrize(
    'field,value',
    [
        ('secret_version', 3),
        ('secret_representation_id', 52),
        ('host_id', 'different'),
        ('reference_fingerprint', '9' * 64),
        ('source_revision', service.SOURCE_CANDIDATE_SHA),
        ('operation_key', service.READ_ONLY_FACTS_OPERATION),
    ],
)
def test_foreign_remote_selector_denied(pair, field, value):
    setattr(pair.targets['remote'], field, value)
    assert _member(pair) is None


@pytest.mark.parametrize('field,value', [('integration_instance_id', 43), ('mount', 'other')])
def test_foreign_provider_scope_denied(pair, field, value):
    setattr(pair.policies[1], field, value)
    assert _member(pair) is None


@pytest.mark.parametrize('checker_id', [7, 8])
def test_checker_must_differ_from_actor_and_remote_requester(pair, checker_id):
    assert _member(pair, checker_id=checker_id) is None


@pytest.mark.parametrize('status', ['active', 'revoked', 'withdrawn'])
def test_remote_revision_must_remain_draft(pair, status):
    pair.revisions['remote'].lifecycle_status = status
    assert _member(pair) is None


def test_future_overlapping_active_grant_denied(pair):
    pair.policies.append(SimpleNamespace(id='future', current_revision=1))
    pair.revisions['future'] = SimpleNamespace(
        revision_number=1,
        lifecycle_status='active',
        effective_from=pair.now + timedelta(seconds=10),
        effective_until=pair.now + timedelta(minutes=4),
    )
    assert _member(pair) is None


def test_latest_revision_mismatch_denied(pair):
    pair.revisions['remote'].revision_number = 2
    assert _member(pair) is None


@pytest.fixture
def transition(monkeypatch):
    expiry = datetime.now(UTC) + timedelta(seconds=30)
    state = SimpleNamespace(
        preparation=SimpleNamespace(targets=_TARGETS, fingerprint='d' * 64, expires_at=expiry),
        permitted=True,
        members={
            target.alias: service._ReplacementMember(
                target.asset_id, i, f'local-{i}', 2, f'remote-{i}', 1, str(i) * 64, expiry
            )
            for i, target in enumerate(_TARGETS, 1)
        },
    )
    monkeypatch.setattr(service, 'resolve_current_runtime_preparation', lambda **kwargs: state.preparation)
    monkeypatch.setattr(service, 'lock_explicit_permissions', lambda *args: state.permitted)
    monkeypatch.setattr(service, '_review_member', lambda **kwargs: state.members.get(kwargs['member'].alias))
    return state


def test_complete_three_host_review(transition):
    result = service.review_remote_credential_transition(**_SCOPE)
    assert result is not None
    assert len(result.members) == 3
    assert result.preparation_fingerprint == transition.preparation.fingerprint
    assert result.expires_at == transition.preparation.expires_at
    assert result.execution_authorized is False
    assert result.mutation_authorized is False


def test_missing_member_or_checker_permission_denied(transition):
    transition.permitted = False
    assert service.review_remote_credential_transition(**_SCOPE) is None
    transition.permitted = True
    del transition.members[_TARGETS[0].alias]
    assert service.review_remote_credential_transition(**_SCOPE) is None


def test_duplicate_policy_denied(transition):
    first, second = _TARGETS[:2]
    transition.members[second.alias] = replace(
        transition.members[second.alias], local_policy_id=transition.members[first.alias].local_policy_id
    )
    assert service.review_remote_credential_transition(**_SCOPE) is None


def test_changed_preparation_denied(transition, monkeypatch):
    changed = SimpleNamespace(**vars(transition.preparation))
    changed.fingerprint = 'e' * 64
    replies = iter((transition.preparation, changed))
    monkeypatch.setattr(service, 'resolve_current_runtime_preparation', lambda **kwargs: next(replies))
    assert service.review_remote_credential_transition(**_SCOPE) is None


def test_changed_member_denied(transition, monkeypatch):
    calls = []

    def read(**kwargs):
        member = transition.members[kwargs['member'].alias]
        calls.append(member)
        return replace(member, remote_revision=2) if len(calls) > 3 else member

    monkeypatch.setattr(service, '_review_member', read)
    assert service.review_remote_credential_transition(**_SCOPE) is None
