"""Independent reviewer/custodian/writer boundaries for the current measurement.

No provisioning or runtime admission. Only the protected supervisor may invoke
the distinct roles, and only a current prepared statement is signed.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement
from scripts.devcontainer.worker_authority_controller import _Prepared
from scripts.devcontainer.worker_authority_principals import (
    PrincipalAppointment,
    RoleProof,
    role_statement,
    verify_role_proof,
)


def _deny():
    return ValueError('Protected measurement authorization refused.')


@dataclass(frozen=True, slots=True, repr=False)
class MeasurementAuthorization:
    statement: RoleProof
    delivery: RoleProof


def authorize_prepared(
    p: PrincipalAppointment,
    key: Ed25519PrivateKey,
    prepared: _Prepared,
    *,
    statement_nonce: str,
    delivery_nonce: str,
    now: datetime,
) -> MeasurementAuthorization:
    """Only called by isolated reviewer after independent current input qualification."""
    if (
        type(prepared) is not _Prepared
        or key.public_key().public_bytes_raw() != p.reviewer_key
        or statement_nonce == delivery_nonce
        or not now < prepared.deadline
        or prepared.payload.get('schema') != 'kaori.automation.remote_runtime_measurement.v1'
        or prepared.payload.get('selector', {}).get('connection_id') != p.connection_id
    ):
        raise _deny()
    raw = canonical_statement(prepared.payload)
    ref = hashlib.sha256(raw).hexdigest()

    def prove(operation, nonce):
        statement = role_statement(
            p,
            role='reviewer',
            operation=operation,
            content_ref=ref,
            nonce=nonce,
            issued_at=now,
            expires_at=min(prepared.deadline, now + timedelta(seconds=60)),
        )
        return RoleProof(statement, key.sign(statement), nonce)

    return MeasurementAuthorization(
        prove('authorize-statement', statement_nonce), prove('authorize-delivery', delivery_nonce)
    )


def verify_authorization(
    p: PrincipalAppointment,
    authorization: MeasurementAuthorization,
    *,
    statement: bytes,
    statement_nonce: str,
    delivery_nonce: str,
    now: datetime,
) -> bool:
    try:
        if type(authorization) is not MeasurementAuthorization or statement_nonce == delivery_nonce:
            return False
        ref = hashlib.sha256(statement).hexdigest()
        return all(
            proof.nonce == nonce
            and verify_role_proof(
                p,
                proof.statement,
                proof.signature,
                role='reviewer',
                operation=operation,
                content_ref=ref,
                nonce=nonce,
                now=now,
            )
            for proof, nonce, operation in (
                (authorization.statement, statement_nonce, 'authorize-statement'),
                (authorization.delivery, delivery_nonce, 'authorize-delivery'),
            )
        )
    except (AttributeError, TypeError, ValueError):
        return False


def encode_authorization(value: MeasurementAuthorization) -> dict:
    def encode(proof):
        return {'statement': proof.statement.hex(), 'signature': proof.signature.hex(), 'nonce': proof.nonce}

    return {'statement': encode(value.statement), 'delivery': encode(value.delivery)}


def decode_authorization(value: dict) -> MeasurementAuthorization:
    def parse(proof):
        return RoleProof(bytes.fromhex(proof['statement']), bytes.fromhex(proof['signature']), proof['nonce'])

    result = MeasurementAuthorization(parse(value['statement']), parse(value['delivery']))
    if encode_authorization(result) != value:
        raise _deny()
    return result


def same_ledger(original, fresh) -> bool:
    """The independent reader issues a new challenge; the canonical state cannot change."""
    from app.infrastructure_automation.remote_runtime_preparation import RemoteRuntimeLedger

    return type(original) is RemoteRuntimeLedger and type(fresh) is RemoteRuntimeLedger and original == fresh


def same_observation(original, fresh) -> bool:
    """Recheck actual runtime and mounted metadata, not timestamps of a fresh capture."""
    from dataclasses import replace

    from scripts.devcontainer.worker_authority_observation import ObservedWorkerAndEE

    return (
        type(original) is ObservedWorkerAndEE
        and type(fresh) is ObservedWorkerAndEE
        and replace(fresh.worker, observed_at=original.worker.observed_at) == original.worker
        and fresh.ee_release == original.ee_release
        and fresh.ee_registry_evidence_ref == original.ee_registry_evidence_ref
        and fresh.request_fingerprint == original.request_fingerprint
        and fresh.acknowledgement_fingerprint == original.acknowledgement_fingerprint
    )
