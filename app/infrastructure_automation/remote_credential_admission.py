"""Independent exact credential transition admission receipt (#5562).

Only the locked transition owner may supply the canonical review. This is
approval for the bounded replacement scope, not runtime/material permission.
No provider I/O, signer, persistence or operation registration.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.infrastructure_automation.kubernetes.source_policy import SOURCE_CANDIDATE_SHA
from app.infrastructure_automation.remote_credential_transition import RemoteCredentialTransitionReview
from app.infrastructure_automation.remote_preflight_source import REMOTE_CANDIDATE_SHA, REMOTE_OPERATION
from app.infrastructure_automation.remote_runtime_measurement import _AUTHORITY_DIR, _time
from app.integrations.secrets_management.secrets_pki.providers.credential_version_proof import (
    canonical_statement,
    verify_statement,
)
from app.security.authority_files import read_authority_file

_SCHEMA = 'kaori.automation.remote_credential_transition_admission.v1'
_HEX = re.compile(r'[a-f0-9]{64}')
_IDENTITY = re.compile(r'[A-Za-z0-9][A-Za-z0-9._@:-]{0,127}')
_SIGNATURE = re.compile(r'[a-f0-9]{128}')


@dataclass(frozen=True, slots=True, repr=False)
class TransitionAdmissionReceipt:
    fingerprint: str
    issued_at: datetime
    expires_at: datetime
    execution_authorized: bool = False
    mutation_authorized: bool = False


def _digest(value: object) -> bool:
    return type(value) is str and _HEX.fullmatch(value) is not None


def _actor(value: object) -> bool:
    return type(value) is int and value > 0


def _selector(
    review: RemoteCredentialTransitionReview,
    *,
    connection_id: int,
    maker_id: int,
    checker_id: int,
    request_fingerprint: str,
    worker_identity: str,
    runtime_identity: str,
) -> dict[str, Any] | None:
    if (
        type(review) is not RemoteCredentialTransitionReview
        or review.execution_authorized is not False
        or review.mutation_authorized is not False
        or len(review.members) != 3
        or len({member.assignment_id for member in review.members}) != 3
        or len({member.asset_id for member in review.members}) != 3
        or len(
            {identity for member in review.members for identity in (member.local_policy_id, member.remote_policy_id)}
        )
        != 6
        or not all(_actor(value) for value in (connection_id, maker_id, checker_id))
        or maker_id == checker_id
        or not all(
            _digest(value) for value in (request_fingerprint, review.fingerprint, review.preparation_fingerprint)
        )
        or any(not _digest(member.fingerprint) for member in review.members)
        or any(
            not isinstance(value, str) or _IDENTITY.fullmatch(value) is None
            for value in (worker_identity, runtime_identity)
        )
        or review.expires_at.utcoffset() is None
    ):
        return None
    return {
        'repository': 'OXY7O/kaori-operations',
        'profile_sha': SOURCE_CANDIDATE_SHA,
        'remote_candidate_sha': REMOTE_CANDIDATE_SHA,
        'operation': REMOTE_OPERATION,
        'connection_id': connection_id,
        'maker_id': maker_id,
        'checker_id': checker_id,
        'request_fingerprint': request_fingerprint,
        'worker_identity': worker_identity,
        'runtime_identity': runtime_identity,
        'preparation_fingerprint': review.preparation_fingerprint,
        'transition_fingerprint': review.fingerprint,
        'expires_at': review.expires_at.isoformat(),
    }


def read_transition_admission(
    review: RemoteCredentialTransitionReview,
    *,
    connection_id: int,
    maker_id: int,
    checker_id: int,
    request_fingerprint: str,
    worker_identity: str,
    runtime_identity: str,
    now: datetime,
) -> TransitionAdmissionReceipt | None:
    """Resolve independent approval of the exact locked predecessor scope.

    The caller must derive review through the canonical locked reader in the
    same transaction, and re-read the receipt before commit/rollback. This
    does not requalify the changed post-replacement scope or consume a permit.
    """
    try:
        selector = _selector(
            review,
            connection_id=connection_id,
            maker_id=maker_id,
            checker_id=checker_id,
            request_fingerprint=request_fingerprint,
            worker_identity=worker_identity,
            runtime_identity=runtime_identity,
        )
        if selector is None or now.utcoffset() is None or now >= review.expires_at:
            return None
        name = 'transition-' + sha256(canonical_statement(selector)).hexdigest() + '.json'
        root = read_authority_file(_AUTHORITY_DIR, 'transition-root.pub')
        measurement_root = read_authority_file(_AUTHORITY_DIR, 'runtime-root.pub')
        raw = read_authority_file(_AUTHORITY_DIR, name)
        if root is None or measurement_root is None or raw is None:
            return None
        key = root.decode('ascii').strip()
        measurement_key = measurement_root.decode('ascii').strip()
        if not _digest(key) or not _digest(measurement_key) or key == measurement_key:
            return None
        envelope = json.loads(raw)
        if type(envelope) is not dict or set(envelope) != {'payload', 'signature'}:
            return None
        if canonical_statement(envelope) != raw.strip():
            return None
        payload, signature = envelope['payload'], envelope['signature']
        if (
            type(payload) is not dict
            or set(payload)
            != {
                'schema',
                'state',
                'selector',
                'issuer_id',
                'source_acceptance_ref',
                'target_authority_ref',
                'issued_at',
                'expires_at',
            }
            or payload['schema'] != _SCHEMA
            or payload['state'] != 'replacement_approved'
            or canonical_statement({'selector': payload['selector']}) != canonical_statement({'selector': selector})
            or not _actor(payload['issuer_id'])
            or payload['issuer_id'] in (maker_id, checker_id)
            or not all(_digest(payload[field]) for field in ('source_acceptance_ref', 'target_authority_ref'))
            or type(signature) is not str
            or _SIGNATURE.fullmatch(signature) is None
        ):
            return None
        issued, expires = (_time(payload[field]) for field in ('issued_at', 'expires_at'))
        if (
            issued is None
            or expires is None
            or not issued <= now < expires <= review.expires_at
            or not timedelta(0) < expires - issued <= timedelta(seconds=60)
            or not verify_statement(
                canonical_statement(payload),
                issued_at=issued,
                expires_at=expires,
                signature=bytes.fromhex(signature),
                verification_key=Ed25519PublicKey.from_public_bytes(bytes.fromhex(key)),
                now=now,
            )
        ):
            return None
        if any(
            read_authority_file(_AUTHORITY_DIR, filename) != original
            for filename, original in (
                ('transition-root.pub', root),
                ('runtime-root.pub', measurement_root),
                (name, raw),
            )
        ):
            return None
        return TransitionAdmissionReceipt(sha256(raw.strip()).hexdigest(), issued, expires)
    except (AttributeError, TypeError, UnicodeError, ValueError, RecursionError):
        return None
