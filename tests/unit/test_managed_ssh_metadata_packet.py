"""Independent metadata packet, not caller path or DB cohort authority."""

import base64
from dataclasses import asdict

import pytest

from scripts.devcontainer.managed_issuer_protocol import canonical_statement
from scripts.devcontainer.managed_ssh_metadata_plan import metadata_plan
from tests.unit.test_managed_ssh_metadata_plan import authority  # noqa: F401,F811


@pytest.mark.parametrize(
    'variant', ['valid', 'wrong-source', 'wrong-ref', 'wrong-plan', 'extra', 'wrong-cluster', 'path']
)
def test_metadata_packet_scope(authority, monkeypatch, variant):  # noqa: F811
    from scripts.devcontainer import managed_ssh_metadata_packet as packet

    issuer, receipt, now, root = authority
    payload = asdict(issuer)
    payload.pop('evidence_ref')
    payload.update(
        schema='kaori.issuer.managed_controller.v1',
        purpose='publish-issuer-evidence',
        issued_at=issuer.issued_at.isoformat(),
        expires_at=issuer.expires_at.isoformat(),
    )
    raw = canonical_statement({'payload': payload, 'signature': root.sign(canonical_statement(payload)).hex()})
    plan = metadata_plan(issuer, receipt, now=now)
    message = dict(
        schema=packet.SCHEMA,
        project=issuer.project,
        source=issuer.source_sha,
        image=issuer.job_image,
        cluster=issuer.cluster_id,
        receipt_name=receipt.name,
        receipt_ref=receipt.ref,
        issuer_install=base64.b64encode(raw).decode(),
        plan_ref=plan.fingerprint,
    )
    monkeypatch.setattr(packet, '_read_authority_file', lambda _: root.public_key().public_bytes_raw().hex().encode())
    monkeypatch.setattr(packet, 'protected_receipt', lambda _: receipt)
    if variant == 'wrong-source':
        message['source'] = '9' * 40
    if variant == 'wrong-ref':
        message['receipt_ref'] = '9' * 64
    if variant == 'wrong-plan':
        message['plan_ref'] = '9' * 64
    if variant == 'extra':
        message['token'] = 'forbidden'
    if variant == 'wrong-cluster':
        message['cluster'] = 'unknown'
    if variant == 'path':
        message['receipt_name'] = '../' + receipt.name
    if variant == 'valid':
        assert packet.qualify_metadata_packet(message, now=now).plan == plan
    else:
        with pytest.raises(ValueError, match='Managed SSH metadata'):
            packet.qualify_metadata_packet(message, now=now)
