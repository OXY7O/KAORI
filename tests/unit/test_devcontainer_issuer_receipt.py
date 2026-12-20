"""The offline helper stages bytes, never grants receipt authority."""

import json
import subprocess
import sys
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.access.scope_policy import CredentialIssuerScope
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import TransitIssuerBinding
from app.secrets_pki.issuer_authority import deployment_identity_ref


def test_operator_can_prepare_and_check_bytes_without_a_signing_key(tmp_path):
    signing_key = Ed25519PrivateKey.generate()
    issuer_key = Ed25519PrivateKey.generate()
    issuer_digest = sha256(issuer_key.public_key().public_bytes_raw()).hexdigest()
    scope = CredentialIssuerScope(11, 'openbao', '', 'lab-kv', '')
    transit = TransitIssuerBinding(
        'openbao',
        'https://lab.invalid:8200',
        '00000000-0000-0000-0000-000000000011',
        '',
        'transit',
        'lab',
        1,
        issuer_digest,
    )
    scope = replace(scope, deployment_ref=deployment_identity_ref(scope, transit))
    now = datetime.now(UTC)
    payload = {
        'schema': 'kaori.secrets.issuer_deployment.v1',
        'state': 'active',
        'scope': asdict(scope),
        'transit': asdict(transit),
        'key_sha256': issuer_digest,
        'source_owner_id': 201,
        'checker_id': 202,
        'issued_at': (now - timedelta(seconds=5)).isoformat(),
        'expires_at': (now + timedelta(minutes=1)).isoformat(),
    }
    source, pin, signature = (tmp_path / name for name in ('draft.json', 'root.pub', 'signature.hex'))
    source.write_text(json.dumps(payload, indent=2))
    command = [sys.executable, '-m', 'scripts.devcontainer.issuer_receipt', str(source)]
    statement = subprocess.check_output(command)
    assert json.loads(statement) == payload
    assert not statement.endswith(b'\n')
    verify = [*command, '--root-pin', str(pin), '--signature', str(signature)]
    pin.write_text(signing_key.public_key().public_bytes_raw().hex())
    signature.write_text(signing_key.sign(statement).hex())
    envelope = json.loads(subprocess.check_output(verify))
    assert envelope == {'payload': payload, 'signature': signature.read_text()}
    for key in (issuer_key, Ed25519PrivateKey.generate()):
        pin.write_text((key if key is issuer_key else signing_key).public_key().public_bytes_raw().hex())
        signature.write_text(key.sign(statement).hex())
        result = subprocess.run(verify, capture_output=True, check=False)
        assert result.returncode == 1
        assert result.stdout == b''


def test_signed_payload_requires_exact_independent_pin_and_accepts_one_envelope(tmp_path):
    import os

    import pytest
    from cryptography.hazmat.primitives import serialization

    from app.common.credential_version_proof import canonical_statement
    from scripts.devcontainer import issuer_receipt

    deployment = Ed25519PrivateKey.generate()
    issuer = Ed25519PrivateKey.generate()
    digest = sha256(issuer.public_key().public_bytes_raw()).hexdigest()
    transit = TransitIssuerBinding(
        'openbao', 'https://secret-store:8200', '00000000-0000-0000-0000-000000000011',
        '', 'kaori-x300-issuer', 'kubespray-issuer', 1, digest,
    )
    scope = CredentialIssuerScope(11, 'openbao', '', 'kaori-automation', '')
    scope = replace(scope, deployment_ref=deployment_identity_ref(scope, transit))
    now = datetime.now(UTC)
    payload = {
        'schema': 'kaori.secrets.issuer_deployment.v1', 'state': 'active',
        'scope': asdict(scope), 'transit': asdict(transit), 'key_sha256': digest,
        'source_owner_id': 1, 'checker_id': 2,
        'issued_at': now.isoformat(), 'expires_at': (now + timedelta(minutes=5)).isoformat(),
    }
    key_path = tmp_path / 'root.key'
    key_path.write_bytes(deployment.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ))
    os.chmod(key_path, 0o600)
    pin = deployment.public_key().public_bytes_raw().hex()
    receipt = issuer_receipt.sign_deployment_evidence(canonical_statement(payload), key_path, pin, now=now)
    assert json.loads(receipt)['payload'] == payload
    assert b'PRIVATE KEY' not in receipt
    for wrong in (issuer.public_key().public_bytes_raw().hex(), '0' * 64):
        with pytest.raises(ValueError):
            issuer_receipt.sign_deployment_evidence(canonical_statement(payload), key_path, wrong, now=now)
    with pytest.raises(ValueError):
        issuer_receipt.sign_deployment_evidence(
            canonical_statement({**payload, 'checker_id': 1}), key_path, pin, now=now,
        )
    os.chmod(key_path, 0o644)
    with pytest.raises(ValueError):
        issuer_receipt.sign_deployment_evidence(canonical_statement(payload), key_path, pin, now=now)


def test_signing_input_is_bound_to_current_approved_actors_and_provider(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    import pytest

    from app.infrastructure_automation import issuer_setup_review as review
    from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import TransitIssuerObservation
    from app.integrations.secrets_management.secrets_pki.providers.openbao import native_checkpoint
    from app.secrets_pki import issuer_web
    from scripts.devcontainer import issuer_receipt

    now = datetime.now(UTC)
    public = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    transit = TransitIssuerBinding(
        'openbao', 'https://secret-store:8200', '00000000-0000-0000-0000-000000000011',
        '', 'kaori-x300-issuer', 'kubespray-issuer', 1, sha256(public).hexdigest(),
    )
    scope = CredentialIssuerScope(11, 'openbao', '', 'kaori-automation', '')
    scope = replace(scope, deployment_ref=deployment_identity_ref(scope, transit))
    expires = (now + timedelta(minutes=5)).isoformat()
    record = {'state': 'approved', 'requester_id': 201, 'reviewer_id': 202, 'expires_at': expires}
    event = SimpleNamespace(id=10, actor_user_id=202, action=review._ACTIONS['approved'], metadata_json=record)
    monkeypatch.setattr(review.db, 'session', SimpleNamespace(get=lambda *_a, **_kw: object()))
    monkeypatch.setattr(review, 'local_connection', lambda _: True)
    monkeypatch.setattr(review, '_latest', lambda *_: event)
    monkeypatch.setattr(review, '_participants_current', lambda _: True)
    selection = Mock(return_value=(scope, transit.endpoint, transit.cluster_id))
    monkeypatch.setattr(issuer_web, '_native_setup_deployment', selection)
    read = Mock(return_value=TransitIssuerObservation(transit, public.hex(), now))
    monkeypatch.setattr(native_checkpoint, 'read_local_deployment_issuer', read)
    payload = json.loads(issuer_receipt.prepare_approved_deployment_evidence(2))
    assert (payload['source_owner_id'], payload['checker_id'], payload['expires_at']) == (201, 202, expires)
    read.assert_called_once_with(transit.cluster_id)
    read.reset_mock()
    monkeypatch.setattr(review, '_participants_current', lambda _: False)
    with pytest.raises(ValueError, match='approval required'):
        issuer_receipt.prepare_approved_deployment_evidence(2)
    read.assert_not_called()
    monkeypatch.setattr(review, '_participants_current', lambda _: True)
    selection.side_effect = [(scope, transit.endpoint, transit.cluster_id), None]
    with pytest.raises(ValueError, match='scope changed'):
        issuer_receipt.prepare_approved_deployment_evidence(2)
