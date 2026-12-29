"""One native ceremony, metadata ready before independently signed proof install."""

import base64
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from scripts.devcontainer.managed_issuer_protocol import canonical_statement
from scripts.devcontainer.managed_ssh_metadata_plan import metadata_payload, metadata_plan
from scripts.devcontainer.managed_ssh_metadata_rendezvous import continuation_payload
from tests.unit.test_managed_ssh_metadata_plan import authority  # noqa: F401,F811


@pytest.fixture(scope='module')
def public():
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072).public_key()
    der = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return {'public_der': base64.b64encode(der).decode(), 'public_sha256': sha256(der).hexdigest()}


@pytest.mark.parametrize(
    'variant', ['valid', 'legacy', 'metadata-refused', 'bad-continuation', 'no-proof', 'wrong-pin', 'abort']
)
def test_combined_recovery_order(authority, public, monkeypatch, variant):  # noqa: F811
    from scripts import managed_ssh_combined_install_recovery as combined

    issuer, receipt, _, root = authority
    now = datetime.now(UTC)
    issuer = replace(issuer, issued_at=now - timedelta(minutes=1), expires_at=now + timedelta(hours=1))
    plan = metadata_plan(issuer, receipt, now=now)
    raw = canonical_statement(
        {
            'payload': (payload := metadata_payload(issuer, receipt, public['public_sha256'], now=now)),
            'signature': root.sign(canonical_statement(payload)).hex(),
        }
    )
    message = {
        'schema': combined.SCHEMA,
        'session_ref': 'a' * 64,
        'metadata_packet': {'fixture': True},
        'metadata_public': dict(public),
        'metadata_permit': base64.b64encode(raw).decode(),
    }
    if variant == 'wrong-pin':
        message['metadata_public']['public_sha256'] = '9' * 64
    packet = SimpleNamespace(issuer=issuer, receipt=receipt, plan=plan, pin=root.public_key().public_bytes_raw())
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('KAORI_LOCAL_MANAGED_SSH_INSTALL_RECOVERY', '1')
    monkeypatch.setenv('KAORI_LOCAL_MANAGED_SSH_COMBINED_INSTALL', '1')
    monkeypatch.setattr(combined, 'qualify_metadata_packet', lambda *a, **k: packet)
    monkeypatch.setattr(combined, 'abort_requested', lambda: variant == 'abort', raising=False)
    order = []

    def metadata(**kwargs):
        order.append('metadata')
        return 'refused' if variant == 'metadata-refused' else 'complete'

    monkeypatch.setattr(combined, 'install_metadata_identity', metadata)
    saved = {}

    def publish(_where, name, value):
        saved[name] = value
        order.append(name)

    monkeypatch.setattr(combined, 'publish_frame', publish)
    proof = {'schema': 'fixture-proof', 'packet': {}, 'public': {}, 'install': 'fixture'}

    def wait(ready):
        order.append('wait')
        if variant == 'no-proof':
            raise ValueError('fixture unavailable')
        issued = datetime.now(UTC)
        body = continuation_payload(
            ready,
            proof,
            2,
            collected_at=issued,
            issuer_expiry=issuer.expires_at,
            now=issued,
            require_existing=variant == 'legacy',
        )
        signature = root.sign(canonical_statement(body)).hex() if variant != 'bad-continuation' else '0' * 128
        return {
            'schema': combined.PROOF,
            'proof': proof,
            'continuation': base64.b64encode(canonical_statement({'payload': body, 'signature': signature})).decode(),
        }

    # The proof-validation boundary itself is tested in the existing
    # ManagedSSHInstallRecovery tests; here the actual signed continuation is
    # verified before the protected callback is allowed.
    monkeypatch.setattr(combined, 'wait_for_proof', wait)

    class Proof:
        def __init__(self, *a, **k):
            pass

        def validate(self, **k):
            return (
                SimpleNamespace(
                    issuer=issuer,
                    receipt=SimpleNamespace(
                        record_id=receipt.record, created_at=datetime.fromisoformat(receipt.created_at)
                    ),
                ),
                SimpleNamespace(evidence_ref='b' * 64, plan_fingerprint='c' * 64),
                b'fixture',
            )

        def enroll(self, *a, **k):
            assert k['require_existing'] is (variant == 'legacy')
            order.append('proof')

    monkeypatch.setattr(combined, 'ManagedSSHInstallRecovery', Proof)
    monkeypatch.setattr(combined, 'verify_fresh_proof_packet', lambda *a, **k: None)
    admission = combined.CombinedMetadataRecovery(
        issuer.project, issuer.source_sha, issuer.job_image, issuer.cluster_id, message
    )
    if variant in ('valid', 'legacy'):
        admission.enroll(None, 'fixture')
        assert order == ['metadata', 'metadata-ready.json', 'wait', 'proof']
        assert admission.completed
    else:
        with pytest.raises(Exception, match='Managed SSH metadata'):
            admission.enroll(None, 'fixture')
        assert 'proof' not in order and not admission.completed
        if variant == 'abort':
            assert not order
