"""The enrollment approval packager never receives a private key."""

from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.secret_provider_contracts import SecretProviderError
from scripts import ssh_enrollment_approval as producer
from scripts.ssh_native_enrollment import SCHEMA, parse_dual_approval

NOW = datetime(2026, 12, 19, 14, tzinfo=UTC)
TARGET = dict(
    target='kaori-app-uat-ssh-fixture',
    source='1' * 40,
    image='ghcr.io/oxy7o/kaori@sha256:' + '2' * 64,
    cluster='c4aaae88-0a9c-49d8-95a3-a38b48f46763',
)
RECORD = '79358be5-ecf4-451f-9ccd-058af7b03e04'


def _pem(key):
    return key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)


@pytest.fixture
def evidence():
    owner, reviewer, host = (Ed25519PrivateKey.generate() for _ in range(3))
    trust = producer.ApprovalTrust('synthetic-owner', 'synthetic-reviewer', _pem(owner), _pem(reviewer))
    public_credential = host.public_key().public_bytes(
        serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH
    )
    payload = producer.make_enrollment_payload(
        **TARGET,
        record=RECORD,
        mode='create',
        username='qa-operator',
        public_credential=public_credential,
        trust=trust,
        now=NOW,
    )
    return owner, reviewer, host, trust, payload


def test_independent_signatures_produce_installer_compatible_packet(evidence):
    owner, reviewer, _, trust, payload = evidence
    owner_sig = owner.sign(producer.custodian_statement(payload, trust=trust, now=NOW, **TARGET))
    reviewer_bytes = producer.review_statement(payload, owner_signature=owner_sig, trust=trust, now=NOW, **TARGET)
    assert reviewer_bytes == payload and payload.startswith(b'{"checker":')
    bundle = producer.package_approval(
        payload,
        owner_signature=owner_sig,
        reviewer_signature=reviewer.sign(reviewer_bytes),
        trust=trust,
        now=NOW,
        **TARGET,
    )
    parsed = parse_dual_approval(bundle, trust.custodian_pin, trust.reviewer_pin, now=NOW, **TARGET)
    assert (parsed.scope.record_id, parsed.mode, parsed.username) == (RECORD, 'create', 'qa-operator')


def test_producer_rejects_foreign_target_tamper_and_expiry(evidence):
    owner, reviewer, _, trust, payload = evidence
    owner_sig = owner.sign(producer.custodian_statement(payload, trust=trust, now=NOW, **TARGET))
    cases = [
        (payload, NOW + timedelta(minutes=5), TARGET),
        (payload, NOW, TARGET | {'cluster': RECORD}),
        (payload.replace(b'qa-operator', b'qa-injected'), NOW, TARGET),
        (payload.replace(SCHEMA.encode(), b'forged'), NOW, TARGET),
    ]
    for data, timestamp, expected in cases:
        with pytest.raises(SecretProviderError):
            producer.package_approval(
                data,
                owner_signature=owner_sig,
                reviewer_signature=reviewer.sign(data),
                trust=trust,
                now=timestamp,
                **expected,
            )


def test_no_single_signer_or_role_substitution(evidence):
    owner, reviewer, _, trust, payload = evidence
    statement = producer.custodian_statement(payload, trust=trust, now=NOW, **TARGET)
    owner_sig = owner.sign(statement)
    for selected, reviewer_sig in (
        (trust, owner.sign(payload)),
        (
            producer.ApprovalTrust(trust.requester, trust.checker, trust.custodian_pin, trust.custodian_pin),
            owner.sign(payload),
        ),
        (
            producer.ApprovalTrust('another-owner', trust.checker, trust.custodian_pin, trust.reviewer_pin),
            reviewer.sign(payload),
        ),
    ):
        with pytest.raises(SecretProviderError):
            producer.package_approval(
                payload,
                owner_signature=owner_sig,
                reviewer_signature=reviewer_sig,
                trust=selected,
                now=NOW,
                **TARGET,
            )


def test_never_accepts_key_material_or_uses_it_as_signer(evidence):
    owner, reviewer, host, trust, _ = evidence
    key_bytes = host.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, serialization.NoEncryption()
    )
    for offered in (key_bytes, _pem(owner), _pem(reviewer)):
        with pytest.raises(SecretProviderError):
            producer.make_enrollment_payload(
                **TARGET,
                record=RECORD,
                mode='create',
                username='qa-operator',
                public_credential=offered,
                trust=trust,
                now=NOW,
            )


def test_installer_requires_both_distinct_custody_signatures(evidence):
    import base64
    import json

    owner, reviewer, _, trust, payload = evidence
    owner_sig = owner.sign(producer.custodian_statement(payload, trust=trust, now=NOW, **TARGET))
    reviewer_sig = reviewer.sign(payload)
    bundle = producer.package_approval(
        payload,
        owner_signature=owner_sig,
        reviewer_signature=reviewer_sig,
        trust=trust,
        now=NOW,
        **TARGET,
    )
    parsed = parse_dual_approval(bundle, trust.custodian_pin, trust.reviewer_pin, now=NOW, **TARGET)
    assert parsed.scope.record_id == RECORD

    packet = json.loads(bundle)
    assert packet.pop('custodian_signature') == base64.b64encode(owner_sig).decode()
    with pytest.raises(SecretProviderError):
        parse_dual_approval(json.dumps(packet).encode(), trust.custodian_pin, trust.reviewer_pin, now=NOW, **TARGET)
    packet['custodian_signature'] = base64.b64encode(reviewer.sign(payload)).decode()
    with pytest.raises(SecretProviderError):
        parse_dual_approval(json.dumps(packet).encode(), trust.custodian_pin, trust.reviewer_pin, now=NOW, **TARGET)


def test_cli_emits_only_the_dual_approved_packet(evidence, tmp_path, monkeypatch, capsysbinary):
    import json
    import sys
    from datetime import datetime as real_datetime

    owner, reviewer, _, trust, payload = evidence

    class FixedClock:
        @staticmethod
        def now(_):
            return NOW

    monkeypatch.setattr(producer, 'datetime', FixedClock)
    owner_sig = owner.sign(producer.custodian_statement(payload, trust=trust, now=NOW, **TARGET))
    paths = {}
    for name, value in {
        'authority': json.dumps(
            TARGET
            | {
                'requester': trust.requester,
                'checker': trust.checker,
                'custodian_pin': trust.custodian_pin.decode('ascii'),
                'reviewer_pin': trust.reviewer_pin.decode('ascii'),
            }
        ).encode('ascii'),
        'payload': payload,
        'owner': owner_sig.hex().encode('ascii'),
        'reviewer': reviewer.sign(payload).hex().encode('ascii'),
    }.items():
        path = tmp_path / name
        path.write_bytes(value)
        path.chmod(0o600)
        paths[name] = str(path)

    monkeypatch.setattr(
        sys,
        'argv',
        [
            'ssh_enrollment_approval',
            '--authority',
            paths['authority'],
            'package',
            '--payload',
            paths['payload'],
            '--custodian-signature',
            paths['owner'],
            '--reviewer-signature',
            paths['reviewer'],
        ],
    )
    assert producer.main() == 0
    output = capsysbinary.readouterr()
    assert not output.err and real_datetime.fromisoformat(json.loads(payload)['issued_at']) == NOW
    assert parse_dual_approval(output.out, trust.custodian_pin, trust.reviewer_pin, now=NOW, **TARGET).mode == 'create'

    (tmp_path / 'owner').write_bytes(b'0' * 128)
    assert producer.main() == 1
    result = capsysbinary.readouterr()
    assert not result.out and b'no output written' in result.err
