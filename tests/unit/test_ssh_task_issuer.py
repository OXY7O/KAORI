"""Scoped installer issuer never exercises broader provider authority."""

from datetime import UTC, datetime, timedelta

import pytest

from app.bootstrap import ssh_credential_enrollment as enrollment
from app.bootstrap import ssh_task_issuer as issuer
from app.common.secret_provider_contracts import SecretProviderError

SCOPE = enrollment.SSHEnrollmentScope(
    'c4aaae88-0a9c-49d8-95a3-a38b48f46763',
    '79358be5-ecf4-451f-9ccd-058af7b03e04',
    datetime.now(UTC) + timedelta(minutes=3),
)


class Transport:
    endpoint = 'https://secret-store:8200'
    namespace = ''

    def __init__(self, *, drift=False, broad=False, fail_second=False):
        self.plan = issuer.issuer_plan(SCOPE)
        self.requests = []
        self.issued = []
        self.retired = False
        self.drift = drift
        self.broad = broad
        self.fail_second = fail_second

    def _request(self, path, *, token, method='GET', payload=None):
        self.requests.append((path, method))
        if path == '/v1/auth/token/lookup-self':
            if self.retired:
                return 403, {}
            policy = self.plan.name if token == 'issuer-fixture' else dict(self.issued)[token]
            if self.broad and token == 'issuer-fixture':
                return 200, {'data': {'policies': [policy, 'root'], 'renewable': False, 'ttl': 90}}
            return 200, {'data': {'policies': [policy], 'renewable': False, 'ttl': 90, 'orphan': False}}
        if path == '/v1/auth/token/revoke-self':
            assert token == 'issuer-fixture' and method == 'POST'
            self.retired = True
            return 204, {}
        if path.startswith('/v1/sys/policies/acl/'):
            name = path.rsplit('/', 1)[1]
            return 200, {'data': {'policy': self.plan.policy if name == self.plan.name else self.plan.policies[name]}}
        if path.startswith('/v1/auth/token/roles/'):
            name = path.rsplit('/', 1)[1]
            role = self.plan.roles[name] | {'name': name}
            if self.drift:
                role['allowed_policies_glob'] = ['*']
            return 200, {'data': role}
        assert path.startswith('/v1/auth/token/create/') and method == 'POST'
        if self.fail_second and self.issued:
            return 500, {}
        name = path.rsplit('/', 1)[1]
        assert payload['policies'] == self.plan.roles[name]['allowed_policies']
        child = f'task-fixture-{len(self.issued) + 1}'
        self.issued.append((child, payload['policies'][0]))
        return 200, {
            'auth': {
                'client_token': child,
                'token_policies': payload['policies'],
                'identity_policies': [],
                'lease_duration': 60,
                'renewable': False,
            }
        }


def _run(monkeypatch, transport, callback):
    monkeypatch.setattr(issuer.native, '_require_current_cluster', lambda *_a, **_k: None)
    return issuer.with_issued_task_tokens(
        SCOPE,
        transport=transport,
        issuer_token='issuer-fixture',
        authority_current=lambda: True,
        run=callback,
    )


def test_roles_and_policies_are_bounded_to_single_record():
    plan = issuer.issuer_plan(SCOPE)
    assert len(plan.roles) == 2 and len(plan.policies) == 2
    assert '/data/' not in plan.policy and '*' not in plan.policy
    assert 'auth/token/create"' not in plan.policy
    assert all(value['orphan'] is False and value['renewable'] is False for value in plan.roles.values())


def test_valid_issuer_delegates_only_two_children_and_retires(monkeypatch):
    transport = Transport()

    def run(writer, verifier):
        assert (writer, verifier) == ('task-fixture-1', 'task-fixture-2')
        return enrollment.SSHEnrollmentReceipt(SCOPE.record_id, 1, True, datetime.now(UTC))

    assert _run(monkeypatch, transport, run).version == 1
    assert transport.retired
    assert len(transport.issued) == 2


@pytest.mark.parametrize('options, expected', [({'drift': True}, 0), ({'broad': True}, 0), ({'fail_second': True}, 1)])
def test_no_dispatch_if_role_drifts_or_issuance_fails(monkeypatch, options, expected):
    transport = Transport(**options)
    with pytest.raises(SecretProviderError):
        _run(monkeypatch, transport, lambda *_: pytest.fail('unexpected delivery to credential task'))
    assert len(transport.issued) == expected
    assert transport.retired is not options.get('broad', False)
