"""Isolated tests for one-record SSH credential enrollment."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.bootstrap import ssh_credential_enrollment as enrollment
from app.common.secret_provider_contracts import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.ssh_credential_material import SCHEMA

CLUSTER = 'c4aaae88-0a9c-49d8-95a3-a38b48f46763'
RECORD = '79358be5-ecf4-451f-9ccd-058af7b03e04'
WRITER = 'sample-writer'
CHECKER = 'sample-checker'


@pytest.fixture
def fixture(monkeypatch):
    payload = {
        'schema': SCHEMA,
        'username': 'qa-operator',
        'private_key': Ed25519PrivateKey.generate()
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.OpenSSH,
            serialization.NoEncryption(),
        )
        .decode('ascii'),
    }
    state = SimpleNamespace(
        current=None,
        writes=0,
        revoked=set(),
        bad_cluster=False,
        bad_acl=False,
        bad_policy=False,
        mismatch=False,
        fail_write=False,
        fail_retire=False,
        expired=False,
        authorization=True,
        loads=0,
    )
    now = datetime.now(UTC)
    scope = enrollment.SSHEnrollmentScope(CLUSTER, RECORD, now + timedelta(minutes=2))
    policy = enrollment.enrollment_policies(scope)

    class Transport:
        def _request(self, path, *, token, method='GET', payload=None, kv2_version=None):
            if token in state.revoked:
                return 403, {}
            privilege = 'writer' if token == WRITER else 'verifier'
            name, acl = policy[privilege]
            if path == '/v1/auth/token/lookup-self':
                return 200, {
                    'data': {
                        'policies': ['root'] if state.bad_policy and token == WRITER else [name],
                        'identity_policies': [],
                        'ttl': 90,
                        'renewable': False,
                    }
                }
            if path == '/v1/sys/policies/acl/' + name:
                return 200, {'data': {'policy': acl + '*' if state.bad_acl else acl}}
            if path == '/v1/auth/token/revoke-self':
                if state.fail_retire:
                    return 500, {}
                state.revoked.add(token)
                return 204, {}
            if path.endswith('/metadata/ssh-enrollment/' + RECORD):
                assert method == 'GET' and token == CHECKER
                if state.current is None:
                    return 404, {}
                return 200, {
                    'data': {
                        'current_version': state.current,
                        'versions': {
                            '1': {'created_time': now.isoformat(), 'deletion_time': '', 'destroyed': False},
                        },
                    }
                }
            assert path.endswith('/data/ssh-enrollment/' + RECORD)
            if method == 'POST':
                assert token == WRITER and payload['options'] == {'cas': 0} and state.current is None
                assert payload['data'] == fixture_payload
                state.writes += 1
                state.current = 1
                return (500, {}) if state.fail_write else (200, {'data': {'version': 1}})
            assert token == CHECKER and kv2_version == 1
            body = dict(fixture_payload)
            if state.mismatch:
                body['username'] = 'other-user'
            return 200, {
                'data': {
                    'data': body,
                    'metadata': {
                        'version': 1,
                        'created_time': now.isoformat(),
                        'deletion_time': '',
                        'destroyed': False,
                    },
                }
            }

    def cluster(_transport, *, cluster_id):
        assert cluster_id == CLUSTER
        if state.bad_cluster:
            raise ValueError('unsafe diagnostic detail')

    fixture_payload = payload
    monkeypatch.setattr(enrollment.native, '_transport', lambda _: Transport())
    monkeypatch.setattr(enrollment.native, '_require_current_cluster', cluster)
    monkeypatch.setattr(
        enrollment.native,
        '_read_metadata',
        lambda _, __, path: (
            {
                'kaori-automation/': {'type': 'kv', 'options': {'version': '2'}},
            }
            if path == '/v1/sys/mounts'
            else {}
        ),
    )
    monkeypatch.setattr(enrollment.native, '_verify_internal_audit', lambda _: None)

    def load():
        state.loads += 1
        return payload

    def run(**options):
        active = enrollment.SSHEnrollmentScope(
            CLUSTER,
            RECORD,
            now - timedelta(seconds=1) if state.expired else scope.expires_at,
        )
        return enrollment.enroll_ssh_credential(
            active,
            writer_token=WRITER,
            verifier_token=CHECKER,
            load_payload=load,
            authority_current=lambda: state.authorization,
            **options,
        )

    return state, run, payload, policy


def test_create_once_and_explicit_readback_does_not_write(fixture):
    state, run, payload, policy = fixture
    result = run()
    assert result.version == 1 and result.created and result.execution_authorized is False
    assert state.revoked == {WRITER, CHECKER}
    assert payload['private_key'] not in repr(result)
    assert 'read' not in policy['writer'][1].split('/data/')[1]
    assert 'create' not in policy['verifier'][1]
    state.revoked.clear()
    assert run(verify_existing=True).created is False
    assert state.writes == 1


@pytest.mark.parametrize('condition', ['bad_cluster', 'bad_acl', 'bad_policy', 'expired', 'authorization'])
def test_unqualified_target_or_authority_never_opens_custody(fixture, condition):
    state, run, _, _ = fixture
    setattr(state, condition, condition != 'authorization')
    with pytest.raises(SecretProviderError, match='not qualified') as error:
        run()
    assert state.loads == state.writes == 0
    assert 'unsafe diagnostic' not in str(error.value)


def test_existing_record_is_not_implicitly_replayed(fixture):
    state, run, _, _ = fixture
    state.current = 1
    with pytest.raises(SecretProviderError):
        run()
    assert state.writes == state.loads == 0


@pytest.mark.parametrize('failure', ['fail_write', 'mismatch', 'fail_retire'])
def test_uncertain_outcome_is_not_retried_or_reported_as_success(fixture, failure):
    state, run, _, _ = fixture
    setattr(state, failure, True)
    with pytest.raises(SecretProviderError):
        run()
    assert state.writes == 1
    if failure != 'fail_retire':
        assert state.revoked == {WRITER, CHECKER}


def test_invalid_credential_never_reaches_provider_write(fixture):
    state, run, payload, _ = fixture
    payload['username'] = 'root'
    with pytest.raises(SecretProviderError):
        run()
    assert state.writes == 0
    assert state.revoked == {WRITER, CHECKER}
