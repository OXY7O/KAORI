"""Synthetic receipt and native retirement regressions; no real provider."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.integrations.secrets_management.secrets_pki.providers.openbao import runtime_registration_retirement as retirement
from app.integrations.secrets_management.secrets_pki.providers.openbao import runtime_workload_identity as identity
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import RuntimeExpiryObservation
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry_collector import CurrentDelivery

CLUSTER = '12345678-1234-4234-9234-123456789abc'
OLD = 'a' * 64
NEW = 'b' * 64


@pytest.fixture
def candidate(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    pending = tmp_path / 'registration.pending'
    pending.mkdir(mode=0o700)

    def write(path, data):
        path.write_text(json.dumps(data, sort_keys=True, separators=(',', ':')) + '\n')
        path.chmod(0o600)

    write(tmp_path / 'registration.active.json', retirement._receipt(CLUSTER, 12, OLD, 'old-accessor'))
    write(pending / 'intent.json', {
        'scope': 'registration', 'cluster_id': CLUSTER, 'provider_id': 12,
        'prior_ref': OLD, 'prior_accessor': 'old-accessor', 'successor_ref': NEW,
    })
    write(pending / 'issued.json', {'delivery_ref': NEW, 'accessor': 'new-accessor'})
    write(pending / 'commit-intent.json', {'delivery_ref': NEW, 'expires_at': 'synthetic'})
    now = datetime.now(UTC)
    monkeypatch.setattr(retirement, 'internal_provider_enabled', lambda: True)
    monkeypatch.setattr(retirement, 'db', Mock())
    monkeypatch.setattr(identity, 'acquire_operator_token', Mock(return_value='synthetic-token'))
    monkeypatch.setattr(retirement, 'read_registration_delivery', Mock(
        return_value=CurrentDelivery(NEW, 'current-private', 'new-accessor'),
    ))
    monkeypatch.setattr(retirement, 'observe_runtime_expiry', Mock(return_value=RuntimeExpiryObservation(
        'registration', CLUSTER, NEW, now, now + timedelta(hours=23),
    )))
    monkeypatch.setattr(retirement, '_registered', Mock(
        return_value=SimpleNamespace(integration_instance_id=12, secret_id='current-private'),
    ))
    monkeypatch.setattr(retirement, 'connection_values', Mock())
    monkeypatch.setattr(retirement, '_verify_registration_policy', Mock())
    monkeypatch.setattr(retirement, 'verify_connection', Mock())
    monkeypatch.setattr(retirement, '_native_role', Mock())
    transport = Mock()
    keys = {'old-accessor', 'new-accessor'}

    def request(path, **kwargs):
        if path.endswith('/lookup'):
            return 200, {'data': {'secret_id_accessor': 'new-accessor',
                                  'metadata': {'kaori_consumer': 'registration', 'kaori_delivery_ref': NEW}}}
        if kwargs.get('method') == 'LIST':
            return 200, {'data': {'keys': sorted(keys)}}
        assert path.endswith('/destroy')
        assert kwargs['payload'] == {'secret_id_accessor': 'old-accessor'}
        assert json.loads((tmp_path / 'registration.active.json').read_text())['delivery_ref'] == NEW
        keys.remove('old-accessor')
        return 204, {}

    transport._request.side_effect = request
    monkeypatch.setattr(retirement, 'KV2HTTPTransport', Mock(return_value=transport))
    return tmp_path, pending, transport, write, keys


def run(candidate):
    return retirement.finalize_registration_rotation(root=candidate[0], cluster_id=CLUSTER, provider_id=12)


def test_publish_retire_wait_and_archive_without_second_destroy(candidate):
    root, pending, transport, write, _ = candidate
    assert run(candidate) == 'residual_wait'
    assert pending.exists()
    confirmed = json.loads((pending / 'retirement-confirmed.json').read_text())
    confirmed['confirmed_at'] = (datetime.now(UTC) - timedelta(minutes=16)).isoformat()
    write(pending / 'retirement-confirmed.json', confirmed)
    assert run(candidate) == 'completed'
    assert not pending.exists()
    assert (root / ('registration.completed-' + NEW)).is_dir()
    assert sum(call.args[0].endswith('/destroy') for call in transport._request.call_args_list) == 1


def test_no_destroy_if_current_evidence_denied(candidate):
    retirement.observe_runtime_expiry.side_effect = ValueError('private error')
    with pytest.raises(ValueError, match='preserve private receipts'):
        run(candidate)
    candidate[2]._request.assert_not_called()


def test_ambiguous_destroy_visible_not_replayed(candidate):
    _, pending, transport, write, _ = candidate
    write(pending / 'retirement-requested.json', {'delivery_ref': NEW, 'prior_ref': OLD})
    with pytest.raises(ValueError, match='preserve private receipts'):
        run(candidate)
    assert not any(call.args[0].endswith('/destroy') for call in transport._request.call_args_list)


def test_retirement_acl_cannot_issue():
    _, policy = retirement.candidate_retirement_policy()
    assert 'secret-id-accessor/destroy' in policy
    assert 'capabilities = ["list"]' in policy
    assert '*' not in policy and 'sys/policies' not in policy
