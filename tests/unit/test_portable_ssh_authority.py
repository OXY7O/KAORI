import base64
import json
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement
from app.common.secret_provider_contracts import SecretProviderError
from scripts.devcontainer import portable_ssh_authority as authority

NOW = datetime(2026, 12, 20, 4, 31, tzinfo=UTC)
TARGET = 'kaori-dev-fresh-vscode-1234567890abcdef'
CLUSTER = 'c4aaae88-0a9c-49d8-95a3-a38b48f46763'


def pub(key):
    return key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)


@pytest.mark.parametrize('case', ['valid', 'wrong_cluster', 'same_signer', 'root_reused', 'expired', 'untrusted_root'])
def test_local_role_authority_requires_root_signature_and_two_distinct_role_pins(case):
    root, owner, reviewer, unrelated = (Ed25519PrivateKey.generate() for _ in range(4))
    if case == 'same_signer':
        reviewer = owner
    elif case == 'root_reused':
        reviewer = root
    payload = canonical_statement({
        'schema': authority.SCHEMA, 'target': TARGET, 'cluster': CLUSTER,
        'requester': 'lethisa', 'checker': 'super',
        'custodian_pin': pub(owner).decode(), 'reviewer_pin': pub(reviewer).decode(),
        'valid_until': (NOW + timedelta(hours=-1 if case == 'expired' else 1)).isoformat(),
    })
    signature = root.sign(authority.PURPOSE + payload)
    envelope = canonical_statement({
        'authority': base64.b64encode(payload).decode(), 'signature': base64.b64encode(signature).decode(),
    })
    pinned = unrelated if case == 'untrusted_root' else root
    root_pin = pinned.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex().encode()
    args = dict(
        target=TARGET, cluster=CLUSTER if case != 'wrong_cluster' else TARGET,
        now=NOW, root_pin=root_pin, custodian_pin=pub(owner), reviewer_pin=pub(reviewer),
    )
    if case == 'valid':
        result = authority.verify_authority(envelope, **args)
        assert result.requester == 'lethisa' and result.checker == 'super'
        assert json.loads(payload)['cluster'] == CLUSTER
    else:
        with pytest.raises(SecretProviderError):
            authority.verify_authority(envelope, **args)


def test_rebind_preserves_existing_signer_pins_participants_and_expiry():
    root, owner, checker = (Ed25519PrivateKey.generate() for _ in range(3))
    old = {
        'schema': authority.SCHEMA, 'target': TARGET, 'cluster': CLUSTER,
        'requester': 'lethisa', 'checker': 'super',
        'custodian_pin': pub(owner).decode(), 'reviewer_pin': pub(checker).decode(),
        'valid_until': (NOW + timedelta(hours=1)).isoformat(),
    }
    payload = canonical_statement(old)
    envelope = canonical_statement({
        'authority': base64.b64encode(payload).decode(),
        'signature': base64.b64encode(root.sign(authority.PURPOSE + payload)).decode(),
    })
    pin = root.public_key().public_bytes_raw().hex().encode()
    changed = 'ddafd673-38ac-4ac8-be89-4817d109261e'
    args = dict(target=TARGET, cluster=changed, now=NOW, root_pin=pin,
                custodian_pin=pub(owner), reviewer_pin=pub(checker))
    new = authority.rebind_authority_payload(envelope, **args)
    assert json.loads(new) == {**old, 'cluster': changed}
    with pytest.raises(SecretProviderError):
        authority.rebind_authority_payload(envelope, **{**args, 'target': 'kaori-dev-fresh-vscode-0000000000000000'})
    with pytest.raises(SecretProviderError):
        authority.rebind_authority_payload(envelope, **{**args, 'root_pin': b'0' * 64})
    with pytest.raises(SecretProviderError):
        authority.rebind_authority_payload(envelope, **{**args, 'now': NOW+timedelta(hours=2)})
