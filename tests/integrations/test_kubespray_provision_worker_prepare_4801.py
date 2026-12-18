"""Verify that private apply preparation cannot bypass source or claim evidence."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.infrastructure_automation.kubernetes import provision_worker_prepare as service
from app.infrastructure_automation.kubernetes.provision_launch_coordinator import CommittedProvisionEvidence


@pytest.fixture
def candidate(tmp_path):
    return dict(
        run_public_id='fixture-run',
        task_id='fixture-delivery',
        worker_fingerprint='a' * 64,
        profile=b'pinned-profile',
        snapshot=tmp_path,
        operations_revision='pinned-revision',
    )


def test_unqualified_source_cannot_consume_a_claim(candidate, monkeypatch):
    monkeypatch.setattr(service, 'review_provision_source', lambda **kwargs: None)
    monkeypatch.setattr(service, '_commit_current_provision_launch', lambda **kwargs: pytest.fail('claim consumed'))
    assert service.prepare_provision_worker(**candidate) is None


def test_committed_claim_is_rechecked_before_handoff_and_later_cancel(candidate, monkeypatch):
    events = []
    source = object()
    claim = SimpleNamespace(
        binding=SimpleNamespace(
            run_public_id=candidate['run_public_id'],
            worker_fingerprint=candidate['worker_fingerprint'],
            apply_source_fingerprint='b' * 64,
        ),
        grant=SimpleNamespace(grant=SimpleNamespace(expires_at=datetime.now(UTC) + timedelta(minutes=2))),
        claim=object(),
        execution_authorized=False,
    )
    evidence = CommittedProvisionEvidence(claim.claim, claim.binding, claim.grant)
    monkeypatch.setattr(service, 'review_provision_source', lambda **kwargs: events.append('source') or source)
    monkeypatch.setattr(service, 'provision_source_fingerprint', lambda value: 'b' * 64 if value is source else None)
    monkeypatch.setattr(
        service, '_commit_current_provision_launch', lambda **kwargs: events.append('commit') or evidence
    )
    monkeypatch.setattr(service, '_recheck_current_provision_plan', lambda **kwargs: True)
    states = iter((True, False))
    monkeypatch.setattr(
        service, '_observe_committed_provision_claim', lambda **kwargs: events.append('readback') or next(states)
    )
    prepared = service.prepare_provision_worker(**candidate)
    assert prepared is not None
    assert prepared.snapshot == candidate['snapshot']
    assert prepared.evidence is evidence
    assert prepared.credentials_authorized is False
    assert prepared.execution_authorized is False
    assert events == ['source', 'commit', 'source', 'readback']
    assert prepared.cancel() is True
    assert prepared.cancel() is True
    assert events.count('readback') == 2

    sources = iter((source, None))
    monkeypatch.setattr(service, 'review_provision_source', lambda **kwargs: next(sources))
    monkeypatch.setattr(service, '_observe_committed_provision_claim', lambda **kwargs: pytest.fail('source changed'))
    assert service.prepare_provision_worker(**candidate) is None


def test_worker_cancels_when_plan_no_longer_matches_committed_claim(candidate, monkeypatch):
    source = object()
    binding = SimpleNamespace(
        run_public_id=candidate['run_public_id'],
        worker_fingerprint=candidate['worker_fingerprint'],
        apply_source_fingerprint='b' * 64,
    )
    grant = SimpleNamespace(grant=SimpleNamespace(expires_at=datetime.now(UTC) + timedelta(minutes=2)))
    evidence = CommittedProvisionEvidence(object(), binding, grant)
    monkeypatch.setattr(service, 'review_provision_source', lambda **kwargs: source)
    monkeypatch.setattr(service, 'provision_source_fingerprint', lambda value: 'b' * 64)
    monkeypatch.setattr(service, '_commit_current_provision_launch', lambda **kwargs: evidence)
    monkeypatch.setattr(service, '_observe_committed_provision_claim', lambda **kwargs: True)
    current = iter((True, False))
    checks = []

    def recheck(**kwargs):
        checks.append(kwargs)
        return next(current)

    monkeypatch.setattr(service, '_recheck_current_provision_plan', recheck, raising=False)
    prepared = service.prepare_provision_worker(**candidate)
    assert prepared is not None
    assert len(checks) == 1, 'committed receipt alone must not qualify the Plan'
    assert prepared.cancel() is True
    assert prepared.cancel() is True
    assert len(checks) == 2
