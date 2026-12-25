"""Independent custody installer accepts only current exact possession evidence."""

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
from app.secrets_pki.issuer_authority import deployment_identity_ref
from scripts.devcontainer.issuer_custody import install_custody, make_custody_payload

NOW = datetime(2026, 12, 25, 13, 30, tzinfo=UTC)


@pytest.fixture
def evidence(tmp_path):
    root, transit = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    public = transit.public_key().public_bytes_raw()
    digest = sha256(public).hexdigest()
    binding = TransitIssuerBinding(
        'openbao', 'https://secret-store:8200', 'cluster-fixture', '', 'transit', 'issuer', 1, digest
    )
    scope = CredentialIssuerScope(1, 'openbao', '', 'kaori-automation', '')
    scope = replace(scope, deployment_ref=deployment_identity_ref(scope, binding))
    target = IssuerResolutionTarget(1, 'openbao', '', scope.mount, scope.deployment_ref, 2)
    expected = IssuerPossessionChallenge(
        target, digest, 'a' * 64, 1, NOW - timedelta(minutes=1), NOW + timedelta(minutes=5)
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

    def envelope(payload):
        return canonical_statement({'payload': payload, 'signature': root.sign(canonical_statement(payload)).hex()})

    deployment = envelope(deployment_payload)
    (tmp_path / 'root.pub').write_bytes(root.public_key().public_bytes_raw().hex().encode())
    (tmp_path / f'deployment-{scope.deployment_ref}.json').write_bytes(deployment)
    statement = issuer_possession_statement(expected)
    signature = 'vault:v1:' + base64.b64encode(transit.sign(statement)).decode()
    bundle = {
        'possession': __import__('json').loads(statement),
        'public_key_hex': public.hex(),
        'key_version': 1,
        'deployment_evidence_ref': sha256(deployment).hexdigest(),
        'checker_id': 2,
    }
    return tmp_path, bundle, signature, envelope


def test_exact_native_possession_and_immutable_install(evidence):
    directory, bundle, signature, envelope = evidence
    payload = make_custody_payload(bundle, signature, directory, now=NOW)
    signed = envelope(payload)
    assert install_custody(bundle, signature, payload, signed, directory, now=NOW) == sha256(signed).hexdigest()
    assert (directory / ('custody-' + 'a' * 64 + '.json')).read_bytes() == signed
    assert install_custody(bundle, signature, payload, signed, directory, now=NOW) == sha256(signed).hexdigest()


@pytest.mark.parametrize(
    'change', ['wrong_version', 'wrong_challenge', 'wrong_checker', 'wrong_deployment', 'wrong_public', 'expired']
)
def test_custody_refuses_changed_evidence(evidence, change):
    directory, bundle, signature, _ = evidence
    now = NOW
    if change == 'wrong_version':
        signature = signature.replace('vault:v1:', 'vault:v2:')
    elif change == 'wrong_challenge':
        bundle['possession']['challenge_sha256'] = 'b' * 64
    elif change == 'wrong_checker':
        bundle['checker_id'] = 1
    elif change == 'wrong_deployment':
        bundle['deployment_evidence_ref'] = 'b' * 64
    elif change == 'wrong_public':
        bundle['public_key_hex'] = '00' * 32
    else:
        now += timedelta(minutes=6)
    with pytest.raises(ValueError):
        make_custody_payload(bundle, signature, directory, now=now)


def test_custody_refuses_conflicting_publication(evidence):
    directory, bundle, signature, envelope = evidence
    payload = make_custody_payload(bundle, signature, directory, now=NOW)
    signed = envelope(payload)
    file = directory / ('custody-' + 'a' * 64 + '.json')
    file.write_bytes(b'previous evidence')
    with pytest.raises(ValueError):
        install_custody(bundle, signature, payload, signed, directory, now=NOW)
    assert file.read_bytes() == b'previous evidence'
