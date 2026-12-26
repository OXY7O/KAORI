"""One-shot bootstrap with exact scope, and no unqualified provider mutations."""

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


class DisposableProvider:
    endpoint = 'https://secret-store:8200'
    namespace = ''

    def __init__(self):
        self.objects = {}
        self.writes = []
        self.deletions = []
        self.root_policy = ['root']
        self.plan = issuer.issuer_plan(SCOPE)

    def _request(self, path, *, token, method='GET', payload=None):
        assert token == 'synthetic-root'
        if path == '/v1/auth/token/lookup-self':
            return 200, {'data': {'policies': self.root_policy}}
        if path == '/v1/sys/mounts':
            return 200, {'data': {'kaori-automation/': {'type': 'kv', 'options': {'version': '2'}}}}
        if path == '/v1/sys/audit':
            return 200, {
                'data': {
                    'kaori-operator/': {
                        'type': 'file',
                        'options': {'file_path': '/openbao/audit/audit.jsonl'},
                    }
                }
            }
        if path == '/v1/auth/token/create':
            self.writes.append(path)
            assert payload['policies'] == [self.plan.name] and payload['renewable'] is False
            return 200, {
                'auth': {
                    'client_token': 'synthetic-issuer',
                    'token_policies': [self.plan.name],
                    'lease_duration': 80,
                    'renewable': False,
                }
            }
        if method == 'GET':
            return (200, {'data': self.objects[path]}) if path in self.objects else (404, {})
        if method == 'POST':
            assert path not in self.objects
            self.writes.append(path)
            self.objects[path] = payload | ({'name': path.rsplit('/', 1)[1]} if '/roles/' in path else {})
        elif method == 'DELETE':
            self.deletions.append(path)
            del self.objects[path]
        else:
            pytest.fail('unexpected provider method')
        return 204, {}


def _call(monkeypatch, client, *, healthy=True, approved=True):
    monkeypatch.setattr(issuer.native, '_require_current_cluster', lambda *_a, **_k: None)

    def dispatch(**kwargs):
        assert kwargs['issuer_token'] == 'synthetic-issuer'
        if not healthy:
            raise ValueError('uncertain retirement')
        return enrollment.SSHEnrollmentReceipt(SCOPE.record_id, 1, True, datetime.now(UTC))

    monkeypatch.setattr(issuer, 'with_issued_task_tokens', lambda *_a, **kw: dispatch(**kw))
    return issuer.bootstrap_ssh_issuer(
        SCOPE,
        transport=client,
        bootstrap_root='synthetic-root',
        authority_current=lambda: approved,
        run=lambda *_: pytest.fail('not a real credential test'),
    )


def test_bootstrap_provisions_and_removes_only_its_exact_objects(monkeypatch):
    client = DisposableProvider()
    receipt = _call(monkeypatch, client)
    assert receipt.version == 1 and not receipt.execution_authorized
    assert len(client.writes) == 6 and len(client.deletions) == 5 and client.objects == {}
    assert all('/data/' not in path for path in client.writes)


@pytest.mark.parametrize('conflict', ['existing', 'not_root', 'not_approved'])
def test_conflict_or_missing_authority_has_no_side_effect(monkeypatch, conflict):
    client = DisposableProvider()
    if conflict == 'existing':
        client.objects['/v1/sys/policies/acl/' + client.plan.name] = {'policy': client.plan.policy}
    if conflict == 'not_root':
        client.root_policy = ['not-root']
    with pytest.raises(SecretProviderError):
        _call(monkeypatch, client, approved=conflict != 'not_approved')
    assert client.writes == [] and client.deletions == []


def test_uncertain_retirement_preserves_native_objects_for_audit(monkeypatch):
    client = DisposableProvider()
    with pytest.raises(SecretProviderError):
        _call(monkeypatch, client, healthy=False)
    assert len(client.objects) == 5 and client.deletions == []


def test_existing_native_recovery_contract_fences_ssh_bootstrap_to_bundled_uat():
    from scripts.openbao_native_recovery import recovery_target

    action = 'recover-ssh-enrollment'
    assert recovery_target('kaori-app-uat-ssh-fixture', '', action) == 'kaori-app-uat-ssh-fixture'
    assert recovery_target('kaori-app-cloud', '', action) is None
    assert recovery_target('', 'kaori-dev-fresh-sshfixture', action) is None
