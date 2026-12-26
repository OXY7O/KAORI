from datetime import UTC, datetime, timedelta

import pytest

NOW = datetime(2026, 12, 20, tzinfo=UTC)
TARGET = 'kaori-dev-fresh-vscode-899c53eeb1450103'


@pytest.mark.parametrize('mode', ['approve', 'deny', 'expired', 'other_target'])
def test_contact_with_signer_requires_exact_human_confirmation(mode):
    from scripts.devcontainer.inventory_publisher_deployment_review import review_decision

    expires = NOW + timedelta(minutes=-1 if mode == 'expired' else 4)
    candidate = dict(
        schema='kaori.inventory.publisher.local_candidate.v1',
        target=TARGET,
        source_sha='a' * 40,
        image='sha256:' + 'b' * 64,
        cluster_id='c4aaae88-0a9c-49d8-95a3-a38b48f46763',
        inventory_review_event=9,
        review_expires_at=expires.isoformat(),
        enrollment_authorized=False,
        publication_authorized=False,
        execution_authorized=False,
        plan=dict(
            schema='kaori.inventory.publisher.enrollment.v2',
            provider_id=1,
            connection_id=2,
            cluster_id='c4aaae88-0a9c-49d8-95a3-a38b48f46763',
            auth_mount='kaori-inv-2-jwt',
            role='publisher',
            policy_name='test',
            inventory_fingerprint='e' * 64,
            auth_config={'jwt_validation_pubkeys': ['-----BEGIN PUBLIC KEY-----\nx\n-----END PUBLIC KEY-----\n']},
            publication_authorized=False,
            execution_authorized=False,
        ),
    )
    action = []

    def confirm(summary, phrase):
        assert 'registration' in summary.lower() and 'does not publish' in summary.lower()
        action.append('confirm')
        return phrase if mode == 'approve' else ''

    def sign(statement):
        assert b'enroll_inventory_publisher' in statement
        action.append('sign')
        return b'x' * 64

    target = TARGET if mode != 'other_target' else TARGET.replace('899c', '999c')
    if mode != 'approve':
        with pytest.raises(ValueError):
            review_decision(candidate, target=target, confirm=confirm, sign=sign, clock=lambda: NOW)
        assert 'sign' not in action
        return
    result = review_decision(candidate, target=TARGET, confirm=confirm, sign=sign, clock=lambda: NOW)
    assert action == ['confirm', 'sign']
    assert result['expires_at'] == expires.isoformat()
    assert result['signature'] == (b'x' * 64).hex()


def test_host_signer_uses_openssl_with_existing_protected_key(tmp_path):
    import runpy
    from pathlib import Path

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    from scripts.devcontainer.inventory_publisher_deployment_review import _sign_existing

    root = Path(__file__).resolve().parents[2]
    host = runpy.run_path(str(root / '.devcontainer/initialize-portable.py'))
    with pytest.raises(ValueError):
        _sign_existing(b'publisher decision fixture', tmp_path, host)
    custody = tmp_path / 'synthetic'
    pin = host['ensure_deployment_signer'](custody)
    signature = _sign_existing(b'publisher decision fixture', custody, host)
    Ed25519PublicKey.from_public_bytes(bytes.fromhex(pin.decode())).verify(signature, b'publisher decision fixture')
