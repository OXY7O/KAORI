"""Synthetic independent operator boundaries; no native provider writes."""

from unittest.mock import Mock

import pytest

from app.integrations.secrets_management.secrets_pki.providers.report_s3_credential_material import SCHEMA
from app.reports.storage import native_publication as publication
from scripts import report_native_publication as operator

CLUSTER = '12345678-1234-1234-1234-123456789abc'
PAIR = {'schema': SCHEMA, 'access_key_id': 'synthetic-access', 'secret_access_key': 'synthetic-secret'}


@pytest.fixture
def client(monkeypatch):
    transport = Mock()
    transport.endpoint = operator.bootstrap.ENDPOINT
    transport.namespace = ''
    monkeypatch.setattr(operator, '_require_current_cluster', Mock())
    monkeypatch.setattr(
        operator.bootstrap,
        '_data',
        Mock(
            side_effect=lambda *_args: (
                {'policies': ['root']}
                if _args[-1].endswith('lookup-self')
                else {'policy': operator.bootstrap.POLICIES[operator.PUBLISH_POLICY]}
            )
        ),
    )
    monkeypatch.setattr(operator.bootstrap, '_write', Mock())
    monkeypatch.setattr(
        operator, 'publish_first_report_material', Mock(return_value=publication.ReportPublicationEvidence(CLUSTER, 1))
    )
    transport._request.side_effect = [(200, {'auth': {'client_token': 'writer', 'accessor': 'accessor'}}), (400, {})]
    return transport


def publish(client):
    return operator.publish_as_operator(client, root='synthetic-root', cluster_id=CLUSTER, payload=PAIR)


def test_scoped_issuance_and_retirement(client):
    assert publish(client).version == 1
    assert client._request.call_args_list[0].kwargs['payload']['policies'] == [operator.PUBLISH_POLICY]
    assert operator.publish_first_report_material.call_args.kwargs['token'] == 'writer'
    operator.bootstrap._write.assert_called_once_with(
        client, 'synthetic-root', '/v1/auth/token/revoke-accessor', {'accessor': 'accessor'}
    )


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


def test_native_publication_uses_scoped_token_and_confirms_self_revocation(client, monkeypatch):
    acquire = Mock(return_value='native-writer')
    monkeypatch.setattr(operator, 'acquire_report_publisher_token', acquire)
    client._request.side_effect = [(403, {})]
    assert operator.publish_as_native_workload(client, cluster_id=CLUSTER, payload=PAIR).version == 1
    acquire.assert_called_once_with(client, cluster_id=CLUSTER)
    assert operator.publish_first_report_material.call_args.kwargs['policy'] == operator.REPORT_PUBLISHER_POLICY
    operator.bootstrap._write.assert_called_once_with(client, 'native-writer', '/v1/auth/token/revoke-self', {})
    assert client._request.call_args.args == ('/v1/auth/token/lookup-self',)


def test_native_publication_unconfirmed_retirement_blocks_success(client, monkeypatch):
    monkeypatch.setattr(operator, 'acquire_report_publisher_token', Mock(return_value='native-writer'))
    client._request.side_effect = [(200, {})]
    with pytest.raises(publication.ReportPublicationUncertain, match='retirement not confirmed'):
        operator.publish_as_native_workload(client, cluster_id=CLUSTER, payload=PAIR)


def test_archive_native_publication_never_uses_report_publisher(client, monkeypatch):
    from app.integrations.secrets_management.secrets_pki.providers.archive_s3_credential_material import (
        SCHEMA as ARCHIVE_SCHEMA,
    )

    archive = Mock(return_value='archive-writer')
    report = Mock(side_effect=AssertionError('cross-scope publisher'))
    monkeypatch.setattr(operator, 'acquire_archive_publisher_token', archive)
    monkeypatch.setattr(operator, 'acquire_report_publisher_token', report)
    client._request.side_effect = [(403, {})]
    assert (
        operator.publish_as_native_workload(
            client, cluster_id=CLUSTER, payload={**PAIR, 'schema': ARCHIVE_SCHEMA}, scope='archive'
        ).version
        == 1
    )
    archive.assert_called_once_with(client, cluster_id=CLUSTER)
    report.assert_not_called()
    assert operator.publish_first_report_material.call_args.kwargs['policy'] == operator.ARCHIVE_PUBLISHER_POLICY
    assert operator.publish_first_report_material.call_args.kwargs['scope'] == 'archive'
