"""Fixed private material-currentness challenge for one committed v4 marker.

Only the appointed network-disabled reviewer can sign the exact worker nonce
after its independently challenged protected DB read of the currently
committed material plan. No provider credential or generic signing input.
"""

from __future__ import annotations

from datetime import timedelta
from hashlib import sha256
from pathlib import Path

from app.bootstrap.combined_technical_poststart_operator import CombinedMaterialOwnerReadback, decode_poststart_request
from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_broker import (
    CombinedMaterialReadProof,
    _payload,
    verify_combined_material_read_proof,
)
from app.infrastructure_automation.remote_combined_technical_transport import _bytes, _obj
from app.infrastructure_automation.remote_runtime_measurement import _digest
from scripts.devcontainer.worker_combined_technical_poststart_transport import decode_poststart_outcome

MAX_REVIEW = 400000
BROKER_PUBLIC = Path('/run/kaori/combined-broker-public/public.pem')
BROKER_PIN = Path('/run/kaori/combined-broker-public/public-pin')


def read_broker_public_pin():
    """Read independently mounted nonsecret install evidence, never identity.pem."""
    import os

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    from scripts.devcontainer.portable_worker_custody_setup import _read_private

    try:
        if not all(os.statvfs(path).f_flag & os.ST_RDONLY for path in (BROKER_PUBLIC, BROKER_PIN)):
            return None
        raw = _read_private(BROKER_PUBLIC, 4096)
        pin = _read_private(BROKER_PIN, 128)
        key = serialization.load_pem_public_key(raw)
        if not isinstance(key, rsa.RSAPublicKey) or key.key_size != 3072:
            return None
        ref = sha256(
            key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        ).hexdigest()
        return (
            ref
            if pin == ref.encode('ascii') + b'\n'
            and _read_private(BROKER_PUBLIC, 4096) == raw
            and _read_private(BROKER_PIN, 128) == pin
            else None
        )
    except Exception:
        return None


def material_review_input(request, owner_nonce, owner_reply, *, broker_pin, nonce):
    if (
        not all(_digest(x) for x in (owner_nonce, broker_pin, nonce))
        or type(request) is not bytes
        or type(owner_reply) is not bytes
    ):
        raise ValueError('Exact committed material review required')
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_material_current_review.v1',
            'request': request.hex(),
            'owner_nonce': owner_nonce,
            'owner_reply': owner_reply.hex(),
            'broker_pin': broker_pin,
            'nonce': nonce,
        }
    )


def material_review_fields(raw):
    row = _obj(
        raw,
        {'request', 'owner_nonce', 'owner_reply', 'broker_pin', 'nonce'},
        limit=MAX_REVIEW,
        schema='kaori.automation.combined_material_current_review.v1',
    )
    request = _bytes(row['request'], maximum=140000)
    owner_reply = _bytes(row['owner_reply'], maximum=140000)
    if (
        material_review_input(
            request, row['owner_nonce'], owner_reply, broker_pin=row['broker_pin'], nonce=row['nonce']
        )
        != raw
    ):
        raise ValueError('Noncanonical material review')
    return request, row['owner_nonce'], owner_reply, row['broker_pin'], row['nonce']


def proof_wire(proof):
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_material_read_proof.v1',
            'statement': proof.statement.hex(),
            'signature': proof.signature.hex(),
        }
    )


def decode_proof(raw):
    try:
        row = _obj(
            raw, {'statement', 'signature'}, limit=35000, schema='kaori.automation.combined_material_read_proof.v1'
        )
        value = CombinedMaterialReadProof(_bytes(row['statement']), _bytes(row['signature'], length=64))
        return value if proof_wire(value) == raw else None
    except Exception:
        return None


def approve_material_current(p, key, raw, *, now, read_pins, read_broker_pin):
    try:
        body, owner_nonce, owner_reply, broker_pin, nonce = material_review_fields(raw)
        if key.public_key().public_bytes_raw() != p.reviewer_key or read_broker_pin() != broker_pin:
            return None
        req = decode_poststart_request(body, p, read_pins=read_pins, now=now, require_fresh=True)
        out = decode_poststart_outcome(owner_reply, p, body, nonce=owner_nonce, now=now, read_pins=read_pins)
        if (
            req is None
            or req.operation != 'read-material'
            or out is None
            or out.status != 'current'
            or type(out.value) is not CombinedMaterialOwnerReadback
        ):
            return None
        a = req.basis.admission
        plan, receipt = out.value.plan, out.value.receipt
        statement = canonical_statement(
            _payload(
                binding=a.binding,
                targets=a.targets,
                plan=plan,
                receipt=receipt,
                replacement=req.replacement,
                project=p.project,
                broker_public_sha256=broker_pin,
                nonce=nonce,
                issued_at=now,
                expires_at=min(receipt.expires_at, now + timedelta(seconds=60)),
            )
        )
        proof = CombinedMaterialReadProof(statement, key.sign(statement))
        return (
            proof_wire(proof)
            if read_broker_pin() == broker_pin
            and verify_combined_material_read_proof(
                proof,
                binding=a.binding,
                targets=a.targets,
                plan=plan,
                receipt=receipt,
                replacement=req.replacement,
                reviewer_key=p.reviewer_key,
                project=p.project,
                broker_public_sha256=broker_pin,
                nonce=nonce,
                now=now,
            )
            else None
        )
    except Exception:
        return None
