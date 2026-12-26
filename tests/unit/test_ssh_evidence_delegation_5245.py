"""Synthetic provider authority tests. Never contact a real provider."""

import pytest

from scripts.devcontainer.credential_evidence_intake import ProofDelegationPolicy


class FakeTransport:
    def __init__(self, *, fail_second=False, conflict=False):
        self.policies = {'proof-sign': 'wrong policy'} if conflict else {}
        self.tokens = {}
        self.retired = []
        self.fail_second = fail_second

    def _request(self, path, *, token, method='GET', payload=None):
        if path.startswith('/v1/sys/policies/acl/'):
            name = path.rsplit('/', 1)[1]
            if method == 'PUT':
                self.policies[name] = payload['policy']
                return 204, {}
            return (200, {'data': {'policy': self.policies[name]}}) if name in self.policies else (404, {})
        if path == '/v1/auth/token/create-orphan':
            assert token == 'fixture-root'
            name = payload['policies'][0]
            assert payload['renewable'] is False and payload['no_default_policy'] is True
            if self.fail_second and self.tokens:
                return 403, {}
            issued = 'fixture-token-' + name
            self.tokens[issued] = name
            return 200, {'auth': {'client_token': issued}}
        if path == '/v1/auth/token/lookup-self':
            if token not in self.tokens:
                return 403, {}
            return 200, {
                'data': {
                    'policies': [self.tokens[token]],
                    'identity_policies': [],
                    'renewable': False,
                    'ttl': 299,
                    'orphan': True,
                }
            }
        if path == '/v1/auth/token/revoke-self':
            self.retired.append(token)
            self.tokens.pop(token)
            return 204, {}
        raise AssertionError(path)


@pytest.mark.parametrize('outcome', ['success', 'second-fails', 'policy-conflict'])
def test_distinct_native_proof_tokens_fail_closed_and_retire(outcome):
    from scripts.ssh_evidence_delegation import issue_pair, retire_pair

    provider = FakeTransport(fail_second=outcome == 'second-fails', conflict=outcome == 'policy-conflict')
    signing = ProofDelegationPolicy('proof-sign', 'fixture sign')
    inspection = ProofDelegationPolicy('proof-inspect', 'fixture inspect')
    if outcome == 'success':
        tokens = issue_pair(provider, 'fixture-root', (signing, inspection))
        assert len(tokens) == 2 and len(set(tokens)) == 2
        retire_pair(provider, tokens)
        assert len(provider.retired) == 2
    else:
        with pytest.raises(ValueError, match='Exact SSH evidence delegation'):
            issue_pair(provider, 'fixture-root', (signing, inspection))
        assert len(provider.retired) == (1 if outcome == 'second-fails' else 0)
    assert not provider.tokens
    if outcome == 'policy-conflict':
        assert provider.policies == {'proof-sign': 'wrong policy'}


def test_bundle_requires_unchanged_cohort_and_exact_verified_native_receipt(monkeypatch):
    from dataclasses import replace
    from datetime import UTC, datetime, timedelta
    from hashlib import sha256
    from uuid import UUID

    from app.access.scope_policy import CredentialIssuerScope
    from app.common.credential_version_proof import CredentialVersionSelector, ProviderCredentialVersionSelector
    from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import TransitIssuerBinding
    from app.integrations.secrets_management.secrets_pki.providers.openbao.ssh_inventory import EnrolledSSHVersion
    from app.secrets_pki.issuer_authority import DeploymentAuthority
    from app.secrets_pki.native_credential_reader import NativeCredentialSelection
    from scripts import ssh_evidence_delegation as proof
    from scripts.devcontainer.credential_evidence_intake import PublicationSelection

    now = datetime(2026, 12, 25, tzinfo=UTC)
    created = now - timedelta(days=1)
    record = '11111111-2222-4333-8444-555555555555'
    cluster = '11111111-2222-4333-8444-555555555556'
    path = 'ssh-enrollment/' + record
    scope = CredentialIssuerScope(1, 'openbao', '', 'kaori-automation', 'd' * 64)
    key_hex = 'b' * 64
    transit = TransitIssuerBinding(
        'openbao',
        'https://secret-store:8200',
        cluster,
        '',
        'transit',
        'issuer',
        1,
        sha256(bytes.fromhex(key_hex)).hexdigest(),
    )
    deployment = DeploymentAuthority(scope, transit, 2, 1, now - timedelta(hours=1), now + timedelta(hours=3), 'c' * 64)
    selector = ProviderCredentialVersionSelector(
        'openbao',
        scope.deployment_ref,
        2,
        record,
        7,
        CredentialVersionSelector(1, '', 'kaori-automation', sha256(path.encode()).hexdigest(), 1, created.isoformat()),
    )
    selection = PublicationSelection(
        NativeCredentialSelection(selector, deployment, path),
        now,
        now + timedelta(hours=1),
        'e' * 64,
        'f' * 64,
        key_hex,
    )
    receipt = EnrolledSSHVersion(cluster, record, created)
    monkeypatch.setattr(
        proof, 'resolve_deployment_authority', lambda requested, **_: deployment if requested == scope else None
    )
    bundle = proof.serialize_intake(2, selection)
    admitted = proof.validate_intake(bundle, receipt=receipt, cluster=cluster, now=now)
    assert admitted == selection
    for changed in (
        replace(receipt, record_id=str(UUID(int=1))),
        replace(receipt, created_at=created + timedelta(seconds=1)),
    ):
        with pytest.raises(ValueError, match='Exact SSH evidence delegation'):
            proof.validate_intake(bundle, receipt=changed, cluster=cluster, now=now)
    assert (
        proof.requalify_intake(
            bundle,
            replace(selection, issued_at=now + timedelta(seconds=1), expires_at=now + timedelta(hours=1, seconds=1)),
            receipt=receipt,
            cluster=cluster,
            now=now + timedelta(seconds=1),
        )
        == selection
    )
    with pytest.raises(ValueError, match='Exact SSH evidence delegation'):
        proof.requalify_intake(
            bundle, replace(selection, cohort_ref='f' * 64), receipt=receipt, cluster=cluster, now=now
        )


def test_recovery_dispatch_is_development_only(monkeypatch):
    from scripts.openbao_native_recovery import recovery_target

    action = 'delegate-ssh-evidence'
    project = 'kaori-dev-fresh-vscode-0123456789abcdef'
    monkeypatch.delenv('KAORI_LOCAL_SSH_EVIDENCE_RECOVERY', raising=False)
    assert recovery_target('', project, action, local_ssh=True) is None
    monkeypatch.setenv('KAORI_LOCAL_SSH_EVIDENCE_RECOVERY', '1')
    assert recovery_target('', project, action, local_ssh=True) == project
    assert recovery_target('', project, action, local_ssh=False) is None
    assert recovery_target('kaori-app-cloud', '', action) is None
