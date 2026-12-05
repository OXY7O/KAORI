"""Synthetic native adapter tests; never execute real issuance."""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.openbao import runtime_native_successor as native
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import RuntimeExpiryObservation
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_successor_custody import IssuedDelivery

CLUSTER = '12345678-1234-4234-9234-123456789abc'
REF = 'a' * 64
CONSUMER = 'ldap-workspace'


@pytest.fixture
def adapter(monkeypatch):
    transport = Mock()
    monkeypatch.setattr(native, 'KV2HTTPTransport', Mock(return_value=transport))
    monkeypatch.setattr(native, 'inspect_issuer_candidate', Mock())
    monkeypatch.setattr(native, '_authority', Mock())
    monkeypatch.setattr(native, '_require_current_cluster', Mock())
    instance = native.NativeRuntimeIssuer(
        scope='ldap-1',
        cluster_id=CLUSTER,
        issuer_token='synthetic-issuer',
        inspection_token='synthetic-inspector',
    )
    return instance, transport


def test_single_exact_native_issue(adapter):
    instance, transport = adapter
    transport._request.return_value = (
        200,
        {
            'data': {
                'secret_id': 'synthetic-secret',
                'secret_id_accessor': 'synthetic-accessor',
            }
        },
    )
    delivered = instance.issue(CONSUMER, REF)
    assert delivered.accessor == 'synthetic-accessor'
    transport._request.assert_called_once()
    call = transport._request.call_args
    assert call.args[0].endswith('/role/kaori-identity-ldap-1/secret-id')
    assert call.kwargs['method'] == 'POST'
    assert REF in call.kwargs['payload']['metadata']
    assert 'synthetic-secret' not in repr(delivered)


def test_ambiguous_response_no_retry(adapter):
    instance, transport = adapter
    transport._request.side_effect = RuntimeError('private native response')
    with pytest.raises(SecretProviderError, match='reconcile pending custody') as exc:
        instance.issue(CONSUMER, REF)
    assert 'private native response' not in str(exc.value)
    transport._request.assert_called_once()


def test_wrong_consumer_never_issues(adapter):
    instance, transport = adapter
    with pytest.raises(SecretProviderError):
        instance.issue('report-worker', REF)
    transport._request.assert_not_called()


def test_accessor_metadata_mismatch_denied(adapter, monkeypatch):
    instance, transport = adapter
    observe = Mock()
    monkeypatch.setattr(native, 'observe_runtime_expiry', observe)
    transport._request.return_value = (
        200,
        {
            'data': {
                'secret_id_accessor': 'synthetic-accessor',
                'metadata': {'kaori_delivery_ref': 'wrong'},
            }
        },
    )
    with pytest.raises(SecretProviderError):
        instance.verify(CONSUMER, REF, IssuedDelivery('synthetic-secret', 'synthetic-accessor'))
    observe.assert_not_called()


def test_exact_metadata_and_independent_inspection(adapter, monkeypatch):
    instance, transport = adapter
    now = datetime.now(UTC)
    observation = RuntimeExpiryObservation('ldap-1', CLUSTER, REF, now, now + timedelta(hours=24))
    observe = Mock(return_value=observation)
    monkeypatch.setattr(native, 'observe_runtime_expiry', observe)
    transport._request.return_value = (
        200,
        {
            'data': {
                'secret_id_accessor': 'synthetic-accessor',
                'metadata': native._metadata(CONSUMER, REF),
            }
        },
    )
    assert instance.verify(CONSUMER, REF, IssuedDelivery('synthetic-secret', 'synthetic-accessor')) == observation
    assert observe.call_args.kwargs['token'] == 'synthetic-inspector'
    assert observe.call_args.kwargs['expected_accessor'] == 'synthetic-accessor'
