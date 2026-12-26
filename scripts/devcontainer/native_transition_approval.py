"""Verify exact, short-lived local installer authorization; no IO or mutation."""

import json
from dataclasses import asdict
from datetime import datetime, timedelta

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement, verify_statement
from scripts.devcontainer.native_transition_binding import Binding, validate_binding

CUSTODIAN = b"kaori:native-transition:v1:custodian\0"
REVIEWER = b"kaori:native-transition:v1:reviewer\0"
SCHEMA = "kaori-native-transition-v1"


class ApprovalRefused(ValueError):
    """The supplied packet cannot authorize this local transition."""




def _timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0) or parsed.isoformat() != value:
        raise ApprovalRefused
    return parsed


def verify_approval(
    *, payload: bytes, expected: Binding, now: datetime,
    custodian_key: Ed25519PublicKey, reviewer_key: Ed25519PublicKey,
    custodian_signature: bytes, reviewer_signature: bytes,
) -> Binding:
    """Check against trusted pins and observed context supplied by the caller.

    The caller, never the packet, selects trusted keys. Durable operation
    consumption, lifecycle locking and current checkpoint capture are separate.
    """
    try:
        validate_binding(expected)
        if (
            type(payload) is not bytes or not 0 < len(payload) <= 4096 or not payload.isascii()
            or not isinstance(custodian_key, Ed25519PublicKey)
            or not isinstance(reviewer_key, Ed25519PublicKey)
            or custodian_key.public_bytes_raw() == reviewer_key.public_bytes_raw()
        ):
            raise ApprovalRefused
        statement = json.loads(payload)
        if not isinstance(statement, dict) or canonical_statement(statement) != payload:
            raise ApprovalRefused
        issued = _timestamp(statement["issued_at"])
        expires = _timestamp(statement["expires_at"])
        required = {
            **asdict(expected), "schema": SCHEMA,
            "issued_at": issued.isoformat(), "expires_at": expires.isoformat(),
        }
        if statement != required or not timedelta(0) < expires - issued <= timedelta(minutes=5):
            raise ApprovalRefused
        times = {"issued_at": issued, "expires_at": expires, "now": now}
        if not verify_statement(
            CUSTODIAN + payload, signature=custodian_signature, verification_key=custodian_key, **times
        ) or not verify_statement(
            REVIEWER + payload + custodian_signature,
            signature=reviewer_signature, verification_key=reviewer_key, **times
        ):
            raise ApprovalRefused
    except (ValueError, TypeError, AttributeError, KeyError, RecursionError):
        raise ApprovalRefused("native transition approval not qualified") from None
    return expected
