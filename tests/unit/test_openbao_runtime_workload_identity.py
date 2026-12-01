"""Synthetic independent JWT identity regressions; no live OpenBao."""

import base64
import json
from unittest.mock import Mock

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.openbao import runtime_workload_identity as identity

CLUSTER = '12345678-1234-4234-9234-123456789abc'


@pytest.fixture
def signing_key(monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    monkeypatch.setattr(identity, '_read_signing_key', Mock(return_value=key))
    return key


def _decode(value):
    return base64.urlsafe_b64decode(value + '=' * (-len(value) % 4))


def test_exact_independent_mount_and_finite_assertion(signing_key):
    report = identity.candidate_workload_enrollment(authority='report', cluster_id=CLUSTER)
    archive = identity.candidate_workload_enrollment(authority='archive', cluster_id=CLUSTER)
    assert report.mount != archive.mount
    assert report.role_config['token_policies'] != archive.role_config['token_policies']
    assert report.role_config['token_type'] == 'batch'
    assert report.role_config['token_ttl'] == 300
    assert 'PRIVATE KEY' not in repr(report)
    assertion = identity._assertion(authority='report', cluster_id=CLUSTER, key=signing_key)
    header, claims, signature = assertion.split('.')
    signing_key.public_key().verify(
        _decode(signature), f'{header}.{claims}'.encode(), padding.PKCS1v15(), hashes.SHA256(),
    )
    decoded = json.loads(_decode(claims))
    assert decoded['exp'] - decoded['iat'] == 60
    assert decoded['sub'] == report.role_config['bound_subject']
    assert decoded['aud'] in report.role_config['bound_audiences']
    assert decoded['kaori_authority'] == 'report'


def test_reauthentication_does_not_require_prior_token(signing_key, monkeypatch):
    transport = Mock()
    transport._request.side_effect = [
        (200, {'auth': {'policies': [identity._POLICIES['report']], 'renewable': False,
                        'lease_duration': 300, 'client_token': 'synthetic-first'}}),
        (200, {'auth': {'policies': [identity._POLICIES['report']], 'renewable': False,
                        'lease_duration': 300, 'client_token': 'synthetic-second'}}),
    ]
    monkeypatch.setenv('INTEGRATION_OPENBAO_CA_BUNDLE', '/synthetic/ca')
    monkeypatch.setattr(identity, 'KV2HTTPTransport', Mock(return_value=transport))
    monkeypatch.setattr(identity, '_require_current_cluster', Mock())
    monkeypatch.setattr(identity, '_inspect_issuer_token', Mock())
    assert identity.acquire_operator_token(authority='report', cluster_id=CLUSTER) == 'synthetic-first'
    assert identity.acquire_operator_token(authority='report', cluster_id=CLUSTER) == 'synthetic-second'
    first, second = transport._request.call_args_list
    assert first.args[0] == second.args[0] == '/v1/auth/kaori-runtime-report-jwt/login'
    assert first.kwargs['payload']['jwt'] != second.kwargs['payload']['jwt']
    assert 'token' not in first.kwargs and 'token' not in second.kwargs


@pytest.mark.parametrize('patch', [
    {'policies': ['root']}, {'renewable': True}, {'lease_duration': 301},
])
def test_wrong_native_token_rejected(signing_key, monkeypatch, patch):
    transport = Mock()
    auth = {'policies': [identity._POLICIES['report']], 'renewable': False,
            'lease_duration': 300, 'client_token': 'synthetic-private'}
    transport._request.return_value = (200, {'auth': {**auth, **patch}})
    monkeypatch.setenv('INTEGRATION_OPENBAO_CA_BUNDLE', '/synthetic/ca')
    monkeypatch.setattr(identity, 'KV2HTTPTransport', Mock(return_value=transport))
    monkeypatch.setattr(identity, '_require_current_cluster', Mock())
    with pytest.raises(SecretProviderError, match='workload authentication is unqualified') as exc:
        identity.acquire_operator_token(authority='report', cluster_id=CLUSTER)
    assert 'synthetic-private' not in str(exc.value)


def test_unknown_authority_denied(signing_key):
    with pytest.raises(SecretProviderError):
        identity.candidate_workload_enrollment(authority='arbitrary', cluster_id=CLUSTER)


def test_registration_runtime_identity_is_not_an_issuer(signing_key, monkeypatch):
    from cryptography.hazmat.primitives import serialization

    enrolled = identity.registration_workload_enrollment(cluster_id=CLUSTER, key=signing_key)
    assert enrolled.mount == 'kaori-runtime-registration-reader-jwt'
    assert enrolled.role == 'runtime'
    assert enrolled.role_config['token_policies'] == ['kaori-registration']
    assert enrolled.role_config['token_type'] == 'batch'
    assert enrolled.role_config['token_no_default_policy'] is True
    assert enrolled.mount != identity.candidate_workload_enrollment(
        authority='registration', cluster_id=CLUSTER,
    ).mount
    transport = Mock(endpoint='https://secret-store:8200')
    transport._request.side_effect = [
        (200, {'auth': {'policies': ['kaori-registration'], 'renewable': False,
                        'lease_duration': 300, 'client_token': 'synthetic-first'}}),
        (200, {'auth': {'policies': ['kaori-registration'], 'renewable': False,
                        'lease_duration': 300, 'client_token': 'synthetic-second'}}),
    ]
    monkeypatch.setenv('INTEGRATION_OPENBAO_CA_BUNDLE', '/synthetic/ca')
    monkeypatch.setattr(identity, '_require_current_cluster', Mock())
    pem = signing_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ).decode('ascii')
    assert identity.acquire_registration_token(transport, cluster_id=CLUSTER, signing_key=pem) == 'synthetic-first'
    assert identity.acquire_registration_token(transport, cluster_id=CLUSTER, signing_key=pem) == 'synthetic-second'
    first, second = transport._request.call_args_list
    assert first.kwargs['payload']['jwt'] != second.kwargs['payload']['jwt']
    assert first.args[0] == '/v1/auth/' + enrolled.mount + '/login'
    assert 'token' not in first.kwargs and 'token' not in second.kwargs
    with pytest.raises(SecretProviderError):
        identity.acquire_operator_token(authority='registration-reader', cluster_id=CLUSTER)


def test_optional_reader_enrollment_is_exact_and_independent(signing_key):
    second = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    report = identity.reader_workload_enrollment(scope='report', cluster_id=CLUSTER, public_key=signing_key.public_key())
    report_worker = identity.reader_workload_enrollment(scope='report', cluster_id=CLUSTER, public_key=second.public_key())
    archive = identity.reader_workload_enrollment(scope='archive', cluster_id=CLUSTER, public_key=second.public_key())
    ldap = identity.reader_workload_enrollment(scope='ldap-1', cluster_id=CLUSTER, public_key=second.public_key())
    assert len({report.mount, report_worker.mount, archive.mount, ldap.mount}) == 4
    assert report.role_config['token_policies'] == ['kaori-report-storage-read']
    assert archive.role_config['token_policies'] == ['kaori-archive-storage-read']
    assert ldap.role_config['token_policies'] == ['kaori-identity-ldap-1-read']
    assert report.role == identity.reader_role('report')
    assert 'PRIVATE KEY' not in repr(report)
    assert report.role_config['token_ttl'] == 300
    with pytest.raises(SecretProviderError):
        identity.reader_contract('arbitrary')
    with pytest.raises(SecretProviderError):
        identity.acquire_operator_token(authority=report.mount.removeprefix('kaori-runtime-').removesuffix('-jwt'), cluster_id=CLUSTER)


def test_report_publisher_is_not_a_runtime_reader(signing_key):
    enrollment = identity.report_publisher_enrollment(cluster_id=CLUSTER, public_key=signing_key.public_key())
    assert enrollment.role_config['token_policies'] == [identity.REPORT_PUBLISHER_POLICY]
    assert enrollment.role_config['token_type'] == 'service'
    assert enrollment.role_config['token_explicit_max_ttl'] == 300
    assert enrollment.mount != identity.reader_workload_enrollment(
        scope='report', cluster_id=CLUSTER, public_key=signing_key.public_key(),
    ).mount


def test_ldap_publisher_is_bound_to_exact_instance(signing_key):
    first = identity.storage_publisher_enrollment(scope='ldap-17', cluster_id=CLUSTER, public_key=signing_key.public_key())
    second = identity.storage_publisher_enrollment(scope='ldap-18', cluster_id=CLUSTER, public_key=signing_key.public_key())
    assert first.mount != second.mount
    assert first.role_config['token_policies'] == ['kaori-identity-ldap-17-publish-jwt']
    assert first.role_config['token_explicit_max_ttl'] == 300
    assert identity.reader_contract('ldap-17')[1] == 'kaori-config/data/identity-providers/ldap/17'
    with pytest.raises(SecretProviderError):
        identity.publisher_policy('ldap-0')
