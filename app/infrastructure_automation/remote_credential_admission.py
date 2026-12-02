"""Independent exact credential transition admission receipt (#5562).

Only the locked transition owner may supply the canonical review. This is
approval for the bounded replacement scope, not runtime/material permission.
No provider I/O, signer, persistence or operation registration.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.access.scope_policy import lock_explicit_permissions
from app.infrastructure_automation.kubernetes.source_policy import SOURCE_CANDIDATE_SHA
from app.infrastructure_automation.remote_activation_request import (
    _ACK_ACTION,
    _ACTION,
    _PERMISSIONS,
    _latest_ack,
    _latest_request,
    review_current_activation_acknowledgement,
    review_current_activation_request,
)
from app.infrastructure_automation.remote_credential_transition import RemoteCredentialTransitionReview
from app.infrastructure_automation.remote_preflight_source import REMOTE_CANDIDATE_SHA, REMOTE_OPERATION
from app.infrastructure_automation.remote_runtime_measurement import (
    _AUTHORITY_DIR,
    RuntimeMeasurementEvidence,
    _time,
    _verify_receipt,
)
from app.infrastructure_automation.remote_runtime_measurement import (
    _selector as _measurement_selector,
)
from app.infrastructure_automation.remote_runtime_preparation import resolve_current_runtime_preparation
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


@dataclass(frozen=True, slots=True, repr=False)
class _TransitionMeasurementSnapshot:
    """Exact immutable predecessor evidence, valid only within its locked transaction."""

    request_wire: bytes
    acknowledgement_wire: bytes
    selector_wire: bytes
    measurement: RuntimeMeasurementEvidence
    connection_id: int
    maker_id: int
    checker_id: int
    acknowledged_at: datetime
    deadline: datetime


def _capture_transition_measurement(
    review: RemoteCredentialTransitionReview,
    *,
    connection_id: int,
    maker_id: int,
    checker_id: int,
    request_fingerprint: str,
    worker_identity: str,
    runtime_identity: str,
) -> _TransitionMeasurementSnapshot | None:
    """Re-derive the same preparation before changing the predecessor grants."""
    preparation = resolve_current_runtime_preparation(
        connection_id=connection_id,
        maker_id=maker_id,
        checker_id=checker_id,
        request_fingerprint=request_fingerprint,
        worker_identity=worker_identity,
        runtime_identity=runtime_identity,
    )
    if preparation is None or preparation.fingerprint != review.preparation_fingerprint:
        return None
    now = datetime.now(UTC)
    ack = review_current_activation_acknowledgement(
        connection_id=connection_id,
        maker_id=maker_id,
        checker_id=checker_id,
        request_fingerprint=request_fingerprint,
        now=now,
    )
    request = review_current_activation_request(connection_id=connection_id, actor_id=maker_id, now=now)
    if ack is None or request is None:
        return None
    selector = _measurement_selector(
        request,
        ack,
        connection_id=connection_id,
        maker_id=maker_id,
        checker_id=checker_id,
        request_fingerprint=request_fingerprint,
        worker_identity=worker_identity,
        runtime_identity=runtime_identity,
    )
    acknowledged_at, deadline = _time(ack.get('acknowledged_at')), _time(ack.get('expires_at'))
    if selector is None or acknowledged_at is None or deadline is None:
        return None
    snapshot = _TransitionMeasurementSnapshot(
        canonical_statement(request),
        canonical_statement(ack),
        canonical_statement(selector),
        preparation.measurement,
        connection_id,
        maker_id,
        checker_id,
        acknowledged_at,
        min(deadline, review.expires_at),
    )
    return snapshot if _transition_measurement_current(snapshot) else None


def _transition_measurement_current(snapshot: _TransitionMeasurementSnapshot) -> bool:
    """Recheck exact ledger and signed measurement after the grant replacement.

    The prior local-active/remote-draft predicate is deliberately not called
    after staging. This only works within the original locked transaction;
    it does not establish ongoing admitted authority in a new transaction.
    """
    try:
        if type(snapshot) is not _TransitionMeasurementSnapshot:
            return False
        now = datetime.now(UTC)
        if now >= min(snapshot.deadline, snapshot.measurement.expires_at):
            return False
        for actor_id in sorted((snapshot.maker_id, snapshot.checker_id)):
            if not lock_explicit_permissions(actor_id, _PERMISSIONS):
                return False

        def ledger_current() -> bool:
            request = _latest_request(snapshot.connection_id)
            ack = _latest_ack(snapshot.connection_id)
            return (
                request is not None
                and ack is not None
                and request.action == _ACTION
                and ack.action == _ACK_ACTION
                and request.actor_user_id == snapshot.maker_id
                and ack.actor_user_id == snapshot.checker_id
                and isinstance(request.metadata_json, dict)
                and isinstance(ack.metadata_json, dict)
                and canonical_statement(request.metadata_json) == snapshot.request_wire
                and canonical_statement(ack.metadata_json) == snapshot.acknowledgement_wire
            )

        if not ledger_current():
            return False
        selector = json.loads(snapshot.selector_wire)
        ack = json.loads(snapshot.acknowledgement_wire)
        deadline = _time(ack.get('expires_at'))
        if deadline is None:
            return False
        measured = _verify_receipt(
            selector, acknowledged_at=snapshot.acknowledged_at, deadline=deadline, now=datetime.now(UTC)
        )
        return (
            measured == snapshot.measurement
            and ledger_current()
            and datetime.now(UTC) < min(snapshot.deadline, snapshot.measurement.expires_at)
        )
    except Exception:
        return False
