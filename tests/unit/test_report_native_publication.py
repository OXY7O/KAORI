"""Synthetic create-only publication boundary tests; no real provider I/O."""

from unittest.mock import Mock

import pytest

from app.integrations.secrets_management.secrets_pki.providers.report_s3_credential_material import (
    SCHEMA,
    qualify_report_s3_credential_payload,
)
from app.reports.storage import native_publication as publication

CLUSTER = '12345678-1234-1234-1234-123456789abc'
PAIR = {'schema': SCHEMA, 'access_key_id': 'synthetic-access', 'secret_access_key': 'synthetic-secret'}


@pytest.fixture
def transport(monkeypatch):
    client = Mock()
    client.namespace = ''
    monkeypatch.setattr(publication, '_require_current_cluster', Mock())
    monkeypatch.setattr(publication, 'runtime_token', Mock())
    monkeypatch.setattr(
        publication, 'read_exact_material', Mock(return_value=qualify_report_s3_credential_payload(PAIR))
    )
    client._request.side_effect = [(404, {}), (200, {'data': {'version': 1}})]
    return client


def publish(client):
    return publication.publish_first_report_material(client, token='synthetic-token', cluster_id=CLUSTER, payload=PAIR)


def test_publish_is_cas_zero_and_returns_metadata_only(transport):
    result = publish(transport)
    assert result == publication.ReportPublicationEvidence(cluster_id=CLUSTER, version=1)
    assert transport._request.call_count == 2
    args, kwargs = transport._request.call_args
    assert args == ('/v1/' + publication.DATA_PATH,)
    assert kwargs['method'] == 'POST'
    assert kwargs['payload']['options'] == {'cas': 0}
    assert 'synthetic' not in repr(result)
    assert publication.runtime_token.call_count == 3
    assert publication.read_exact_material.call_count == 1


@pytest.mark.parametrize(
    'status,body', [(200, {'data': {'current_version': 1}}), (403, {}), (500, {}), (404, {'data': {}})]
)
def test_existing_or_unqualified_metadata_is_not_written(transport, status, body):
    transport._request.side_effect = [(status, body)]
    with pytest.raises(publication.ReportPublicationRejected):
        publish(transport)
    assert transport._request.call_count == 1
    assert publication.read_exact_material.call_count == 0


def test_wrong_token_or_cluster_prevents_write(transport):
    publication.runtime_token.side_effect = ValueError('synthetic-token')
    with pytest.raises(publication.ReportPublicationRejected) as error:
        publish(transport)
    assert 'synthetic' not in str(error.value)
    transport._request.assert_not_called()


def test_invalid_pair_prevents_all_requests(transport):
    with pytest.raises(publication.ReportPublicationRejected):
        publication.publish_first_report_material(
            transport,
            token='synthetic-token',
            cluster_id=CLUSTER,
            payload={'schema': SCHEMA},
        )
    transport._request.assert_not_called()


@pytest.mark.parametrize('response', [(400, {}), (200, {'data': {'version': 2}}), (200, {'data': {'version': True}})])
def test_write_attempt_is_not_retried(transport, response):
    transport._request.side_effect = [(404, {}), response]
    with pytest.raises(publication.ReportPublicationUncertain):
        publish(transport)
    assert transport._request.call_count == 2


def test_failed_readback_never_activates_or_retries(transport):
    publication.read_exact_material.side_effect = ValueError('synthetic-secret')
    with pytest.raises(publication.ReportPublicationUncertain) as error:
        publish(transport)
    assert 'synthetic' not in str(error.value)
    assert transport._request.call_count == 2


def test_ldap_publication_reuses_cas_boundary_with_exact_identity_scope(transport, monkeypatch):
    from dataclasses import asdict

    from app.access.authentication.identity_provider.credential_material import (
        IdentityCredentialScope,
        qualify_identity_service_credential,
    )

    scope = IdentityCredentialScope(17, 'synthetic', 'ldap', 3, 'ldaps:ldaps://ldap.invalid', 'cn=bind')
    payload = {**asdict(scope), 'schema': scope.schema, 'secret': 'synthetic'}
    monkeypatch.setattr(publication, 'publisher_token', Mock())
    publication.read_exact_material.return_value = qualify_identity_service_credential(payload, scope=scope)
    result = publication.publish_first_report_material(
        transport,
        token='synthetic',
        cluster_id=CLUSTER,
        payload=payload,
        scope='ldap-17',
        identity_scope=scope,
        policy='kaori-identity-ldap-17-publish-jwt',
    )
    assert result.version == 1
    assert transport._request.call_args.args == ('/v1/' + scope.data_path,)
    assert transport._request.call_args.kwargs['payload']['options'] == {'cas': 0}
    assert publication.publisher_token.call_count == 3
