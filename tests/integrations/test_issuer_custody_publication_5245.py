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


def test_custody_publication_delivers_public_proof_without_operator_copy(evidence):
    directory, bundle, signature, envelope = evidence
    payload = make_custody_payload(bundle, signature, directory, now=NOW)
    signed = envelope(payload)
    digest = sha256(signed).hexdigest()
    proof = directory / ('possession-' + 'a' * 64 + '.json')
    expected = canonical_statement(
        {
            'schema': 'kaori.secrets.issuer_possession_delivery.v1',
            'challenge_sha256': 'a' * 64,
            'custody_evidence_ref': digest,
            'signature': signature,
        }
    )
    assert install_custody(bundle, signature, payload, signed, directory, now=NOW) == digest
    assert proof.read_bytes() == expected
    assert install_custody(bundle, signature, payload, signed, directory, now=NOW) == digest
    assert proof.read_bytes() == expected


def test_conflicting_possession_does_not_install_custody(evidence):
    directory, bundle, signature, envelope = evidence
    payload = make_custody_payload(bundle, signature, directory, now=NOW)
    signed = envelope(payload)
    proof = directory / ('possession-' + 'a' * 64 + '.json')
    proof.write_bytes(b'conflict')
    with pytest.raises(ValueError):
        install_custody(bundle, signature, payload, signed, directory, now=NOW)
    assert proof.read_bytes() == b'conflict'
    assert not (directory / ('custody-' + 'a' * 64 + '.json')).exists()


@pytest.mark.parametrize('fault', [None, 'extra-field', 'wrong-mode', 'wrong-proof', 'wrong-custody', 'partial'])
def test_networkless_managed_publisher_packet_is_exact_and_append_only(evidence, fault):
    from scripts.devcontainer.managed_issuer_publisher import process_packet

    directory, bundle, signature, envelope = evidence
    read = {'schema': 'kaori.issuer.publisher.v1', 'operation': 'readback', 'bundle': bundle}
    if fault == 'extra-field':
        with pytest.raises(ValueError):
            process_packet(read | {'arbitrary': 'refuse'}, directory, now=NOW)
        return
    if fault == 'wrong-mode':
        with pytest.raises(ValueError):
            process_packet(read | {'operation': 'sign'}, directory, now=NOW)
        return
    if fault == 'partial':
        (directory / ('possession-' + 'a' * 64 + '.json')).write_bytes(b'partial')
        with pytest.raises(ValueError):
            process_packet(read, directory, now=NOW)
        return
    assert process_packet(read, directory, now=NOW)['digest'] is None
    qualify = read | {'operation': 'qualify', 'signature': signature if fault != 'wrong-proof' else 'vault:v1:bad'}
    if fault == 'wrong-proof':
        with pytest.raises(ValueError):
            process_packet(qualify, directory, now=NOW)
        return
    prepared = process_packet(qualify, directory, now=NOW)
    assert prepared['root_pin_sha256'] == sha256(bytes.fromhex((directory / 'root.pub').read_text())).hexdigest()
    payload = prepared['payload']
    signed = envelope(payload)
    if fault == 'wrong-custody':
        signed = b'{}'
    install = qualify | {'operation': 'install', 'approved': payload, 'signed': __import__('json').loads(signed)}
    if fault == 'wrong-custody':
        with pytest.raises(ValueError):
            process_packet(install, directory, now=NOW)
        return
    digest = process_packet(install, directory, now=NOW)['digest']
    assert digest == sha256(signed).hexdigest()
    assert process_packet(read, directory, now=NOW)['digest'] == digest
    assert process_packet(install, directory, now=NOW)['digest'] == digest


@pytest.mark.parametrize('fault', [None, 'wrong-deployment', 'wrong-key', 'stale', 'extra-field'])
def test_controller_status_is_only_bounded_public_projection(evidence, fault):
    from types import SimpleNamespace

    from app.secrets_pki.managed_issuer_status import SCHEMA, qualify_status
    from scripts.devcontainer.managed_issuer_publisher import process_packet

    directory, bundle, signature, envelope = evidence
    target = bundle['possession']['target']
    ref = target['deployment_ref']
    receipt = (directory / f'deployment-{ref}.json').read_bytes()
    value = {
        'schema': SCHEMA,
        'deployment_ref': ref,
        'cluster_id': 'cluster-fixture',
        'key_sha256': bundle['possession']['key_sha256'],
        'status': 'idle',
        'observed_at': NOW.isoformat(),
    }
    authority = SimpleNamespace(
        scope=SimpleNamespace(deployment_ref=ref),
        transit=SimpleNamespace(cluster_id=value['cluster_id'], key_sha256=value['key_sha256']),
    )
    if fault == 'wrong-deployment':
        value['deployment_ref'] = '0' * 64
    if fault == 'wrong-key':
        value['key_sha256'] = '0' * 64
    if fault == 'stale':
        value['observed_at'] = (NOW - timedelta(minutes=3)).isoformat()
    if fault == 'extra-field':
        value['sign'] = 'never'
    packet = {'schema': 'kaori.issuer.publisher.v1', 'operation': 'status', 'status': value}
    if fault:
        with pytest.raises((ValueError, OSError)):
            process_packet(packet, directory, now=NOW)
        assert qualify_status(canonical_statement(value), authority, now=NOW) == 'unavailable'
    else:
        result = process_packet(packet, directory, now=NOW)
        statusfile = directory / f'controller-status-{ref}.json'
        assert result['digest'] == sha256(statusfile.read_bytes()).hexdigest()
        assert qualify_status(statusfile.read_bytes(), authority, now=NOW) == 'idle'
        assert qualify_status(statusfile.read_bytes(), authority, now=NOW + timedelta(minutes=3)) == 'unavailable'
        value['status'] = 'attention'
        process_packet(packet, directory, now=NOW)
        assert qualify_status(statusfile.read_bytes(), authority, now=NOW) == 'attention'
    assert (directory / f'deployment-{ref}.json').read_bytes() == receipt
    assert not (directory / 'custody-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.json').exists()


def test_protected_status_marker_keeps_managed_presentation_when_stale(evidence, monkeypatch):
    from types import SimpleNamespace

    from app.secrets_pki import managed_issuer_status as status

    directory, bundle, signature, envelope = evidence
    ref = bundle['possession']['target']['deployment_ref']
    authority = SimpleNamespace(
        scope=SimpleNamespace(deployment_ref=ref),
        transit=SimpleNamespace(cluster_id='cluster-fixture', key_sha256=bundle['possession']['key_sha256']),
    )
    monkeypatch.setattr(status, 'read_authority_file', lambda *a, **k: None)
    assert status.managed_controller_projection(authority, now=NOW) == (False, 'unavailable')
    stale = {
        'schema': status.SCHEMA,
        'deployment_ref': ref,
        'cluster_id': 'cluster-fixture',
        'key_sha256': authority.transit.key_sha256,
        'status': 'idle',
        'observed_at': (NOW - timedelta(minutes=3)).isoformat(),
    }
    monkeypatch.setattr(status, 'read_authority_file', lambda *a, **k: canonical_statement(stale))
    assert status.managed_controller_projection(authority, now=NOW) == (True, 'unavailable')
