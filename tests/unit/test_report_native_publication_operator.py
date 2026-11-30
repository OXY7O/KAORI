"""Synthetic independent operator boundaries; no native provider writes."""
from unittest.mock import Mock

import pytest

from app.reports.storage import native_publication as publication
from app.integrations.secrets_management.secrets_pki.providers.report_s3_credential_material import SCHEMA
from scripts import report_native_publication as operator

CLUSTER = '12345678-1234-1234-1234-123456789abc'
PAIR = {'schema': SCHEMA, 'access_key_id': 'synthetic-access', 'secret_access_key': 'synthetic-secret'}


@pytest.fixture
def client(monkeypatch):
    transport = Mock()
    transport.endpoint = operator.bootstrap.ENDPOINT
    transport.namespace = ''
    monkeypatch.setattr(operator, '_require_current_cluster', Mock())
    monkeypatch.setattr(operator.bootstrap, '_data', Mock(side_effect=lambda *_args: (
        {'policies': ['root']} if _args[-1].endswith('lookup-self') else
        {'policy': operator.bootstrap.POLICIES[operator.PUBLISH_POLICY]})))
    monkeypatch.setattr(operator.bootstrap, '_write', Mock())
    monkeypatch.setattr(operator, 'publish_first_report_material',
                        Mock(return_value=publication.ReportPublicationEvidence(CLUSTER, 1)))
    transport._request.side_effect = [(200, {'auth': {'client_token': 'writer', 'accessor': 'accessor'}}), (400, {})]
    return transport


def publish(client):
    return operator.publish_as_operator(client, root='synthetic-root', cluster_id=CLUSTER, payload=PAIR)


def test_scoped_issuance_and_retirement(client):
    assert publish(client).version == 1
    assert client._request.call_args_list[0].kwargs['payload']['policies'] == [operator.PUBLISH_POLICY]
    assert operator.publish_first_report_material.call_args.kwargs['token'] == 'writer'
    operator.bootstrap._write.assert_called_once_with(client, 'synthetic-root',
        '/v1/auth/token/revoke-accessor', {'accessor': 'accessor'})


def test_policy_mismatch_prevents_issuance(client):
    operator.bootstrap._data.side_effect = [{'policies': ['root']}, {'policy': 'unexpected'}]
    with pytest.raises(publication.ReportPublicationRejected):
        publish(client)
    client._request.assert_not_called()


def test_retirement_after_uncertain_material_write(client):
    operator.publish_first_report_material.side_effect = publication.ReportPublicationUncertain('uncertain')
    with pytest.raises(publication.ReportPublicationUncertain):
        publish(client)
    operator.bootstrap._write.assert_called_once()


def test_retirement_failure_never_returns_success(client):
    operator.bootstrap._write.side_effect = RuntimeError('synthetic-root')
    with pytest.raises(publication.ReportPublicationUncertain, match='retirement not confirmed'):
        publish(client)
