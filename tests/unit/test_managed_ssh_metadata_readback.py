"""Metadata activation requires exact native retirement and current proof install."""

from hashlib import sha256
from types import SimpleNamespace

import pytest

from scripts.devcontainer.managed_issuer_protocol import canonical_statement
from scripts.devcontainer.managed_ssh_metadata_plan import metadata_payload, verify_metadata_permit
from tests.unit.test_managed_ssh_metadata_plan import authority  # noqa: F401,F811


@pytest.mark.parametrize('variant', ['valid', 'wrong-proof', 'wrong-plan', 'wrong-pin', 'not-retired', 'tampered'])
def test_metadata_native_retirement_record(authority, variant):  # noqa: F811
    from scripts.devcontainer.managed_ssh_metadata_readback import native_payload, verify_record

    issuer, receipt, now, root = authority
    pin = '0' * 64
    payload = metadata_payload(issuer, receipt, pin, now=now)
    raw = canonical_statement({'payload': payload, 'signature': root.sign(canonical_statement(payload)).hex()})
    permit = verify_metadata_permit(raw, root.public_key().public_bytes_raw(), issuer, receipt, pin, now=now)
    proof = SimpleNamespace(install_ref='a' * 64, plan_ref='b' * 64)
    result = dict(
        schema='kaori.local.managed_ssh_combined_installed.v1',
        session_ref='c' * 64,
        metadata_ref=permit.evidence_ref,
        metadata_plan=permit.plan.fingerprint,
        proof_ref=proof.install_ref,
        proof_plan=proof.plan_ref,
        temporary_authority='retired',
    )
    if variant == 'not-retired':
        result['temporary_authority'] = 'pending'
        with pytest.raises(ValueError, match='Managed SSH metadata'):
            native_payload(issuer, receipt, permit, proof, result, now=now)
        return
    record = native_payload(issuer, receipt, permit, proof, result, now=now)
    if variant == 'wrong-proof':
        record['proof_ref'] = 'd' * 64
    if variant == 'wrong-plan':
        record['plan_ref'] = 'd' * 64
    if variant == 'wrong-pin':
        record['identity_pin'] = 'd' * 64
    signature = root.sign(canonical_statement(record)).hex() if variant != 'tampered' else '0' * 128
    envelope = canonical_statement({'payload': record, 'signature': signature})
    if variant == 'valid':
        assert (
            verify_record(envelope, root.public_key().public_bytes_raw(), issuer, receipt, permit, proof, now=now)
            == record
        )
        assert record['native_readback_ref'] == sha256(canonical_statement(result)).hexdigest()
    else:
        with pytest.raises(ValueError, match='Managed SSH metadata'):
            verify_record(envelope, root.public_key().public_bytes_raw(), issuer, receipt, permit, proof, now=now)
