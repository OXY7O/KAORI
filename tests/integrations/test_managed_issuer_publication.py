"""Synthetic independent signing custody and exact committed challenge coordination."""

import base64
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.access.scope_policy import CredentialIssuerScope
from app.common.credential_version_proof import canonical_statement
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import TransitIssuerBinding
from app.secrets_pki.credential_issuer_resolution import (
    IssuerPossessionChallenge,
    IssuerResolutionTarget,
    issuer_possession_statement,
)
from app.secrets_pki.issuer_authority import DeploymentAuthority, deployment_identity_ref

NOW = datetime(2026, 12, 29, 5, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    'fault',
    [
        None,
        'no-pending',
        'changed-before-sign',
        'changed-after-native',
        'changed-after-custody',
        'expired',
        'wrong-native-signature',
        'wrong-custody-signature',
        'publisher-refused',
        'already-published',
        'partial-publication',
    ],
)
def test_managed_publication_produces_evidence_not_approval(tmp_path, fault):
    from scripts.devcontainer import managed_issuer_publication as controller
    from scripts.devcontainer.issuer_custody import install_custody, make_custody_payload, published_possession_digest

    root, native = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    public = native.public_key().public_bytes_raw()
    digest = sha256(public).hexdigest()
    binding = TransitIssuerBinding(
        'openbao',
        'https://secret-store:8200',
        '12345678-1234-4234-9234-123456789abc',
        '',
        'kaori-x300-issuer',
        'kubespray-issuer',
        1,
        digest,
    )
    scope = CredentialIssuerScope(2, 'openbao', '', 'kaori-automation', '')
    scope = replace(scope, deployment_ref=deployment_identity_ref(scope, binding))
    target = IssuerResolutionTarget(2, 'openbao', '', scope.mount, scope.deployment_ref, 3)
    expected = IssuerPossessionChallenge(
        target, digest, 'a' * 64, 1, NOW - timedelta(seconds=30), NOW + timedelta(minutes=5)
    )
    deployment_payload = {
        'schema': 'kaori.secrets.issuer_deployment.v1',
        'state': 'active',
        'scope': asdict(scope),
        'transit': asdict(binding),
        'key_sha256': digest,
        'source_owner_id': 1,
        'checker_id': 2,
        'issued_at': (NOW - timedelta(hours=1)).isoformat(),
        'expires_at': (NOW + timedelta(hours=1)).isoformat(),
    }

    def envelope(payload, signing_key=root):
        return canonical_statement(
            {'payload': payload, 'signature': signing_key.sign(canonical_statement(payload)).hex()}
        )

    signed_deployment = envelope(deployment_payload)
    (tmp_path / 'root.pub').write_bytes(root.public_key().public_bytes_raw().hex().encode())
    (tmp_path / f'deployment-{scope.deployment_ref}.json').write_bytes(signed_deployment)
    authority = DeploymentAuthority(
        scope, binding, 1, 2, NOW - timedelta(hours=1), NOW + timedelta(hours=1), sha256(signed_deployment).hexdigest()
    )
    statement = issuer_possession_statement(expected)
    import json

    bundle = {
        'possession': json.loads(statement),
        'public_key_hex': public.hex(),
        'key_version': 1,
        'deployment_evidence_ref': authority.evidence_ref,
        'checker_id': 2,
    }
    pending_calls = 0
    steps = []

    def pending():
        nonlocal pending_calls
        pending_calls += 1
        if fault == 'no-pending':
            return None
        if (
            (fault == 'changed-before-sign' and pending_calls >= 2)
            or (fault == 'changed-after-native' and 'native' in steps)
            or (fault == 'changed-after-custody' and 'custody' in steps)
        ):
            return bundle | {'checker_id': 9}
        return bundle

    def native_sign(exact):
        steps.append('native')
        assert exact == bundle
        return (
            'vault:v1:'
            + base64.b64encode(native.sign(statement if fault != 'wrong-native-signature' else b'wrong')).decode()
        )

    def qualify(exact, signature, now):
        return make_custody_payload(exact, signature, tmp_path, now=now)

    def independent_custody_sign(payload):
        steps.append('custody')
        return envelope(payload, native if fault == 'wrong-custody-signature' else root)

    def install(exact, signature, payload, signed, now):
        steps.append('publish')
        if fault == 'publisher-refused':
            raise ValueError('fixture refusal')
        return install_custody(exact, signature, payload, signed, tmp_path, now=now)

    if fault == 'already-published':
        signature = 'vault:v1:' + base64.b64encode(native.sign(statement)).decode()
        payload = make_custody_payload(bundle, signature, tmp_path, now=NOW)
        install_custody(bundle, signature, payload, envelope(payload), tmp_path, now=NOW)
    elif fault == 'partial-publication':
        (tmp_path / f'possession-{expected.challenge_sha256}.json').write_bytes(b'incomplete')
    arguments = dict(
        read_pending=pending,
        read_authority=lambda: authority,
        read_published=lambda exact, now: published_possession_digest(exact, tmp_path, now=now),
        native_sign=native_sign,
        qualify_custody=qualify,
        independent_sign=independent_custody_sign,
        publish=install,
        now=lambda: NOW + timedelta(minutes=6) if fault == 'expired' else NOW,
    )
    if fault in (None, 'already-published'):
        result = controller.publish_current_issuer_evidence(**arguments)
        assert result == sha256((tmp_path / f'custody-{expected.challenge_sha256}.json').read_bytes()).hexdigest()
        assert (tmp_path / f'possession-{expected.challenge_sha256}.json').is_file()
        assert steps == ([] if fault == 'already-published' else ['native', 'custody', 'publish'])
    else:
        with pytest.raises(ValueError):
            controller.publish_current_issuer_evidence(**arguments)
        assert not (tmp_path / f'custody-{expected.challenge_sha256}.json').exists()
        if fault in ('no-pending', 'changed-before-sign', 'expired', 'partial-publication'):
            assert steps == []
        if fault in ('changed-after-native', 'wrong-native-signature'):
            assert steps == ['native']
        if fault == 'changed-after-custody':
            assert steps == ['native', 'custody']


@pytest.mark.parametrize('fault', [None, 'wrong-policy', 'wrong-key', 'stale', 'changed', 'bad-signature'])
def test_native_possession_signer_only_signs_current_bound_statement(monkeypatch, fault):
    import json

    from scripts.devcontainer import managed_issuer_possession as signer

    monkeypatch.setenv('APP_ENV', 'development')
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes_raw()
    digest = sha256(public).hexdigest()
    cluster = '12345678-1234-4234-9234-123456789abc'
    binding = TransitIssuerBinding(
        'openbao', 'https://secret-store:8200', cluster, '', 'kaori-x300-issuer', 'kubespray-issuer', 1, digest
    )
    scope = CredentialIssuerScope(2, 'openbao', '', 'kaori-automation', '')
    scope = replace(scope, deployment_ref=deployment_identity_ref(scope, binding))
    expected = IssuerPossessionChallenge(
        IssuerResolutionTarget(2, 'openbao', '', scope.mount, scope.deployment_ref, 3),
        digest,
        'a' * 64,
        1,
        NOW - timedelta(seconds=30),
        NOW + timedelta(minutes=5),
    )
    authority = DeploymentAuthority(scope, binding, 1, 2, NOW - timedelta(hours=1), NOW + timedelta(hours=1), 'b' * 64)
    statement = issuer_possession_statement(expected)
    bundle = {
        'possession': json.loads(statement),
        'public_key_hex': public.hex(),
        'key_version': 1,
        'deployment_evidence_ref': authority.evidence_ref,
        'checker_id': 2,
    }
    health = {'initialized': True, 'sealed': False, 'standby': False, 'version': '2.7.3', 'cluster_id': cluster}
    token = {
        'policies': ['root' if fault == 'wrong-policy' else 'kaori-issuer-possession-native'],
        'identity_policies': [],
        'path': 'auth/kaori-issuer-possession-cert/login',
        'type': 'service',
        'renewable': True,
        'creation_ttl': 300,
        'explicit_max_ttl': 900,
        'ttl': 20,
    }
    metadata = {
        'name': 'kubespray-issuer',
        'type': 'ed25519',
        'supports_signing': True,
        'derived': False,
        'exportable': fault == 'wrong-key',
        'allow_plaintext_backup': False,
        'deletion_allowed': False,
        'imported_key': False,
        'auto_rotate_period': 0,
        'latest_version': 1,
        'min_decryption_version': 1,
        'min_encryption_version': 0,
        'keys': {'1': {'public_key': base64.b64encode(public).decode()}},
    }
    signs = []

    def request(session, path, *, payload=None):
        assert session.trust_env is False
        if payload is not None:
            assert path == 'kaori-x300-issuer/sign/kubespray-issuer'
            assert payload == {'input': base64.b64encode(statement).decode(), 'key_version': 1}
            signs.append(path)
            return {
                'data': {
                    'signature': 'vault:v1:'
                    + base64.b64encode(key.sign(statement if fault != 'bad-signature' else b'wrong')).decode()
                }
            }
        return {
            'sys/health': health,
            'auth/token/lookup-self': {'data': token},
            'kaori-x300-issuer/keys/kubespray-issuer': {'data': metadata},
        }[path]

    monkeypatch.setattr(signer, '_request', request)
    args = dict(
        read_pending=lambda: bundle if fault != 'changed' else bundle | {'checker_id': 9},
        read_authority=lambda: authority,
        now=lambda: NOW + timedelta(minutes=6) if fault == 'stale' else NOW,
    )
    if fault is None:
        proof = signer.sign_current_issuer_possession(bundle, **args)
        assert proof == 'vault:v1:' + base64.b64encode(key.sign(statement)).decode() and len(signs) == 1
    else:
        with pytest.raises(ValueError):
            signer.sign_current_issuer_possession(bundle, **args)
        assert len(signs) == (1 if fault == 'bad-signature' else 0)
