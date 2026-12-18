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
