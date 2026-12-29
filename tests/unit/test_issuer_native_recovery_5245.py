"""Bounded native issuer authority delegation, separate from ordinary runtime."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from app.access.scope_policy import CredentialIssuerScope
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import TransitIssuerBinding
from app.secrets_pki.issuer_authority import DeploymentAuthority, scoped_deployment_reference
from scripts import issuer_native_recovery as recovery

NOW = datetime(2026, 1, 1, tzinfo=UTC)
CLUSTER = 'c4dd762b-91fd-4e09-91c2-55135bd66c06'
BINDING = TransitIssuerBinding('openbao', 'https://secret-store:8200', CLUSTER, '', 'issuer', 'key', 1, 'a' * 64)
SCOPE = CredentialIssuerScope(1, 'openbao', '', 'kaori-automation', '0' * 64)
SCOPE = replace(SCOPE, deployment_ref=scoped_deployment_reference(SCOPE, endpoint=BINDING.endpoint, cluster_id=CLUSTER))
AUTH = DeploymentAuthority(SCOPE, BINDING, 2, 1, NOW, NOW + timedelta(hours=1), 'b' * 64)


def test_inspection_policy_is_exclusively_read_only():
    name, policy = recovery.inspection_policy(AUTH)
    assert name.startswith('kaori-issuer-inspection-')
    assert policy == (
        'path "auth/token/lookup-self" { capabilities = ["read"] }\n'
        'path "issuer/keys/key" { capabilities = ["read"] }\n'
    )


@pytest.mark.parametrize(
    'changed',
    [
        replace(BINDING, endpoint='https://other:8200'),
        replace(BINDING, namespace='other'),
        replace(BINDING, transit_mount='issuer/*'),
    ],
)
def test_unqualified_provider_binding_cannot_construct_policy(changed):
    with pytest.raises(ValueError):
        recovery.inspection_policy(replace(AUTH, transit=changed))


def test_recovery_target_is_dev_only(monkeypatch):
    from scripts.openbao_native_recovery import recovery_target

    project = 'kaori-dev-fresh-vscode-0123456789abcdef'
    for action in ('delegate-issuer-inspection', 'sign-issuer-possession', 'install-managed-issuer-identities'):
        assert recovery_target('', project, action) is None
        monkeypatch.setenv('KAORI_LOCAL_ISSUER_RECOVERY', '1')
        assert recovery_target('', project, action) == project
        assert recovery_target('kaori-app-uat-test', '', action) is None
        monkeypatch.delenv('KAORI_LOCAL_ISSUER_RECOVERY')


class Provider:
    endpoint = 'https://secret-store:8200'
    namespace = ''

    def __init__(self, authority, *, fail_second=False):
        self.authority = authority
        self.fail_second = fail_second
        self.calls = []
        self.policy = None
        self.issued = 0
        self.revoked = []

    def _request(self, path, *, token=None, method='GET', payload=None):
        self.calls.append((path, token, method, payload))
        if path == '/v1/sys/health':
            return 200, {'cluster_id': CLUSTER, 'initialized': True, 'sealed': False, 'standby': False}
        if path == '/v1/issuer/keys/key':
            return 200, {'data': {}}
        if path.startswith('/v1/sys/policies/acl/'):
            if method == 'PUT':
                self.policy = payload['policy']
                return 204, {}
            return (404, {}) if self.policy is None else (200, {'data': {'policy': self.policy}})
        if path == '/v1/auth/token/create-orphan':
            self.issued += 1
            return 200, {
                'auth': {'client_token': f'test-token-{self.issued}', 'accessor': f'test-accessor-{self.issued}'}
            }
        if path == '/v1/auth/token/lookup-self':
            name, _ = recovery.inspection_policy(self.authority)
            return 200, {
                'data': {
                    'policies': [name],
                    'identity_policies': [],
                    'ttl': 899,
                    'renewable': self.fail_second and token == 'test-token-2',
                    'orphan': True,
                }
            }
        if path == '/v1/auth/token/revoke-accessor':
            self.revoked.append(payload['accessor'])
            return 204, {}
        raise AssertionError(path)


@pytest.fixture
def delegation(monkeypatch):
    monkeypatch.setattr(recovery, 'resolve_deployment_authority', lambda scope, now: AUTH if scope == SCOPE else None)
    monkeypatch.setattr(recovery, 'qualify_transit_public_key', lambda data, binding: b'x' * 32)
    monkeypatch.setattr(recovery, '_require_current_cluster', lambda provider, cluster_id: None)
    from dataclasses import asdict

    return recovery.IssuerRecovery(
        'inspect',
        CLUSTER,
        {
            'scope': asdict(SCOPE),
            'deployment_evidence_ref': AUTH.evidence_ref,
        },
    )


def test_two_distinct_tokens_have_only_read_access(delegation, capsys):
    authority = replace(AUTH, expires_at=datetime.now(UTC) + timedelta(hours=1))
    # Patch the clock-independent fixture to represent a currently valid signed receipt.
    from unittest.mock import patch

    provider = Provider(authority)
    with patch.object(recovery, 'resolve_deployment_authority', return_value=authority):
        delegation.enroll(provider, 'test-root')
        assert capsys.readouterr().out == ''
        token_calls = [call for call in provider.calls if call[0] == '/v1/auth/token/create-orphan']
        assert len(token_calls) == 2
        assert all(
            call[3]['ttl'] == '900s'
            and call[3]['explicit_max_ttl'] == '900s'
            and call[3]['renewable'] is False
            and call[3]['no_default_policy'] is True
            for call in token_calls
        )
        assert not any('/sign/' in call[0] for call in provider.calls)
        delegation.present(provider)
        assert 'ISSUER_INSPECTION_DELEGATION=PASS' in capsys.readouterr().out
        assert delegation.tokens == []


def test_failed_second_qualification_retires_both_tokens(delegation, capsys):
    from unittest.mock import patch

    authority = replace(AUTH, expires_at=datetime.now(UTC) + timedelta(hours=1))
    provider = Provider(authority, fail_second=True)
    with patch.object(recovery, 'resolve_deployment_authority', return_value=authority):
        with pytest.raises(ValueError):
            delegation.enroll(provider, 'test-root')
    assert provider.revoked == ['test-accessor-1', 'test-accessor-2']
    assert not delegation.tokens
    assert capsys.readouterr().out == ''


def test_possession_signature_is_bound_to_exact_committed_statement(monkeypatch):
    import base64
    import json
    from hashlib import sha256

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from app.secrets_pki.credential_issuer_resolution import (
        IssuerPossessionChallenge,
        IssuerResolutionTarget,
        issuer_possession_statement,
    )

    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes_raw()
    now = datetime.now(UTC)
    authority = replace(
        AUTH,
        transit=replace(BINDING, key_sha256=sha256(public).hexdigest()),
        issued_at=now - timedelta(minutes=1),
        expires_at=now + timedelta(hours=1),
    )
    target = IssuerResolutionTarget(1, 'openbao', '', SCOPE.mount, SCOPE.deployment_ref, 2)
    expected = IssuerPossessionChallenge(
        target,
        authority.transit.key_sha256,
        'f' * 64,
        authority.source_owner_id,
        now - timedelta(seconds=5),
        now + timedelta(minutes=5),
    )
    statement = issuer_possession_statement(expected)
    bundle = {
        'possession': json.loads(statement),
        'public_key_hex': public.hex(),
        'key_version': 1,
        'deployment_evidence_ref': authority.evidence_ref,
        'checker_id': authority.checker_id,
    }
    monkeypatch.setattr(
        recovery, 'resolve_deployment_authority', lambda scope, now: authority if scope == SCOPE else None
    )
    monkeypatch.setattr(recovery, '_require_current_cluster', lambda provider, cluster_id: None)
    monkeypatch.setattr(recovery, 'qualify_transit_public_key', lambda data, binding: public)

    class SignProvider(Provider):
        def _request(self, path, *, token=None, method='GET', payload=None):
            if path == '/v1/issuer/sign/key':
                self.calls.append((path, token, method, payload))
                assert method == 'POST' and payload == {'input': base64.b64encode(statement).decode(), 'key_version': 1}
                return 200, {'data': {'signature': 'vault:v1:' + base64.b64encode(key.sign(statement)).decode()}}
            return super()._request(path, token=token, method=method, payload=payload)

    provider = SignProvider(authority)
    delegate = recovery.IssuerRecovery('sign', CLUSTER, bundle)
    delegate.enroll(provider, 'test-root')
    assert delegate.signature.startswith('vault:v1:')
    assert not delegate.tokens and provider.issued == 0
    assert sum('/sign/' in call[0] for call in provider.calls) == 1
    wrong = recovery.IssuerRecovery('sign', CLUSTER, {**bundle, 'key_version': 2})
    with pytest.raises(ValueError):
        wrong.enroll(provider, 'test-root')
    assert sum('/sign/' in call[0] for call in provider.calls) == 1
