"""Independent issuer candidate and overlap boundary regressions (#5605)."""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.openbao import runtime_issuer_admission as issuer
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import RuntimeExpiryObservation
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry_collector import ConsumerExpiry

CLUSTER = '12345678-1234-4234-9234-123456789abc'
REF = 'a' * 64


@pytest.mark.parametrize('scope', ['report', 'archive', 'ldap-1'])
def test_exact_candidate_acl(scope):
    name, policy = issuer.candidate_issuer_policy(scope)
    role = 'auth/' + issuer._ROLE_PATHS[scope]
    assert name == issuer._ISSUER_POLICIES[scope]
    assert f'path "{role}/secret-id"' in policy
    assert f'path "{role}/secret-id-accessor/lookup"' in policy
    assert 'destroy' not in policy
    assert '*' not in policy
    assert 'sys/policies' not in policy


def test_read_only_native_candidate(monkeypatch):
    scope = 'report'
    authority = {
        'policies': [issuer._ISSUER_POLICIES[scope]],
        'identity_policies': [],
        'renewable': False,
        'ttl': 600,
    }
    role = issuer._role(issuer._RUNTIME_POLICIES[scope], report=True)
    transport = Mock()
    transport._request.side_effect = [(200, {'data': authority}), (200, {'data': role}), (200, {'data': authority})]
    monkeypatch.setenv('INTEGRATION_OPENBAO_CA_BUNDLE', '/synthetic/ca')
    monkeypatch.setattr(issuer, 'KV2HTTPTransport', Mock(return_value=transport))
    monkeypatch.setattr(issuer, '_require_current_cluster', Mock())
    result = issuer.inspect_issuer_candidate(scope=scope, cluster_id=CLUSTER, token='synthetic-token')
    assert result.scope == scope
    assert not hasattr(result, 'token')
    assert all('method' not in call.kwargs for call in transport._request.call_args_list)


def test_root_rejected_before_role_read(monkeypatch):
    transport = Mock()
    transport._request.return_value = (200, {'data': {'policies': ['root'], 'ttl': 0}})
    monkeypatch.setenv('INTEGRATION_OPENBAO_CA_BUNDLE', '/synthetic/ca')
    monkeypatch.setattr(issuer, 'KV2HTTPTransport', Mock(return_value=transport))
    monkeypatch.setattr(issuer, '_require_current_cluster', Mock())
    with pytest.raises(SecretProviderError):
        issuer.inspect_issuer_candidate(scope='report', cluster_id=CLUSTER, token='synthetic-token')
    assert transport._request.call_count == 1


@pytest.mark.parametrize(
    'remaining,mode',
    [
        (25201, 'not_due'),
        (25200, 'overlap_candidate'),
        (21601, 'overlap_candidate'),
        (21600, 'overlap_candidate'),
        (21599, 'operator_recovery'),
        (0, 'operator_recovery'),
    ],
)
def test_rotation_boundary(remaining, mode):
    now = datetime.now(UTC)
    observation = RuntimeExpiryObservation('ldap-1', CLUSTER, REF, now, now + timedelta(seconds=remaining))
    row = ConsumerExpiry('ldap-workspace', 'ldap-1', CLUSTER, REF, observation)
    plan = issuer.plan_development_rotation(
        (row,),
        scope='ldap-1',
        cluster_id=CLUSTER,
        expected={'ldap-workspace': REF},
        now=now,
        execution_budget=timedelta(hours=1),
    )
    assert plan.mode == mode


def test_incomplete_roster_denied():
    with pytest.raises(SecretProviderError):
        issuer.plan_development_rotation(
            (),
            scope='report',
            cluster_id=CLUSTER,
            expected={},
            now=datetime.now(UTC),
            execution_budget=timedelta(hours=1),
        )


def test_retired_registration_issuer_is_denied():
    with pytest.raises(SecretProviderError):
        issuer.candidate_issuer_policy('registration')
