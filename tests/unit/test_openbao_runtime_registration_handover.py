"""Registration handover boundaries; synthetic DB and provider only."""

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest

from app.integrations.secrets_management.secrets_pki.providers.openbao import runtime_registration_handover as handover
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import RuntimeExpiryObservation
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry_collector import CurrentDelivery
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_successor_custody import IssuedDelivery
from app.integrations.secrets_management.secrets_pki.providers.openbao.service import OpenBaoConnectionInput

CLUSTER = '12345678-1234-4234-9234-123456789abc'
REF = 'a' * 64


@pytest.fixture
def candidate(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    active = tmp_path / 'registration.active.json'
    active.write_text(json.dumps({'cluster_id': CLUSTER, 'provider_id': 12, 'delivery_ref': REF, 'accessor': 'old-accessor'}, sort_keys=True, separators=(',', ':')) + '\n')
    active.chmod(0o600)
    now = datetime.now(UTC)
    row = Mock(integration_instance_id=12, secret_id='old-private')
    session = Mock()
    monkeypatch.setattr(handover, 'db', Mock(session=session))
    monkeypatch.setattr(handover, 'internal_provider_enabled', lambda: True)
    monkeypatch.setattr(handover, 'acquire_operator_token', Mock(return_value='synthetic-token'))
    monkeypatch.setattr(handover, '_registered', Mock(return_value=row))
    monkeypatch.setattr(handover, 'connection_values', Mock(return_value=OpenBaoConnectionInput(
        'Internal', 'internal', 'https://secret-store:8200', CLUSTER,
        'kaori-automation-approle', 'role', 'old-private',
    )))
    monkeypatch.setattr(handover, '_verify_registration_policy', Mock())
    monkeypatch.setattr(handover, 'verify_connection', Mock())
    monkeypatch.setattr(handover, 'stage_operational_activity', Mock())
    monkeypatch.setattr(handover, 'observe_runtime_expiry', Mock(return_value=RuntimeExpiryObservation(
        'registration', CLUSTER, REF, now, now + timedelta(hours=6, minutes=30),
    )))

    def read(**kwargs):
        return CurrentDelivery(kwargs['expected_ref'], row.secret_id, kwargs['accessor'])

    monkeypatch.setattr(handover, 'read_registration_delivery', read)
    issuer = Mock()

    def issue(consumer, ref):
        assert consumer == 'registration'
        assert json.loads((tmp_path / 'registration.pending' / 'intent.json').read_text())['successor_ref'] == ref
        return IssuedDelivery('new-private', 'new-accessor')

    def verify(consumer, ref, delivery):
        observed = datetime.now(UTC)
        return RuntimeExpiryObservation('registration', CLUSTER, ref, observed, observed + timedelta(hours=24))

    issuer.issue.side_effect = issue
    issuer.verify.side_effect = verify
    monkeypatch.setattr(handover, 'NativeRuntimeIssuer', Mock(return_value=issuer))
    args = {
        'root': tmp_path, 'cluster_id': CLUSTER, 'provider_id': 12, 'prior_ref': REF,
        'prior_accessor': 'old-accessor', 'execution_budget': timedelta(hours=1),
    }
    return args, issuer, session, row


def test_handover_commits_same_identity_and_preserves_pending_receipt(candidate):
    args, issuer, session, row = candidate
    result = handover.rotate_workload_registration(**args)
    assert result.provider_id == 12
    assert row.secret_id == 'new-private'
    session.commit.assert_called_once()
    pending = args['root'] / 'registration.pending'
    assert json.loads((pending / 'committed.json').read_text())['delivery_ref'] == result.delivery_ref
    assert all('new-private' not in file.read_text() and 'old-private' not in file.read_text()
               for file in pending.iterdir())
    with pytest.raises(ValueError, match='reconcile pending custody'):
        handover.rotate_workload_registration(**args)
    issuer.issue.assert_called_once()


def test_ambiguous_commit_never_replays_issuance(candidate):
    args, issuer, session, _ = candidate
    session.commit.side_effect = RuntimeError('private commit error')
    for _ in range(2):
        with pytest.raises(ValueError, match='reconcile pending custody') as exc:
            handover.rotate_workload_registration(**args)
        assert 'private commit error' not in str(exc.value)
    assert (args['root'] / 'registration.pending' / 'commit-intent.json').exists()
    assert not (args['root'] / 'registration.pending' / 'committed.json').exists()
    issuer.issue.assert_called_once()


def test_not_due_has_no_issuance_or_commit(candidate):
    args, issuer, session, _ = candidate
    now = datetime.now(UTC)
    handover.observe_runtime_expiry.return_value = RuntimeExpiryObservation(
        'registration', CLUSTER, REF, now, now + timedelta(hours=12),
    )
    assert handover.rotate_workload_registration(**args) is None
    issuer.issue.assert_not_called()
    session.commit.assert_not_called()


def test_native_verification_failure_preserves_issued_receipt(candidate):
    args, issuer, session, row = candidate
    issuer.verify.side_effect = RuntimeError('private verification failure')
    with pytest.raises(ValueError, match='reconcile pending custody'):
        handover.rotate_workload_registration(**args)
    assert row.secret_id == 'old-private'
    session.commit.assert_not_called()
    assert (args['root'] / 'registration.pending' / 'issued.json').exists()


def test_lifetime_status_is_observation_only(candidate):
    args, issuer, session, _ = candidate
    now = datetime.now(UTC)
    handover.observe_runtime_expiry.return_value = RuntimeExpiryObservation(
        'registration', CLUSTER, REF, now, now + timedelta(hours=12),
    )
    assert handover.registration_lifetime_status(
        root=args['root'], cluster_id=CLUSTER, provider_id=12,
    ) == 'healthy'
    assert handover.acquire_operator_token.call_args.kwargs['authority'] == 'inspection'
    issuer.issue.assert_not_called()
    session.commit.assert_not_called()
    assert not (args['root'] / 'registration.pending').exists()


def test_lifetime_status_fences_pending(candidate):
    args, issuer, session, _ = candidate
    (args['root'] / 'registration.pending').mkdir(mode=0o700)
    assert handover.registration_lifetime_status(
        root=args['root'], cluster_id=CLUSTER, provider_id=12,
    ) == 'unknown'
    issuer.issue.assert_not_called()
    session.commit.assert_not_called()


def test_qualification_replacement_preserves_overlap(candidate, monkeypatch):
    args, issuer, session, _ = candidate
    now = datetime.now(UTC)
    handover.observe_runtime_expiry.return_value = RuntimeExpiryObservation(
        'registration', CLUSTER, REF, now, now + timedelta(hours=12),
    )
    monkeypatch.setenv('KAORI_REGISTRATION_WORKLOAD_CANDIDATE', 'true')
    monkeypatch.setenv('KAORI_DEV_SESSION_NAMESPACE', 'kaori-dev-fresh-fixture')
    result = handover.rotate_workload_registration(**args, qualification_rotate=True)
    assert result.provider_id == 12
    issuer.issue.assert_called_once()
    session.commit.assert_called_once()


@pytest.mark.parametrize('remaining_hours', [-1, 1])
def test_qualification_never_overrides_unsafe_prior(candidate, monkeypatch, remaining_hours):
    args, issuer, session, _ = candidate
    now = datetime.now(UTC)
    handover.observe_runtime_expiry.return_value = RuntimeExpiryObservation(
        'registration', CLUSTER, REF, now, now + timedelta(hours=remaining_hours),
    )
    monkeypatch.setenv('KAORI_REGISTRATION_WORKLOAD_CANDIDATE', 'true')
    monkeypatch.setenv('KAORI_DEV_SESSION_NAMESPACE', 'kaori-dev-fresh-fixture')
    with pytest.raises(ValueError, match='reconcile pending custody'):
        handover.rotate_workload_registration(**args, qualification_rotate=True)
    issuer.issue.assert_not_called()
    session.commit.assert_not_called()


def test_schedule_evidence_requires_completed_current_generation(candidate):
    args, _, _, _ = candidate
    root = args['root']
    assert not handover.registration_rotation_evidence(root=root, cluster_id=CLUSTER, provider_id=12)
    completed = root / ('registration.completed-' + REF)
    completed.mkdir(mode=0o700)
    for name, payload in (
        ('intent.json', {'scope': 'registration', 'cluster_id': CLUSTER, 'provider_id': 12,
                         'successor_ref': REF, 'prior_ref': 'b' * 64}),
        ('issued.json', {'delivery_ref': REF, 'accessor': 'old-accessor'}),
        ('retirement-confirmed.json', {'delivery_ref': REF, 'prior_ref': 'b' * 64,
                                       'confirmed_at': (datetime.now(UTC) - timedelta(minutes=16)).isoformat()}),
    ):
        path = completed / name
        path.write_text(json.dumps(payload, sort_keys=True, separators=(',', ':')) + '\n')
        path.chmod(0o600)
    assert handover.registration_rotation_evidence(root=root, cluster_id=CLUSTER, provider_id=12)
    (root / 'registration.pending').mkdir(mode=0o700)
    assert not handover.registration_rotation_evidence(root=root, cluster_id=CLUSTER, provider_id=12)
