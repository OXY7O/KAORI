"""Metadata-only native expiry observation and fail-closed classification (#5604)."""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.openbao import runtime_expiry as expiry

CLUSTER = '12345678-1234-4234-9234-123456789abc'
REF = 'a' * 64


@pytest.mark.parametrize(
    ('remaining', 'state'),
    [(0, 'expired'), (-1, 'expired'), (1, 'rotation_due'), (21600, 'rotation_due'), (21601, 'healthy')],
)
def test_exact_boundaries(remaining, state):
    now = datetime(2026, 11, 30, tzinfo=UTC)
    observation = expiry.RuntimeExpiryObservation('report', CLUSTER, REF, now, now + timedelta(seconds=remaining))
    assert (
        expiry.expiry_state(
            observation,
            scope='report',
            cluster_id=CLUSTER,
            delivery_ref=REF,
            now=now,
        )
        == state
    )


def test_unknown_for_missing_stale_future_or_mismatched_delivery():
    now = datetime(2026, 11, 30, tzinfo=UTC)
    for observation in (
        None,
        expiry.RuntimeExpiryObservation('archive', CLUSTER, REF, now, now + timedelta(hours=1)),
        expiry.RuntimeExpiryObservation('report', CLUSTER, 'b' * 64, now, now + timedelta(hours=1)),
        expiry.RuntimeExpiryObservation('report', 'other', REF, now, now + timedelta(hours=1)),
        expiry.RuntimeExpiryObservation('report', CLUSTER, REF, now - timedelta(seconds=61), now + timedelta(hours=1)),
        expiry.RuntimeExpiryObservation('report', CLUSTER, REF, now + timedelta(seconds=1), now + timedelta(hours=1)),
        expiry.RuntimeExpiryObservation('report', CLUSTER, REF, now, now + timedelta(hours=25)),
    ):
        assert (
            expiry.expiry_state(
                observation,
                scope='report',
                cluster_id=CLUSTER,
                delivery_ref=REF,
                now=now,
            )
            == 'unknown'
        )


@pytest.fixture
def native(monkeypatch):
    now = datetime.now(UTC)
    created = now - timedelta(hours=1)
    authority = {
        'policies': ['kaori-runtime-expiry-check'],
        'identity_policies': [],
        'renewable': False,
        'ttl': 600,
    }
    data = {
        'secret_id_ttl': 86400,
        'secret_id_num_uses': 0,
        'creation_time': created.isoformat(),
        'expiration_time': (created + timedelta(hours=24)).isoformat(),
        'secret_id_accessor': 'never-return-this-accessor',
    }
    transport = Mock()

    def request(path, **kwargs):
        if path == '/v1/auth/token/lookup-self':
            return 200, {'data': authority}
        return 200, {'data': data}

    transport._request.side_effect = request
    monkeypatch.setenv('INTEGRATION_OPENBAO_CA_BUNDLE', '/synthetic/ca.crt')
    monkeypatch.setattr(expiry, 'KV2HTTPTransport', Mock(return_value=transport))
    monkeypatch.setattr(expiry, '_require_current_cluster', Mock())
    return transport, authority, data


def observe(scope='report'):
    return expiry.observe_runtime_expiry(
        scope=scope,
        cluster_id=CLUSTER,
        delivery_ref=REF,
        secret_id='synthetic-secret',
        token='synthetic-inspector',
    )


@pytest.mark.parametrize(
    ('scope', 'role'),
    [
        ('report', 'kaori-report-approle/role/kaori-report-runtime'),
        ('archive', 'kaori-archive-approle/role/kaori-archive-runtime'),
        ('ldap-1', 'kaori-identity-approle/role/kaori-identity-ldap-1'),
    ],
)
def test_native_lookup_exact_role_and_no_material_in_observation(native, scope, role):
    transport, _, _ = native
    observation = observe(scope)
    transport._request.assert_any_call(
        '/v1/auth/' + role + '/secret-id/lookup',
        method='POST',
        token='synthetic-inspector',
        payload={'secret_id': 'synthetic-secret'},
    )
    assert expiry._require_current_cluster.call_count == 2
    assert observation.scope == scope
    assert not hasattr(observation, 'secret_id')
    assert not hasattr(observation, 'secret_id_accessor')
    assert not hasattr(observation, 'token')


@pytest.mark.parametrize(
    ('field', 'value'),
    [
        ('policies', ['root']),
        ('policies', ['kaori-runtime-expiry-check', 'default']),
        ('identity_policies', ['extra']),
        ('ttl', 901),
        ('ttl', 0),
        ('renewable', True),
    ],
)
def test_unqualified_authority_stops_before_lookup(native, field, value):
    transport, authority, _ = native
    authority[field] = value
    with pytest.raises(SecretProviderError):
        observe()
    assert transport._request.call_count == 1


@pytest.mark.parametrize(
    ('field', 'value'),
    [
        ('secret_id_ttl', 0),
        ('secret_id_ttl', True),
        ('secret_id_num_uses', 1),
        ('expiration_time', 'invalid'),
        ('expiration_time', '0001-01-01T00:00:00Z'),
        ('creation_time', '2099-01-01T00:00:00Z'),
    ],
)
def test_invalid_native_expiry_is_denied(native, field, value):
    _, _, data = native
    data[field] = value
    with pytest.raises(SecretProviderError, match='expiry observation is unqualified'):
        observe()


@pytest.mark.parametrize('scope', ['unapproved', 'registration'])
def test_unknown_role_never_contacts_provider(native, scope):
    transport, _, _ = native
    with pytest.raises(SecretProviderError):
        observe(scope)
    transport._request.assert_not_called()


def test_denied_native_lookup_does_not_infer_expired(native):
    transport, authority, _ = native
    transport._request.side_effect = [
        (200, {'data': authority}),
        (400, {'errors': ['private provider error']}),
    ]
    with pytest.raises(SecretProviderError, match='expiry observation is unqualified'):
        observe()


def test_expected_accessor_mismatch_denied(native):
    with pytest.raises(SecretProviderError, match='expiry observation is unqualified'):
        expiry.observe_runtime_expiry(
            scope='report',
            cluster_id=CLUSTER,
            delivery_ref=REF,
            secret_id='synthetic-secret',
            token='synthetic-inspector',
            expected_accessor='wrong-accessor',
        )


def test_expected_accessor_match_qualified(native):
    observation = expiry.observe_runtime_expiry(
        scope='report',
        cluster_id=CLUSTER,
        delivery_ref=REF,
        secret_id='synthetic-secret',
        token='synthetic-inspector',
        expected_accessor='never-return-this-accessor',
    )
    assert observation.scope == 'report'
    assert not hasattr(observation, 'secret_id_accessor')
